"""Run commands and read pages in an isolated agent-browser session."""

import json
import os
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from trendradar.core.visit_budget import check_visit, count_visit

from .browser_policy import (
    CHALLENGE_TITLE_LABELS, BrowserError, RestrictedPage, _expand_allowed_hosts,
    _is_transient_error, _normalize_host, _on_site, _public_address, _same_site_host,
    _source_allowed_hosts,
)
from .listing_records import read_listing_snapshot
from .pagination import _standard_next_page as _standard_next_page
from .public_dns import parse_dns_providers
from .public_proxy import PublicNetworkProxy
from .website_collection import WebsiteCollector


PAGE_SNAPSHOT = """JSON.stringify({
    url: location.href,
    title: document.title,
    status: performance.getEntriesByType('navigation')[0]?.responseStatus || 0,
    html: document.documentElement.outerHTML.slice(0, 8000000)
})"""

# Keep page traffic on the HTTP proxy, including loopback URLs and WebRTC.
PROXIED_CHROME_ARGS = ",".join((
    "--disable-quic",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
))


class AgentBrowser:
    def __init__(
        self, binary, executable="", timeout=12, interval=2, hosts=(),
        default_timezone="", skip_before_date=None, pagination_decider=None,
        listing_decider=None, resource_hosts=(), network_policy="public", dns_providers=None,
    ):
        self.binary = os.path.expanduser(binary)
        self.executable = os.path.expanduser(executable)
        self.timeout = timeout
        self.interval = interval
        self.hosts = _expand_allowed_hosts(hosts)
        self.resource_hosts = tuple(resource_hosts)
        if network_policy not in ("public", "site_only"):
            raise ValueError("浏览器网络策略须为 public 或 site_only")
        self.network_policy = network_policy
        self.dns_providers = parse_dns_providers(dns_providers)
        self._proxy = None
        self._allowed_domains = ""
        self._navigation_origin = None
        self._collector = WebsiteCollector(
            self, default_timezone=default_timezone, skip_before_date=skip_before_date,
            pagination_decider=pagination_decider, listing_decider=listing_decider,
        )
        self._listing_options = ("", "", "", "")
        self.session = f"trendradar-{uuid4().hex[:12]}"
        self.last_navigation = {}
        self.started = False
        self.config = None
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("AGENT_BROWSER_")}
        self.env["AGENT_BROWSER_DEFAULT_TIMEOUT"] = str(timeout * 1000)

    def _run(self, *args):
        command = [self.binary, "--session", self.session, "--json", "--config", self.config]
        if self.executable:
            command.extend(("--executable-path", self.executable))
        if self.network_policy == "site_only" and (allowed_domains := self._allowed_domains or self.hosts):
            command.extend(("--allowed-domains", allowed_domains))
        if args[0] in {"open", "click"}:
            count_visit()
        if args[0] == "open" and self._proxy is None:
            try:
                self._proxy = PublicNetworkProxy(timeout=self.timeout, dns_providers=self.dns_providers)
            except (OSError, RuntimeError) as error:
                self.started = False
                raise BrowserError("无法启动浏览器的公网代理") from error
        if self._proxy is not None:
            command.extend((
                "--proxy", self._proxy.url,
                "--proxy-bypass", "<-loopback>",
                "--args", PROXIED_CHROME_ARGS,
            ))
        try:
            process = subprocess.run(
                [*command, *args], env=self.env, capture_output=True, text=True,
                timeout=self.timeout + 5,
            )
            output = json.loads(process.stdout)
        except FileNotFoundError as error:
            raise BrowserError("找不到 agent-browser，请检查可执行文件路径") from error
        except subprocess.TimeoutExpired as error:
            raise BrowserError(f"浏览器命令超时（{args[0]}）") from error
        except (UnicodeError, ValueError) as error:
            raise BrowserError(f"浏览器未返回有效响应（{args[0]}）") from error
        if not isinstance(output, dict):
            raise BrowserError(f"浏览器响应格式无效（{args[0]}）")
        if process.returncode or not output.get("success"):
            message = " ".join(str(output.get("error") or args[0]).split())
            raise BrowserError(message[:240])
        if "data" not in output:
            raise BrowserError(f"浏览器响应缺少数据（{args[0]}）")
        return output["data"]

    def _pace_navigation(self, host: str) -> None:
        check_visit()
        delay = self.last_navigation.get(host, 0) + self.interval - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self.last_navigation[host] = time.monotonic()

    def _open_once(self, url: str, host: str):
        self._pace_navigation(host)
        self.started = True
        result = self._run("open", url)
        opened_url = result.get("url") if isinstance(result, dict) else None
        if not isinstance(opened_url, str) or not opened_url:
            raise BrowserError("浏览器未返回导航地址")
        if not _on_site(opened_url, self._navigation_origin):
            raise RestrictedPage("跳转至其他域名，请核对渠道入口")
        return opened_url

    def _page(self, url):
        return self._navigate(url, reader=self._snapshot)

    def _navigate(self, url, *, reader=None):
        origin = _public_address(url)
        host = _normalize_host(origin.hostname) if origin else ""
        if not host:
            raise BrowserError("渠道地址缺少有效域名")
        allowed_domains = _source_allowed_hosts(host, self.resource_hosts)
        if self._allowed_domains and allowed_domains != self._allowed_domains:
            self._close_session()
        self._allowed_domains = allowed_domains
        self._navigation_origin = origin
        if self.config is None:
            with tempfile.NamedTemporaryFile(mode="w", suffix=".json", prefix="trendradar-browser-", delete=False) as config:
                config.write("{}")
                self.config = config.name
        for attempt in range(2):
            try:
                opened_url = self._open_once(url, host)
                return reader(_normalize_host(urlsplit(opened_url).hostname)) if reader else opened_url
            except BrowserError as error:
                if attempt == 1 or not _is_transient_error(error):
                    raise
                check_visit()
                time.sleep(1)

    def _snapshot(self, host):
        page = self._read_page(host, PAGE_SNAPSHOT, detect_challenge=True)
        if not isinstance(page.get("html"), str):
            raise BrowserError("无法读取渲染后的页面")
        return page["url"], page["html"]

    def configure_listing(self, item_selector, date_selector, scope_selector, next_selector):
        self._listing_options = (item_selector, date_selector, scope_selector, next_selector)

    def _listing_snapshot(self, host):
        return read_listing_snapshot(self._read_page, host, self._listing_options)

    def _listing_page(self, url):
        return self._navigate(url, reader=self._listing_snapshot)

    def _read_page(self, host: str, script: str, *, detect_challenge: bool = False) -> dict:
        try:
            payload = self._run("eval", script)
            raw = payload["result"] if isinstance(payload, dict) else None
            page = json.loads(raw)
            if not isinstance(page, dict):
                raise ValueError("snapshot")
            page_url = page["url"]
            if not isinstance(page_url, str):
                raise TypeError("snapshot")
            status = int(page.get("status") or 0)
        except (KeyError, TypeError, ValueError) as error:
            raise BrowserError("无法读取渲染后的页面") from error
        final = _public_address(page_url)
        if not final or final.scheme != "https" or not _same_site_host(host, final.hostname):
            raise RestrictedPage("跳转至其他站点，请核对渠道入口")
        if self._navigation_origin is not None and not _on_site(page_url, self._navigation_origin):
            raise RestrictedPage("跳转至其他站点，请核对渠道入口")
        raw_title = page.get("title")
        title = raw_title.lower() if isinstance(raw_title, str) else ""
        if status in {401, 403, 407, 429, 451} or (detect_challenge and any(label in title for label in CHALLENGE_TITLE_LABELS)):
            raise RestrictedPage(f"网站访问受限（HTTP {status}）" if status >= 400 else "网站要求完成验证")
        if status >= 400:
            raise BrowserError(f"HTTP {status}")
        return page

    def _new_detail_browser(self, origin):
        # A detail visit must not replace the current AJAX listing page.
        detail_browser = AgentBrowser(
            self.binary, executable=self.executable, timeout=self.timeout, interval=self.interval,
            hosts=(origin.hostname,), resource_hosts=self.resource_hosts,
            default_timezone=self._collector.default_timezone, network_policy=self.network_policy,
            dns_providers=self.dns_providers,
        )
        detail_browser.last_navigation = self.last_navigation
        return detail_browser

    def fetch(self, feed, *, window=None, budget=None):
        return self._collector.fetch(feed, window=window, budget=budget)

    @property
    def listing_error(self):
        return self._collector.status.error

    @property
    def listing_pages(self):
        return self._collector.status.pages

    @property
    def listing_links(self):
        return self._collector.status.links

    @property
    def listing_exhausted(self):
        return self._collector.status.exhausted

    @property
    def listing_stop_reason(self):
        return self._collector.status.stop_reason

    def _close_session(self):
        try:
            if self.started:
                self._run("close")
        except BrowserError as error:
            print(f"[Agent Browser] 关闭会话失败: {error}")
        finally:
            try:
                if self._proxy is not None:
                    self._proxy.close()
            finally:
                self._proxy = None
                if self.config:
                    Path(self.config).unlink(missing_ok=True)
                    self.config = None
                self.started = False
                self.session = f"trendradar-{uuid4().hex[:12]}"
                self._allowed_domains = ""
                self._navigation_origin = None

    def close(self):
        self._close_session()
        self.last_navigation.clear()
