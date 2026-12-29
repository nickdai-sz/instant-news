"""Run Crawl4AI in a process with its own dependencies and browser session."""

import asyncio
from contextlib import redirect_stdout
from ipaddress import ip_address
import json
import os
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit


_MULTIPART_SUFFIXES = frozenset({
    "gov.cn", "com.cn", "org.cn", "net.cn", "edu.cn", "ac.cn",
    "com.hk", "gov.hk", "org.hk", "edu.hk",
    "co.uk", "gov.uk", "org.uk",
    "co.jp", "go.jp",
    "com.sg", "gov.sg",
    "com.au", "gov.au",
    "com.tw", "gov.tw",
})
_NON_ESSENTIAL_THIRD_PARTY_TYPES = frozenset({"image", "media", "font", "beacon", "ping"})
_THIRD_PARTY_MIN_TIMEOUT_MS = 1000
_THIRD_PARTY_MAX_TIMEOUT_MS = 3000


def _registrable_domain(host: str | None) -> str:
    """Return the normalized registrable domain for same-site subresource checks."""
    normalized = (host or "").rstrip(".").lower()
    if not normalized:
        return ""
    try:
        ip_address(normalized)
        return normalized
    except ValueError:
        pass
    parts = [part for part in normalized.split(".") if part]
    if len(parts) <= 2:
        return ".".join(parts)
    if ".".join(parts[-2:]) in _MULTIPART_SUFFIXES and len(parts) >= 3:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


_PAGINATION_CONTROLS_JS = r"""() => {
    const text = node => (node.innerText ?? node.textContent ?? '').trim();
    const visible = node => node.getClientRects().length > 0 && getComputedStyle(node).visibility === 'visible';
    const selector = element => {
        const path = [];
        for (let node = element; node; node = node.parentElement) {
            const index = node.parentElement ? [...node.parentElement.children].indexOf(node) + 1 : 1;
            path.unshift(`${node.localName}:nth-child(${index})`);
        }
        return path.join(' > ');
    };
    const markup = node => [node.localName, node.id, typeof node.className === 'string' ? node.className : '']
        .filter(Boolean).join(' ').slice(0, 140);
    const sample = value => value.length <= 260 ? value : value.slice(0, 200) + '\n…\n' + value.slice(-55);
    const controls = [...document.querySelectorAll('a[href], button, [role="button"], [role="link"], input, [onclick], [aria-current], span')];
    const headLinks = [...document.querySelectorAll('head link[rel~="next"][href]')];
    const entries = [];
    const groups = [];
    const groupIds = new Map();
    for (const node of new Set([...controls, ...headLinks])) {
        const headLink = headLinks.includes(node);
        if (!headLink && !visible(node)) continue;
        const href = typeof node.href === 'string' ? node.href : '';
        const input = node.localName === 'input' && ['text', 'number', 'search'].includes(node.type);
        const besideControls = node.localName === 'span' &&
            node.parentElement?.querySelector(':scope > a[href], :scope > button, :scope > input, :scope > [role="button"]');
        const marker = node.hasAttribute('aria-current') || besideControls ||
            (node.localName === 'span' && /^\s*\p{Decimal_Number}+\s*$/u.test(text(node)));
        const interactive = node.matches('a[href], button, [role="button"], [role="link"], [onclick], input[type="submit"], input[type="button"]') ||
            (node.localName === 'span' && !node.querySelector('a,button,input,[role="button"]') && getComputedStyle(node).cursor === 'pointer');
        if (!headLink && !input && !marker && !interactive) continue;
        const form = node.closest('form');
        const available = !node.closest('[disabled], [aria-disabled="true"]') && !node.readOnly &&
            (!form || (form.method === 'get' && new URL(form.action).origin === location.origin));
        const group = [];
        for (let parent = node.parentElement; parent && parent !== document.body && group.length < 3; parent = parent.parentElement) {
            if (!groupIds.has(parent)) {
                const id = groups.length + 1;
                groupIds.set(parent, id);
                groups.push({id, markup: markup(parent), text: sample(text(parent))});
            }
            group.push(groupIds.get(parent));
        }
        const caption = text(node);
        const accessibleName = node.getAttribute('aria-label') || node.title || '';
        entries.push({
            id: entries.length + 1, selector: headLink ? '' : selector(node), href, kind: input ? 'input' : 'element',
            enabled: Boolean(available && (headLink || input || interactive)), group,
            label: sample((/[\p{L}\p{N}]/u.test(caption) ? caption : accessibleName || caption) || (interactive && !input ? node.value : '') || ''),
            markup: markup(node), landmark: node.closest('main, article, nav, header, footer, aside')?.localName || '',
            rel: node.getAttribute('rel') || '', current: node.getAttribute('aria-current') || ''
        });
    }
    return {entries, groups};
}"""


