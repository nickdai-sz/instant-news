from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase
from urllib.parse import urlencode

import bcrypt

from webhook_receiver.__main__ import Inbox, InboxServer


class InboxLoginTests(TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        password_file = Path(temp) / "htpasswd"
        password_file.write_bytes(b"radar:" + bcrypt.hashpw(b"test-password", bcrypt.gensalt(rounds=4)))
        self.server = self.enterContext(InboxServer(
            0, Inbox(Path(temp) / "inbox.db"), public_host="radar.example", password_file=password_file,
        ))
        worker = Thread(target=self.server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, *, form=None, cookie=None, origin=None, local=False):
        headers = {"Host": f"127.0.0.1:{self.server.server_port}" if local else "radar.example"}
        if cookie:
            headers["Cookie"] = cookie
        if origin:
            headers["Origin"] = origin
        body = None
        if form:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            body = urlencode(form)
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        try:
            connection.request(method, path, body, headers)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def test_login_guards_pages_and_apis_and_logout_revokes_cookie(self):
        status, headers, _ = self.request("GET", "/channels")
        self.assertEqual((status, headers["Location"]), (303, "/login?next=/channels"))
        self.assertEqual(self.request("GET", "/login?next=/channels")[0], 200)
        self.assertEqual(self.request("GET", "/api/deliveries")[0], 401)
        self.assertEqual(self.request("GET", "/api/v1/articles")[0], 401)
        self.assertEqual(self.request("POST", "/api/v1/collection/run")[0], 401)
        self.assertEqual(self.request("PATCH", "/api/v1/collection")[0], 401)
        self.assertEqual(self.request("DELETE", "/api/v1/channels/example")[0], 401)
        self.assertEqual(self.request("POST", "/webhook")[0], 404)
        self.assertEqual(self.request("GET", "/api/deliveries", local=True)[0], 200)
        self.assertEqual(self.request("GET", "/__login_ready", local=True)[0], 204)

        form = {"username": "radar", "password": "test-password", "next": "/channels"}
        origin = "https://radar.example"
        self.assertEqual(self.request("POST", "/login", form=form, origin="https://other.example")[0], 403)
        wrong = self.request("POST", "/login", form={**form, "password": "wrong"}, origin=origin)
        self.assertEqual(wrong[0], 401)
        self.assertNotIn("Set-Cookie", wrong[1])

        status, headers, _ = self.request("POST", "/login", form=form, origin=origin)
        self.assertEqual((status, headers["Location"]), (303, "/channels"))
        cookie, *attributes = headers["Set-Cookie"].split("; ")
        self.assertTrue(cookie.startswith("__Host-trendradar="))
        self.assertTrue({"Secure", "HttpOnly", "SameSite=Strict", "Path=/"}.issubset(attributes))
        self.assertEqual(self.request("GET", "/channels", cookie=cookie)[0], 200)
        self.assertEqual(self.request("GET", "/api/deliveries", cookie=cookie)[0], 200)
        self.assertEqual(self.request("GET", "/api/v1/articles", cookie=cookie)[0], 200)
        self.assertEqual(self.request("PATCH", "/api/v1/collection", cookie=cookie)[0], 403)
        self.assertEqual(self.request("POST", "/webhook", cookie=cookie)[0], 404)

        self.assertEqual(self.request("POST", "/logout", cookie=cookie, origin="https://other.example")[0], 403)
        status, headers, _ = self.request("POST", "/logout", cookie=cookie, origin=origin)
        self.assertEqual((status, headers["Location"]), (303, "/login"))
        self.assertIn("Max-Age=0", headers["Set-Cookie"])
        self.assertEqual(self.request("GET", "/api/deliveries", cookie=cookie)[0], 401)

    def test_login_restricts_return_location(self):
        status, headers, _ = self.request(
            "POST", "/login", origin="https://radar.example",
            form={"username": "radar", "password": "test-password", "next": "//other.example"},
        )
        self.assertEqual((status, headers["Location"]), (303, "/"))
