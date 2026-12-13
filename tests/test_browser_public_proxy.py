import socket
import unittest
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock, patch

from trendradar.crawler.agent_browser import public_dns, public_proxy
from trendradar.crawler.agent_browser.public_dns import DEFAULT_DNS_PROVIDERS


def resolved_address(address, port=443):
    if ":" in address:
        family = socket.AF_INET6
        endpoint = (address, port, 0, 0)
    else:
        family = socket.AF_INET
        endpoint = (address, port)
    return (family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", endpoint)


class PublicDnsTests(unittest.TestCase):
    def test_uses_bundled_ca_certificates_with_normal_tls_validation(self):
        public_dns._tls_context.cache_clear()
        self.addCleanup(public_dns._tls_context.cache_clear)
        with (
            patch.object(public_dns.ssl, "create_default_context") as context,
            patch.object(public_dns, "where", return_value="/certs/ca.pem"),
        ):
            self.assertIs(public_dns._tls_context(), context.return_value)
            context.assert_called_once_with()
            context.return_value.load_verify_locations.assert_called_once_with(cafile="/certs/ca.pem")


class PublicProxyDestinationTests(unittest.TestCase):
    def test_rejects_non_public_destinations_before_opening_a_socket(self):
        for address in (
            "0.0.0.0", "127.0.0.1", "10.0.0.9", "172.17.0.2", "192.168.1.1",
            "169.254.169.254", "100.64.0.1", "224.0.0.1", "240.0.0.1",
            "::", "::1", "fc00::1", "fe80::1", "ff02::1", "::ffff:127.0.0.1",
            "::ffff:192.168.1.1", "64:ff9b::7f00:1", "2002:7f00:1::",
        ):
            with (
                self.subTest(address=address),
                patch.object(public_proxy.socket, "getaddrinfo", return_value=[resolved_address(address)]),
                patch.object(public_proxy.socket, "socket") as socket_factory,
            ):
                with self.assertRaises(public_proxy._DestinationBlocked):
                    public_proxy._connect_public("publisher.example", 443, timeout=1)
                socket_factory.assert_not_called()

    def test_rejects_a_public_dns_answer_mixed_with_an_internal_address(self):
        answers = [resolved_address("1.1.1.1"), resolved_address("127.0.0.1")]
        with (
            patch.object(public_proxy.socket, "getaddrinfo", return_value=answers),
            patch.object(public_proxy.socket, "socket") as socket_factory,
        ):
            with self.assertRaises(public_proxy._DestinationBlocked):
                public_proxy._connect_public("publisher.example", 443, timeout=1)
        socket_factory.assert_not_called()

    def test_connects_to_the_validated_ip_without_resolving_the_name_again(self):
        for address in ("1.1.1.1", "2606:4700:4700::1111"):
            endpoint = resolved_address(address, port=8443)
            connection = Mock()
            with (
                self.subTest(address=address),
                patch.object(public_proxy.socket, "getaddrinfo", return_value=[endpoint]) as resolve,
                patch.object(public_proxy, "resolve_public_dns") as fallback,
                patch.object(public_proxy.socket, "socket", return_value=connection) as socket_factory,
            ):
                self.assertIs(public_proxy._connect_public("cdn.example", 8443, timeout=1), connection)
                resolve.assert_called_once_with("cdn.example", 8443, type=socket.SOCK_STREAM)
                fallback.assert_not_called()
                socket_factory.assert_called_once_with(*endpoint[:3])
                connection.connect.assert_called_once_with(endpoint[4])
                connection.close.assert_not_called()

    def test_synthetic_dns_answers_are_replaced_with_a_validated_public_address(self):
        synthetic = [resolved_address("198.18.0.1"), resolved_address("198.19.255.254")]
        public = resolved_address("1.1.1.1")
        with (
            patch.object(public_proxy.socket, "getaddrinfo", return_value=synthetic) as resolve,
            patch.object(public_proxy, "resolve_public_dns", return_value=[public[4][0]]) as public_dns,
            patch.object(public_proxy.socket, "socket") as socket_factory,
        ):
            connection = public_proxy._connect_public("cdn.example.org", 443, timeout=1)

        resolve.assert_called_once_with("cdn.example.org", 443, type=socket.SOCK_STREAM)
        public_dns.assert_called_once_with("cdn.example.org", 1, providers=DEFAULT_DNS_PROVIDERS)
        socket_factory.assert_called_once_with(*public[:3])
        connection.connect.assert_called_once_with(public[4])

    def test_synthetic_dns_fallback_rejects_a_non_public_answer(self):
        with (
            patch.object(public_proxy.socket, "getaddrinfo", return_value=[resolved_address("198.18.0.1")]),
            patch.object(public_proxy, "resolve_public_dns", return_value=["1.1.1.1", "10.0.0.1"]) as public_dns,
            patch.object(public_proxy.socket, "socket") as socket_factory,
        ):
            with self.assertRaises(public_proxy._DestinationBlocked):
                public_proxy._connect_public("cdn.example.org", 443, timeout=1)

        public_dns.assert_called_once_with("cdn.example.org", 1, providers=DEFAULT_DNS_PROVIDERS)
        socket_factory.assert_not_called()

    def test_synthetic_dns_uses_configured_providers_and_pins_the_validated_result(self):
        providers = public_dns.parse_dns_providers([
            {"endpoint": "https://dns.example.org/resolve", "bootstrap_ips": ["9.9.9.9"]},
        ])
        with (
            patch.object(public_proxy.socket, "getaddrinfo", return_value=[resolved_address("198.18.0.1")]),
            patch.object(public_proxy, "resolve_public_dns", return_value=["93.184.216.34"]) as resolve,
            patch.object(public_proxy.socket, "socket") as socket_factory,
        ):
            connection = public_proxy._connect_public("cdn.example.org", 8443, timeout=1, providers=providers)

        resolve.assert_called_once_with("cdn.example.org", 1, providers=providers)
        socket_factory.assert_called_once_with(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
        connection.connect.assert_called_once_with(("93.184.216.34", 8443))

    def test_disabled_fallback_keeps_synthetic_dns_destinations_blocked(self):
        with (
            patch.object(public_proxy.socket, "getaddrinfo", return_value=[resolved_address("198.18.0.1")]),
            patch.object(public_proxy, "resolve_public_dns") as fallback,
            patch.object(public_proxy.socket, "socket") as socket_factory,
        ):
            with self.assertRaises(public_proxy._DestinationBlocked):
                public_proxy._connect_public("cdn.example.org", 443, timeout=1, providers=())
            fallback.assert_not_called()
            socket_factory.assert_not_called()

    def test_private_local_or_mixed_answers_do_not_trigger_external_dns(self):
        synthetic = "198.18.0.1"
        cases = (
            (synthetic, (synthetic,)),
            ("localhost", (synthetic,)),
            ("printer", (synthetic,)),
            ("printer.local", (synthetic,)),
            ("router.internal", (synthetic,)),
            ("cdn.example.org", ("127.0.0.1",)),
            ("cdn.example.org", (synthetic, "127.0.0.1")),
            ("cdn.example.org", (synthetic, "1.1.1.1")),
        )
        for name, answers in cases:
            with (
                self.subTest(name=name, answers=answers),
                patch.object(
                    public_proxy.socket, "getaddrinfo", return_value=[resolved_address(a) for a in answers],
                ),
                patch.object(public_proxy, "resolve_public_dns") as public_dns,
                patch.object(public_proxy.socket, "socket") as socket_factory,
            ):
                with self.assertRaises(public_proxy._DestinationBlocked):
                    public_proxy._connect_public(name, 443, timeout=1)
                public_dns.assert_not_called()
                socket_factory.assert_not_called()


def run_proxy_request(request):
    server = SimpleNamespace(request_timeout=1, dns_providers=DEFAULT_DNS_PROVIDERS, track=closing)
    client, accepted = socket.socketpair()
    with client:
        with accepted:
            client.sendall(request)
            client.shutdown(socket.SHUT_WR)
            public_proxy._RequestHandler(accepted, ("127.0.0.1", 0), server)
        with client.makefile("rb") as response:
            return response.read()


class PublicProxyRequestTests(unittest.TestCase):
    def test_connect_blocks_loopback_before_opening_an_upstream_connection(self):
        with patch.object(public_proxy.socket, "getaddrinfo", return_value=[resolved_address("127.0.0.1")]):
            response = run_proxy_request(b"CONNECT 127.0.0.1:443 HTTP/1.1\r\nHost: 127.0.0.1:443\r\n\r\n")
        self.assertTrue(response.startswith(b"HTTP/1.1 403 "), response)

    def test_connect_preserves_tunnel_payload_sent_with_the_request(self):
        remote, upstream = socket.socketpair()
        with remote, upstream:
            remote.sendall(b"response bytes")
            remote.shutdown(socket.SHUT_WR)
            with patch.object(public_proxy, "_connect_public", return_value=upstream) as connect:
                response = run_proxy_request(
                    b"CONNECT cdn.example:443 HTTP/1.1\r\nHost: cdn.example:443\r\n\r\nrequest bytes"
                )
            self.assertEqual(remote.recv(1024), b"request bytes")
        self.assertTrue(response.startswith(b"HTTP/1.1 200 Connection Established\r\n"), response)
        self.assertTrue(response.endswith(b"\r\n\r\nresponse bytes"), response)
        connect.assert_called_once_with("cdn.example", 443, 1, providers=DEFAULT_DNS_PROVIDERS)

    def test_http_redirect_destination_is_checked_on_the_next_request(self):
        remote, upstream = socket.socketpair()
        with remote, upstream:
            remote.sendall(
                b"HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1/service\r\nContent-Length: 0\r\n\r\n"
            )
            with patch.object(public_proxy, "_connect_public", return_value=upstream) as connect:
                redirect = run_proxy_request(b"GET http://cdn.example/path?q=1 HTTP/1.1\r\nHost: cdn.example\r\n\r\n")
            self.assertTrue(remote.recv(1024).startswith(b"GET /path?q=1 HTTP/1.1\r\n"))
        connect.assert_called_once_with("cdn.example", 80, 1, providers=DEFAULT_DNS_PROVIDERS)
        self.assertTrue(redirect.startswith(b"HTTP/1.1 302 "), redirect)
        self.assertIn(b"Location: http://127.0.0.1/service\r\n", redirect)

        with patch.object(public_proxy.socket, "getaddrinfo", return_value=[resolved_address("127.0.0.1", port=80)]):
            response = run_proxy_request(b"GET http://127.0.0.1/service HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        self.assertTrue(response.startswith(b"HTTP/1.1 403 "), response)
