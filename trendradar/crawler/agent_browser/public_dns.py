"""Resolve public DNS records for environments with synthetic system answers."""

import json
import socket
import ssl
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from functools import lru_cache
from http.client import HTTPConnection, HTTPException
from ipaddress import ip_address
from threading import Lock
from time import monotonic
from urllib.parse import urlencode, urlsplit

from requests.certs import where

from .browser_policy import _ascii_request_host, _is_public_address

_ANSWER_LIMIT = 64 * 1024
_CACHE_SIZE = 256
_MAX_TTL = 300
_CACHE = OrderedDict()
_CACHE_LOCK = Lock()


@dataclass(frozen=True)
class DnsProvider:
    endpoint: str
    bootstrap_ips: tuple[str, ...]
    hostname: str = field(init=False, repr=False, compare=False)
    port: int = field(init=False, repr=False, compare=False)
    path: str = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        if not isinstance(self.endpoint, str) or any(
            char.isspace() or ord(char) < 32 or char in "\\?#\x7f" for char in self.endpoint
        ):
            raise ValueError("DNS 服务端点须为不含查询或片段的 HTTPS 地址")
        try:
            parts = urlsplit(self.endpoint)
            hostname = _ascii_request_host(parts.hostname)
            port = parts.port if parts.port is not None else 443
        except ValueError as error:
            raise ValueError("DNS 服务端点无效") from error
        if parts.scheme != "https" or not hostname or parts.username is not None or parts.netloc.endswith(":") or not port:
            raise ValueError("DNS 服务端点须使用带主机名的 HTTPS 地址")
        try:
            ip_address(hostname)
        except ValueError:
            pass
        else:
            raise ValueError("DNS 服务端点须使用用于 TLS 验证的主机名")
        if not isinstance(self.bootstrap_ips, (list, tuple)) or not self.bootstrap_ips or any(
            not isinstance(address, str) or not _is_public_address(address) for address in self.bootstrap_ips
        ):
            raise ValueError("DNS 启动地址须为公网 IP 列表")

        path = parts.path or "/"
        authority = hostname if port == 443 else f"{hostname}:{port}"
        bootstrap_ips = tuple(dict.fromkeys(str(ip_address(address)) for address in self.bootstrap_ips))
        object.__setattr__(self, "endpoint", f"https://{authority}{path}")
        object.__setattr__(self, "bootstrap_ips", bootstrap_ips)
        object.__setattr__(self, "hostname", hostname)
        object.__setattr__(self, "port", port)
        object.__setattr__(self, "path", path)


DEFAULT_DNS_PROVIDERS = (
    DnsProvider("https://dns.alidns.com/resolve", ("223.5.5.5", "223.6.6.6")),
    DnsProvider("https://doh.pub/dns-query", ("1.12.12.12", "120.53.53.53")),
)


def parse_dns_providers(config) -> tuple[DnsProvider, ...]:
    """Validate an ordered list of resolver endpoints and their numeric addresses."""
    if config is None:
        return DEFAULT_DNS_PROVIDERS
    if not isinstance(config, (list, tuple)):
        raise ValueError("dns_providers 须为列表")
    providers = []
    for provider in config:
        if isinstance(provider, DnsProvider):
            providers.append(provider)
        elif isinstance(provider, dict) and provider.keys() == {"endpoint", "bootstrap_ips"}:
            providers.append(DnsProvider(provider["endpoint"], provider["bootstrap_ips"]))
        else:
            raise ValueError("dns_providers 的每项须填写 endpoint 和 bootstrap_ips")
    return tuple(providers)


@lru_cache(maxsize=1)
def _tls_context():
    context = ssl.create_default_context()
    context.load_verify_locations(cafile=where())
    return context


def _remaining(deadline):
    seconds = deadline - monotonic()
    if seconds <= 0:
        raise TimeoutError("Public DNS lookup timed out")
    return seconds


