"""Connect browser requests only to validated public network addresses."""

import socket
from contextlib import contextmanager, suppress
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address, ip_network
from select import select
from threading import Lock, Thread
from time import monotonic
from urllib.parse import urlsplit

from .browser_policy import _ascii_request_host, _is_public_address, _public_suffixes
from .public_dns import DEFAULT_DNS_PROVIDERS, resolve_public_dns


_BUFFER_SIZE = 65536
_SYNTHETIC_DNS = ip_network("198.18.0.0/15")
_HOP_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "proxy-connection",
    "te", "trailer", "transfer-encoding", "upgrade",
}


class _DestinationBlocked(OSError):
    pass


def _resolve_destination(host, port, timeout, *, providers=DEFAULT_DNS_PROVIDERS):
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not addresses:
        raise OSError("No addresses for browser destination")
    # Some local network clients synthesize benchmarking addresses for every
    # DNS response. Resolve the public name independently and check the result.
    if providers and all(ip_address(address[0]) in _SYNTHETIC_DNS for _, _, _, _, address in addresses):
        name = _ascii_request_host(host)
        if name and _public_suffixes().privatesuffix(name):
            addresses = []
            for value in resolve_public_dns(name, timeout, providers=providers):
                resolved = ip_address(value)
                if resolved.version == 6:
                    family, endpoint = socket.AF_INET6, (str(resolved), port, 0, 0)
                else:
                    family, endpoint = socket.AF_INET, (str(resolved), port)
                addresses.append((family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", endpoint))
            if not addresses:
                raise OSError("No public DNS addresses for browser destination")
    if any(
        not _is_public_address(address[0]) or (family == socket.AF_INET6 and address[3])
        for family, _, _, _, address in addresses
    ):
        raise _DestinationBlocked("Browser destination resolves to a non-public address")
    return addresses


def _connect_public(host, port, timeout, *, providers=DEFAULT_DNS_PROVIDERS):
    deadline = monotonic() + timeout
    last_error = OSError("No reachable addresses for browser destination")
    for family, kind, protocol, _, address in _resolve_destination(host, port, timeout, providers=providers):
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("Timed out connecting to browser destination")
        connection = None
        try:
            connection = socket.socket(family, kind, protocol)
            connection.settimeout(remaining)
            # Connect to the address that was checked, without a second DNS lookup.
            connection.connect(address)
            connection.settimeout(timeout)
        except OSError as error:
            if connection is not None:
                connection.close()
            last_error = error
        else:
            return connection
    raise last_error


def _target(value, *, tunnel):
    if any(char.isspace() or ord(char) < 32 for char in value):
        raise ValueError("Invalid browser request target")
    parts = urlsplit(f"//{value}" if tunnel else value)
    if not parts.hostname or parts.username is not None or parts.fragment:
        raise ValueError("Invalid browser request authority")
    if tunnel:
        if parts.port is None or parts.path or parts.query:
            raise ValueError("CONNECT requires a host and port")
    elif parts.scheme != "http":
        raise ValueError("Expected an absolute HTTP request target")
    port = parts.port if parts.port is not None else 80
    if not port:
        raise ValueError("Invalid browser destination port")
    return parts, port


def _relay(client, upstream, timeout):
    peers = {client: upstream, upstream: client}
    while peers:
        ready, _, _ = select(tuple(peers), (), (), timeout)
        if not ready:
            break
        for source in ready:
            destination = peers[source]
            data = source.recv(_BUFFER_SIZE)
            if data:
                destination.sendall(data)
            else:
                peers.pop(source)
                with suppress(OSError):
                    destination.shutdown(socket.SHUT_WR)


def _hop_headers(headers):
    return _HOP_HEADERS | {
        value.strip().lower() for header in headers.get_all("Connection", ()) for value in header.split(",")
    }


class _RequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    # Reading headers must not consume bytes meant for the CONNECT tunnel.
    rbufsize = 0

    def log_message(self, format, *args):
        return

    def handle(self):
        with suppress(OSError):
            super().handle()

    def _open_public(self, *, tunnel):
        self.close_connection = True
        try:
            parts, port = _target(self.path, tunnel=tunnel)
            upstream = _connect_public(
                parts.hostname, port, self.server.request_timeout, providers=self.server.dns_providers,
            )
        except ValueError:
            self.send_error(400, "Invalid browser request")
        except _DestinationBlocked:
            self.send_error(403, "Browser destination must be public")
        except OSError:
            self.send_error(502, "Browser destination could not be reached")
        else:
            return parts, port, upstream
        return None

    def do_CONNECT(self):
        if destination := self._open_public(tunnel=True):
            _, _, upstream = destination
            with suppress(ValueError), self.server.track(upstream):
                self.send_response_only(200, "Connection Established")
                self.end_headers()
                _relay(self.connection, upstream, self.server.request_timeout)

    def _forward_http(self):
        try:
            lengths = self.headers.get_all("Content-Length", ())
            if self.headers.get("Transfer-Encoding") is not None or len(lengths) > 1:
                raise ValueError("Unsupported HTTP request framing")
            if lengths and not (lengths[0].isascii() and lengths[0].isdecimal()):
                raise ValueError("Invalid HTTP body length")
            remaining = int(lengths[0]) if lengths else 0
        except ValueError:
            self.close_connection = True
            self.send_error(400, "Invalid HTTP request framing")
            return

        destination = self._open_public(tunnel=False)
        if destination is None:
            return
        parts, port, upstream = destination
        target = parts.path or "/"
        if parts.query:
            target += f"?{parts.query}"

        with self.server.track(upstream):
            outgoing = HTTPConnection(parts.hostname, port)
            outgoing.auto_open = False
            outgoing.sock = upstream
            try:
                outgoing.putrequest(self.command, target, skip_host=True, skip_accept_encoding=True)
                outgoing.putheader("Host", parts.netloc)
                outgoing.putheader("Connection", "close")
                excluded = _hop_headers(self.headers) | {"host", "expect", "content-length"}
                for name, value in self.headers.items():
                    if name.lower() not in excluded:
                        outgoing.putheader(name, value)
                if lengths:
                    outgoing.putheader("Content-Length", str(remaining))
                outgoing.endheaders()
                while remaining:
                    data = self.rfile.read(min(remaining, _BUFFER_SIZE))
                    if not data:
                        raise OSError("Incomplete HTTP request body")
                    outgoing.send(data)
                    remaining -= len(data)
                response = outgoing.getresponse()
            except (HTTPException, OSError, ValueError):
                self.send_error(502, "Browser HTTP request failed")
                return

            with response, suppress(HTTPException, OSError):
                self.send_response_only(response.status, response.reason)
                excluded = _hop_headers(response.headers)
                if response.chunked:
                    excluded.add("content-length")
                for name, value in response.getheaders():
                    if name.lower() not in excluded:
                        self.send_header(name, value)
                self.send_header("Connection", "close")
                self.end_headers()
                while data := response.read1(_BUFFER_SIZE):
                    self.wfile.write(data)

    do_GET = do_HEAD = do_POST = do_OPTIONS = do_PUT = do_PATCH = do_DELETE = _forward_http


class _ProxyServer(ThreadingHTTPServer):
    request_queue_size = 64

    def __init__(self, timeout, dns_providers):
        self.request_timeout = timeout
        self.dns_providers = dns_providers
        self._sockets = set()
        self._lock = Lock()
        self._closed = False
        super().__init__(("127.0.0.1", 0), _RequestHandler)

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(self.request_timeout)
        with self._lock:
            self._sockets.add(connection)
        return connection, address

    def shutdown_request(self, request):
        super().shutdown_request(request)
        with self._lock:
            self._sockets.discard(request)

    @contextmanager
    def track(self, connection):
        with connection:
            with self._lock:
                if self._closed:
                    raise OSError("Browser proxy is closed")
                self._sockets.add(connection)
            try:
                yield
            finally:
                with self._lock:
                    self._sockets.discard(connection)

    def close_connections(self):
        with self._lock:
            self._closed = True
            connections, self._sockets = self._sockets, set()
        for connection in connections:
            with suppress(OSError):
                connection.shutdown(socket.SHUT_RDWR)
            connection.close()


class PublicNetworkProxy:
    """A local forward proxy for the lifetime of an Agent Browser instance."""

    def __init__(self, timeout=12, *, dns_providers=DEFAULT_DNS_PROVIDERS):
        self._server = _ProxyServer(timeout, dns_providers)
        self._thread = Thread(
            target=self._server.serve_forever, args=(0.1,), name="browser-public-proxy", daemon=True,
        )
        try:
            self._thread.start()
        except RuntimeError:
            self._server.server_close()
            raise

    @property
    def url(self):
        return f"http://127.0.0.1:{self._server.server_port}"

    def close(self):
        self._server.shutdown()
        self._server.close_connections()
        self._server.server_close()
        self._thread.join()
