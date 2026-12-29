"""Website URL restrictions and transient browser error detection."""

from urllib.parse import urlsplit


CHALLENGE_TITLE_LABELS = (
    "just a moment", "access denied", "verify you are human", "attention required",
    "captcha", "security check", "request blocked",
    "安全验证", "访问受限", "人机验证", "请求被拦截", "访问被拒绝", "请稍候", "验证码",
)
TRANSIENT_ERROR_MARKERS = (
    "err_network_changed", "err_connection_reset", "err_connection_closed",
    "err_timed_out", "err_name_not_resolved", "err_internet_disconnected",
    "浏览器命令超时", "page.goto: timeout", "timed out",
)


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
    return bool(
        target
        and target.scheme in {"https", "http"}
        and (origin.scheme != "https" or target.scheme == "https")
        and _same_site_host(target.hostname, origin.hostname)
        and (target.port or (443 if target.scheme == "https" else 80))
        == (origin.port or (443 if origin.scheme == "https" else 80))
    )


def canonical_entry_url(url: str) -> str:
    """Normalize the authority while retaining the publisher's entry route."""
    parts = _public_address(url) if isinstance(url, str) else None
    if parts is None or parts.scheme != "https":
        raise BrowserError("发布列表须使用 HTTPS 地址")
    host = parts.hostname
    authority = f"[{host}]" if ":" in host else host
    if parts.port not in (None, 443):
        authority += f":{parts.port}"
    return parts._replace(netloc=authority, path=parts.path or "/").geturl()
