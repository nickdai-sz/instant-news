"""Website URL restrictions and transient browser error detection."""

import re
from functools import lru_cache
from ipaddress import ip_address
from urllib.parse import urlsplit

from publicsuffixlist import PublicSuffixList


CHALLENGE_TITLE_LABELS = (
    "just a moment", "access denied", "verify you are human", "attention required",
    "captcha", "security check", "request blocked",
    "安全验证", "访问受限", "人机验证", "请求被拦截", "访问被拒绝", "请稍候", "验证码",
)
TRANSIENT_ERROR_MARKERS = (
    "err_network_changed", "err_connection_reset", "err_connection_closed",
    "err_timed_out", "err_name_not_resolved", "err_internet_disconnected",
    "浏览器命令超时",
)
DNS_HOST = re.compile(r"(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*")


class BrowserError(ValueError):
    pass


class RestrictedPage(BrowserError):
    pass


def _normalize_host(host: str | None) -> str:
    return (host or "").rstrip(".").lower()


def _same_site_host(expected: str | None, actual: str | None) -> bool:
    left, right = _normalize_host(expected), _normalize_host(actual)
    if not left or not right:
        return False
    if left == right:
        return True
    return (left == f"www.{right}" and "." in right) or (right == f"www.{left}" and "." in left)


def _expand_allowed_hosts(hosts) -> str:
    expanded = set()
    for raw in hosts:
        host = _normalize_host(raw)
        if not host:
            continue
        expanded.add(host)
        if host.startswith("www.") and host.count(".") >= 2:
            expanded.add(host.removeprefix("www."))
        elif "." in host:
            expanded.add(f"www.{host}")
    return ",".join(sorted(expanded))


@lru_cache(maxsize=1)
def _public_suffixes():
    return PublicSuffixList(accept_unknown=False)


def _ascii_request_host(host):
    try:
        host = _normalize_host(host).encode("idna").decode("ascii")
    except UnicodeError:
        return None
    if DNS_HOST.fullmatch(host):
        return host
    try:
        return str(ip_address(host)) if "%" not in host else None
    except ValueError:
        return None


def _source_allowed_hosts(host, resource_hosts=()) -> str:
    """Scope browser requests to the current publisher using the bundled suffix list."""
    host = _ascii_request_host(host)
    if not host:
        raise BrowserError("渠道地址缺少有效域名")
    allowed = {valid for raw in resource_hosts if (valid := _ascii_request_host(raw))}
    domain = _public_suffixes().privatesuffix(host) if DNS_HOST.fullmatch(host) else None
    if domain:
        # Agent Browser's wildcard also matches the registrable domain itself.
        allowed.add(f"*.{domain}")
    else:
        allowed.add(host)
        if "." in host and not host.replace(".", "").isdigit():
            allowed.update(_expand_allowed_hosts((host,)).split(","))
    return ",".join(sorted(allowed))


def _is_transient_error(error: BrowserError) -> bool:
    if isinstance(error, RestrictedPage):
        return False
    text = str(error).lower()
    return any(marker in text for marker in TRANSIENT_ERROR_MARKERS)


def _public_address(url: str):
    try:
        target = urlsplit(url)
        _ = target.port
    except ValueError:
        return None
    if target.scheme in {"https", "http"} and target.hostname and target.username is None:
        return target
    return None


def _on_site(url: str, origin) -> bool:
    target = _public_address(url)
    return bool(target and target.scheme == "https" and _same_site_host(target.hostname, origin.hostname)
                and (target.port or 443) == (origin.port or 443))