class BrowserWorker:
    def __init__(self, timeout):
        self.timeout_ms = int(float(timeout) * 1000)
        self.crawler = None
        self.page = None
        self._site_domain = ""
        self._routed_pages: set[int] = set()
        self._slow_third_party_hosts: set[str] = set()
        self._third_party_timeout_ms = min(
            _THIRD_PARTY_MAX_TIMEOUT_MS,
            max(_THIRD_PARTY_MIN_TIMEOUT_MS, self.timeout_ms // 4),
        )

    async def _handle_subresource_route(self, route):
        """Guard page loads against slow or hanging third-party subresources."""
        request = route.request
        try:
            if request.is_navigation_request():
                await route.continue_()
                return
            parts = urlsplit(request.url)
            if parts.scheme not in {"http", "https"}:
                await route.continue_()
                return
            host = (parts.hostname or "").rstrip(".").lower()
            if not host or not self._site_domain or _registrable_domain(host) == self._site_domain:
                await route.continue_()
                return
            if request.resource_type in _NON_ESSENTIAL_THIRD_PARTY_TYPES:
                await route.abort("blockedbyclient")
                return
            if host in self._slow_third_party_hosts:
                await route.abort("timedout")
                return
            try:
                response = await route.fetch(timeout=self._third_party_timeout_ms)
            except Exception:
                self._slow_third_party_hosts.add(host)
                await route.abort("timedout")
                return
            await route.fulfill(response=response)
        except Exception:
            pass

    async def _remember_page(self, page, url="", **_):
        self.page = page
        if url:
            domain = _registrable_domain(urlsplit(url).hostname)
            if domain:
                self._site_domain = domain
        if page is not None and id(page) not in self._routed_pages and hasattr(page, "route"):
            await page.route("**/*", self._handle_subresource_route)
            self._routed_pages.add(id(page))
        return page

    def _run_config(self, *, js_only=False, include_controls=False, wait_until=None):
        from crawl4ai import CacheMode, CrawlerRunConfig
        from crawl4ai.content_filter_strategy import PruningContentFilterLXML
        from crawl4ai.markdown_generation_strategy import DefaultMarkdownGenerator

        return CrawlerRunConfig(
            session_id="trendradar",
            cache_mode=CacheMode.DISABLED,
            verbose=False,
            js_only=js_only,
            wait_until=wait_until or ("networkidle" if include_controls else "domcontentloaded"),
            delay_before_return_html=0.5 if include_controls else 0.3,
            page_timeout=self.timeout_ms,
            markdown_generator=DefaultMarkdownGenerator(content_filter=PruningContentFilterLXML()),
        )

    async def _serialize_result(self, result, *, include_controls=False):
        markdown_result = result.markdown
        fit_markdown = (getattr(markdown_result, "fit_markdown", "") or "").strip() if markdown_result else ""
        raw_markdown = (getattr(markdown_result, "raw_markdown", "") or "").strip() if markdown_result else ""
        metadata = result.metadata if isinstance(result.metadata, dict) else {}
        page_url = self.page.url if self.page is not None else (result.redirected_url or result.url)
        title = (metadata.get("title") or "").strip()
        if not title and self.page is not None:
            title = (await self.page.title() or "").strip()
        payload = {
            "url": page_url,
            "status": result.status_code or 0,
            "title": title,
            "metadata": metadata,
            "markdown": fit_markdown or raw_markdown,
            "raw_markdown": raw_markdown,
            "links": result.links if isinstance(result.links, dict) else {},
            "tables": result.tables if isinstance(result.tables, list) else [],
        }
        if include_controls and self.page is not None:
            controls = await self.page.evaluate(_PAGINATION_CONTROLS_JS)
            payload["entries"] = controls.get("entries", [])
            payload["groups"] = controls.get("groups", [])
        return payload

    async def _open(self, url, include_controls=False):
        from crawl4ai import AsyncWebCrawler, BrowserConfig

        self._site_domain = _registrable_domain(urlsplit(url).hostname)
        if self.crawler is None:
            self.crawler = AsyncWebCrawler(config=BrowserConfig(
                browser_type="chromium", headless=True, verbose=False, ignore_https_errors=False,
            ))
            self.crawler.crawler_strategy.set_hook("before_goto", self._remember_page)
            await self.crawler.start()
        result = await self.crawler.arun(url=url, config=self._run_config(js_only=False, include_controls=include_controls))
        if (
            include_controls
            and not result.success
            and "timeout" in (result.error_message or "").lower()
            and self.page is not None
            and urlsplit(getattr(self.page, "url", "")).scheme in {"http", "https"}
        ):
            try:
                await self.page.wait_for_load_state("domcontentloaded", timeout=2000)
            except Exception:
                pass
            result = await self.crawler.arun(
                url=self.page.url,
                config=self._run_config(js_only=True, include_controls=True, wait_until="domcontentloaded"),
            )
        if self.page is None or (not result.success and not result.status_code):
            raise RuntimeError(result.error_message or "Crawl4AI 未能打开页面")
        return await self._serialize_result(result, include_controls=include_controls)

    async def _read(self, include_controls=False):
        result = await self.crawler.arun(url=self.page.url, config=self._run_config(js_only=True, include_controls=include_controls))
        if not result.success and not result.status_code:
            raise RuntimeError(result.error_message or "Crawl4AI 未能读取当前页面")
        return await self._serialize_result(result, include_controls=include_controls)

    async def execute(self, command, *args):
        if command == "open":
            url = args[0]
            include_controls = bool(args[1]) if len(args) > 1 else False
            return await self._open(url, include_controls=include_controls)
        if command == "close":
            await self.close()
            return {}
        if self.page is None:
            raise RuntimeError("Crawl4AI 会话尚未打开页面")
        if command == "read":
            include_controls = bool(args[0]) if args else False
            return await self._read(include_controls=include_controls)
        if command == "llm":
            return await self._extract_with_llm(*args)

        target = self.page.locator(args[0]).first
        if command == "click":
            before_url = self.page.url
            try:
                before_text = await self.page.evaluate("() => document.body ? document.body.innerText : ''")
            except Exception:
                before_text = ""
            await target.click(timeout=self.timeout_ms)
            for _ in range(25):
                await self.page.wait_for_timeout(150)
                if self.page.url != before_url:
                    break
                try:
                    current_text = await self.page.evaluate("() => document.body ? document.body.innerText : ''")
                    if current_text and current_text != before_text:
                        break
                except Exception:
                    break
            try:
                await self.page.wait_for_load_state("networkidle", timeout=min(self.timeout_ms, 4000))
            except Exception:
                pass
        elif command == "scrollintoview":
            await target.scroll_into_view_if_needed(timeout=self.timeout_ms)
        elif command == "fill":
            await target.fill(args[1], timeout=self.timeout_ms)
        else:
            raise ValueError(f"不支持的浏览器操作：{command}")
        return {}

    async def _extract_with_llm(self, settings, instruction, content, schema, required_key, max_tokens=1800):
        from crawl4ai import LLMConfig, LLMExtractionStrategy

        strategy = LLMExtractionStrategy(
            llm_config=LLMConfig(
                provider=settings["provider"],
                api_token=settings.get("api_token"),
                base_url=settings.get("base_url"),
                temperature=0,
                max_tokens=max_tokens,
                backoff_max_attempts=1,
            ),
            instruction=instruction,
            extraction_type="schema",
            schema=schema,
            apply_chunking=False,
            force_json_response=True,
            verbose=False,
            extra_args={"timeout": settings.get("timeout", 60)},
        )
        blocks = await strategy.arun(self.page.url, [content])
        if not isinstance(blocks, list):
            raise RuntimeError("Crawl4AI LLM 未返回有效的提取结果")
        errors = [block for block in blocks if isinstance(block, dict) and block.get("error")]
        valid = [block for block in blocks if isinstance(block, dict) and not block.get("error")]
        matches = [block for block in valid if required_key in block]
        if matches:
            return {key: value for key, value in matches[0].items() if key not in {"index", "error"}}
        if required_key == "items" and valid and all("url" in block and "title" in block for block in valid):
            return {"items": [{k: v for k, v in block.items() if k not in {"index", "error"}} for block in valid]}
        if errors:
            detail = errors[0].get("content") or errors[0].get("message") or str(errors[0])
            raise RuntimeError(f"Crawl4AI LLM 提取失败：{str(detail)[:200]}")
        raise RuntimeError("Crawl4AI LLM 未返回有效的提取结果")

    async def close(self):
        if self.crawler is not None:
            try:
                await self.crawler.close()
            finally:
                self.crawler = None
                self.page = None
                self._routed_pages.clear()
                self._slow_third_party_hosts.clear()
                self._site_domain = ""
        else:
            self._routed_pages.clear()
            self._slow_third_party_hosts.clear()
            self._site_domain = ""


async def serve(timeout, output):
    worker = BrowserWorker(timeout)
    try:
        while line := await asyncio.to_thread(sys.stdin.readline):
            try:
                command, *args = json.loads(line)
                reply = {"data": await worker.execute(command, *args)}
            except Exception as error:
                reply = {"error": " ".join(str(error).split())[:400] or type(error).__name__}
            print(json.dumps(reply), file=output, flush=True)
            if "data" in reply and command == "close":
                break
    finally:
        await worker.close()


if __name__ == "__main__":
    protocol = sys.stdout
    with TemporaryDirectory(prefix="trendradar-crawl4ai-") as directory, redirect_stdout(sys.stderr):
        os.environ["CRAWL4_AI_BASE_DIRECTORY"] = directory
        os.environ["CRAWL4AI_NO_CLOUD_NOTICE"] = "1"
        os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
        asyncio.run(serve(*sys.argv[1:], protocol))
