"""Resolve a local website adapter from the configured publishing URL."""

from hashlib import sha256
from importlib import import_module
from importlib.util import find_spec

from .browser_policy import BrowserError, _public_address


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


def adapter_module_name(url: str) -> str:
    digest = sha256(canonical_entry_url(url).encode("utf-8")).hexdigest()
    return f"url_{digest}"


def load_website_adapter(url: str):
    """Create a per-collection adapter when the exact entry URL has a module."""
    name = adapter_module_name(url)
    qualified_name = f"{__package__}.adapters.{name}"
    try:
        if find_spec(qualified_name) is None:
            return None
        module = import_module(qualified_name)
        factory = getattr(module, "create_adapter", None)
        if not callable(factory):
            raise TypeError("缺少 create_adapter()")
        adapter = factory()
        for method in ("open", "read", "advance"):
            if not callable(getattr(adapter, method, None)):
                raise TypeError(f"适配器缺少 {method}()")
    except Exception as error:
        raise BrowserError(f"网站适配器 {name} 加载失败：{error}") from error
    return adapter
