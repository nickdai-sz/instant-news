import json
import socket
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

from trendradar.crawler.agent_browser import public_dns


LOOKUP_HOST = "publisher.example.org"


def record_response(target, *, ipv4="93.184.216.34", ipv6="2606:2800:220:1:248:1893:25c8:1946"):
    query = parse_qs(urlsplit(target).query)
    record_type = int(query["type"][0])
    address = ipv4 if record_type == 1 else ipv6
    return {
        "Status": 0,
        "Answer": [{"type": record_type, "data": address, "TTL": 60}] if address else [],
    }


class PublicDnsProviderTests(unittest.TestCase):
    def setUp(self):
        cache = patch.dict(public_dns._CACHE, clear=True)
        cache.start()
        self.addCleanup(cache.stop)

    def test_default_providers_have_domestic_endpoints_and_fixed_addresses(self):
        defaults = public_dns.parse_dns_providers(None)
        self.assertEqual(defaults, public_dns.DEFAULT_DNS_PROVIDERS)
        self.assertEqual(
            [(provider.endpoint, provider.bootstrap_ips) for provider in defaults],
            [
                ("https://dns.alidns.com/resolve", ("223.5.5.5", "223.6.6.6")),
                ("https://doh.pub/dns-query", ("1.12.12.12", "120.53.53.53")),
            ],
        )
        self.assertEqual(public_dns.parse_dns_providers([]), ())

    def test_rejects_insecure_endpoints_and_nonpublic_bootstrap_addresses(self):
        endpoint = "https://dns.example.org/resolve"
        invalid_providers = (
            {"endpoint": "http://dns.example.org/resolve", "bootstrap_ips": ["9.9.9.9"]},
            {"endpoint": "https://user@dns.example.org/resolve", "bootstrap_ips": ["9.9.9.9"]},
            {"endpoint": f"{endpoint}?other=1", "bootstrap_ips": ["9.9.9.9"]},
            {"endpoint": endpoint, "bootstrap_ips": []},
        )
        for config in invalid_providers:
            with self.subTest(config=config), self.assertRaises(ValueError):
                public_dns.parse_dns_providers([config])

        for address in (
            "localhost", "127.0.0.1", "10.0.0.1", "169.254.169.254", "198.18.0.1",
            "::1", "::ffff:192.168.1.1", "fe80::1",
        ):
            with self.subTest(address=address), self.assertRaises(ValueError):
                public_dns.parse_dns_providers([{"endpoint": endpoint, "bootstrap_ips": [address]}])

    def test_primary_uses_its_path_and_bootstrap_address_for_a_and_aaaa(self):
        primary, _ = public_dns.DEFAULT_DNS_PROVIDERS

        def reply(provider, address, target, deadline):
            self.assertEqual(provider, primary)
            self.assertEqual(address, "223.5.5.5")
            return record_response(target)

        with patch.object(public_dns, "_request", side_effect=reply) as request:
            result = public_dns.resolve_public_dns(LOOKUP_HOST, 12)

        self.assertEqual(result, ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"])
        self.assertCountEqual(
            [call.args[2] for call in request.call_args_list],
            [f"/resolve?name={LOOKUP_HOST}&type=1", f"/resolve?name={LOOKUP_HOST}&type=28"],
        )

    def test_primary_network_failure_falls_back_within_the_same_deadline(self):
        primary, backup = public_dns.DEFAULT_DNS_PROVIDERS

        def reply(provider, address, target, deadline):
            self.assertGreater(deadline, 100)
            self.assertLessEqual(deadline, 112)
            if provider == primary:
                raise TimeoutError("primary unavailable")
            self.assertEqual(provider, backup)
            self.assertEqual(address, "1.12.12.12")
            self.assertTrue(target.startswith(f"/dns-query?name={LOOKUP_HOST}&type="), target)
            return record_response(target)

        with (
            patch.object(public_dns, "monotonic", return_value=100),
            patch.object(public_dns, "_request", side_effect=reply) as request,
        ):
            result = public_dns.resolve_public_dns(LOOKUP_HOST, 12)

        self.assertEqual(result, ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"])
        self.assertEqual([call.args[0] for call in request.call_args_list], [primary] * 4 + [backup] * 2)
        self.assertCountEqual(
            [call.args[1] for call in request.call_args_list if call.args[0] == primary],
            ["223.5.5.5", "223.6.6.6"] * 2,
        )

    def test_confirmed_nxdomain_and_disabled_fallback_do_not_query_backup(self):
        primary, _ = public_dns.DEFAULT_DNS_PROVIDERS
        with patch.object(public_dns, "_request", return_value={"Status": 3}) as request:
            self.assertEqual(public_dns.resolve_public_dns(LOOKUP_HOST, 12, providers=()), [])
            request.assert_not_called()
            self.assertEqual(public_dns.resolve_public_dns(LOOKUP_HOST, 12), [])

        self.assertEqual([call.args[0] for call in request.call_args_list], [primary, primary])

    def test_cache_is_separate_for_different_configured_providers(self):
        first = public_dns.parse_dns_providers([
            {"endpoint": "https://dns.example.org/a", "bootstrap_ips": ["9.9.9.9"]},
        ])
        second = public_dns.parse_dns_providers([
            {"endpoint": "https://dns.example.org/b", "bootstrap_ips": ["9.9.9.9"]},
        ])

        def reply(provider, address, target, deadline):
            return record_response(
                target, ipv4="93.184.216.34" if provider in first else "93.184.216.35", ipv6=None,
            )

        with patch.object(public_dns, "_request", side_effect=reply) as request:
            self.assertEqual(public_dns.resolve_public_dns(LOOKUP_HOST, 12, providers=first), ["93.184.216.34"])
            self.assertEqual(public_dns.resolve_public_dns(LOOKUP_HOST, 12, providers=second), ["93.184.216.35"])
            self.assertEqual(
                public_dns.resolve_public_dns(LOOKUP_HOST.upper() + ".", 12, providers=first),
                ["93.184.216.34"],
            )
            self.assertEqual(request.call_count, 4)

    def test_network_request_pins_ip_and_authenticates_provider_hostname(self):
        _, backup = public_dns.DEFAULT_DNS_PROVIDERS
        target = f"/dns-query?name={LOOKUP_HOST}&type=1"
        raw_socket = MagicMock()
        secured_socket = MagicMock()
        tls = MagicMock()
        tls.wrap_socket.return_value.__enter__.return_value = secured_socket
        response = MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.getheader.return_value = "application/json"
        response.isclosed.side_effect = (False, True)
        payload = record_response(target)
        response.read1.return_value = json.dumps(payload).encode()

        with (
            patch.object(public_dns.socket, "socket") as make_socket,
            patch.object(public_dns.socket, "getaddrinfo") as system_dns,
            patch.object(public_dns, "_tls_context", return_value=tls),
            patch.object(public_dns, "HTTPConnection") as http,
        ):
            make_socket.return_value.__enter__.return_value = raw_socket
            http.return_value.getresponse.return_value = response
            actual = public_dns._request(backup, "1.12.12.12", target, public_dns.monotonic() + 12)

        self.assertEqual(actual, payload)
        make_socket.assert_called_once_with(socket.AF_INET, socket.SOCK_STREAM)
        raw_socket.connect.assert_called_once_with(("1.12.12.12", 443))
        tls.wrap_socket.assert_called_once_with(raw_socket, server_hostname="doh.pub")
        http.assert_called_once_with("doh.pub", 443)
        self.assertIs(http.return_value.sock, secured_socket)
        self.assertIs(http.return_value.auto_open, False)
        http.return_value.request.assert_called_once_with(
            "GET", target, headers={"Accept": "application/dns-json", "Connection": "close"},
        )
        system_dns.assert_not_called()