def _request(provider, address, target, deadline):
    if ip_address(address).version == 6:
        family, endpoint = socket.AF_INET6, (address, provider.port, 0, 0)
    else:
        family, endpoint = socket.AF_INET, (address, provider.port)
    with socket.socket(family, socket.SOCK_STREAM) as connection:
        connection.settimeout(_remaining(deadline))
        # Use the fixed numeric resolver address and authenticate its DNS hostname.
        connection.connect(endpoint)
        connection.settimeout(_remaining(deadline))
        with _tls_context().wrap_socket(connection, server_hostname=provider.hostname) as secured:
            secured.settimeout(_remaining(deadline))
            client = HTTPConnection(provider.hostname, provider.port)
            client.sock = secured
            client.auto_open = False
            client.request("GET", target, headers={"Accept": "application/dns-json", "Connection": "close"})
            secured.settimeout(_remaining(deadline))
            with client.getresponse() as response:
                if response.status != 200:
                    raise OSError("Public DNS resolver failed")
                remaining = _ANSWER_LIMIT + 1
                chunks = []
                while remaining and not response.isclosed():
                    secured.settimeout(_remaining(deadline))
                    chunk = response.read1(remaining)
                    if not chunk:
                        break
                    chunks.append(chunk)
                    remaining -= len(chunk)
                if not remaining:
                    raise ValueError("Public DNS response too large")
                return json.loads(b"".join(chunks))


def _records(payload, query_type):
    if not isinstance(payload, dict) or payload.get("TC"):
        raise ValueError("Invalid public DNS response")
    status = payload.get("Status")
    if type(status) is not int or status not in (0, 3):
        raise OSError("Public DNS returned an unusable status")
    if status == 3:
        return status, [], 0
    records = payload.get("Answer", [])
    if not isinstance(records, list):
        raise ValueError("Invalid public DNS answer")
    addresses = []
    ttl = _MAX_TTL
    for record in records:
        if not isinstance(record, dict) or record.get("type") not in (5, query_type):
            continue
        entry_ttl = record.get("TTL")
        ttl = min(ttl, entry_ttl) if type(entry_ttl) is int and entry_ttl >= 0 else 0
        if record["type"] == query_type:
            value = record.get("data")
            if not isinstance(value, str) or "%" in value:
                raise ValueError("Non-numeric public DNS answer")
            address = ip_address(value)
            if address.version != (4 if query_type == 1 else 6):
                raise ValueError("Wrong address family in public DNS answer")
            addresses.append(str(address))
    return status, addresses, ttl


def _query(provider, hostname, query_type, deadline):
    target = provider.path + "?" + urlencode({"name": hostname, "type": query_type})
    for index, address in enumerate(provider.bootstrap_ips):
        duration = _remaining(deadline) / (len(provider.bootstrap_ips) - index)
        try:
            payload = _request(provider, address, target, monotonic() + duration)
            return _records(payload, query_type)
        except (HTTPException, OSError, ValueError):
            if index == len(provider.bootstrap_ips) - 1:
                raise


def _query_provider(provider, hostname, deadline):
    executor = ThreadPoolExecutor(2)
    try:
        futures = [executor.submit(_query, provider, hostname, family, deadline) for family in (1, 28)]
        completed, _ = wait(futures, timeout=max(0, deadline - monotonic()))
    finally:
        executor.shutdown(wait=False, cancel_futures=True)

    statuses = []
    addresses = []
    ttl = _MAX_TTL
    for future in futures:
        if future not in completed:
            continue
        try:
            status, values, record_ttl = future.result()
        except (HTTPException, OSError, ValueError):
            continue
        statuses.append(status)
        if values:
            addresses.extend(values)
            ttl = min(ttl, record_ttl)
    return list(dict.fromkeys(addresses)), ttl if statuses == [0, 0] else 0, statuses == [3, 3]


def resolve_public_dns(
    hostname: str, timeout: float, providers: tuple[DnsProvider, ...] = DEFAULT_DNS_PROVIDERS,
) -> list[str]:
    """Return numeric A and AAAA answers from the first resolver with addresses."""
    hostname = hostname.rstrip(".").encode("idna").decode("ascii").lower()
    if not hostname or not providers:
        return []
    cache_key = (providers, hostname)
    with _CACHE_LOCK:
        cached = _CACHE.pop(cache_key, None)
        if cached is not None and cached[0] > monotonic():
            _CACHE[cache_key] = cached
            return list(cached[1])

    deadline = monotonic() + timeout
    for index, provider in enumerate(providers):
        now = monotonic()
        if now >= deadline:
            break
        # A slow provider gets only its share of the time, so the backup still
        # has a chance to resolve the name.
        provider_deadline = now + (deadline - now) / (len(providers) - index)
        addresses, ttl, not_found = _query_provider(provider, hostname, provider_deadline)
        if addresses:
            if ttl > 0:
                with _CACHE_LOCK:
                    _CACHE[cache_key] = (monotonic() + ttl, tuple(addresses))
                    while len(_CACHE) > _CACHE_SIZE:
                        _CACHE.popitem(last=False)
            return addresses
        if not_found:
            break
    return []
