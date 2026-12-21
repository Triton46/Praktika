"""REST API smoke tests on an ephemeral port (token auth, no X-Role header)."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from hotel_is.api import make_handler

from .base import HotelTestCase


def _http(url: str, method: str = "GET", data: dict | None = None,
          token: str | None = None):
    body = json.dumps(data).encode("utf-8") if data is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


class ApiTests(HotelTestCase):
    @classmethod
    def setUpClass(cls):
        # base.py creates _GLOBAL_APP; reuse it for the HTTP handler.
        from .base import _GLOBAL_APP

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(_GLOBAL_APP))
        cls.base_url = f"http://127.0.0.1:{cls.server.server_port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.tokens = {}
        for role, (login, password) in {
            "ADMIN": ("admin", "admin123"),
            "MANAGER": ("manager", "man123"),
            "CLEANER": ("cleaner", "clean123"),
            "HEAD": ("head", "head123"),
        }.items():
            code, payload = _http(cls.base_url + "/api/login", "POST",
                                  {"login": login, "password": password})
            if code != 200:
                raise AssertionError(f"login {role} failed: {code} {payload}")
            cls.tokens[role] = payload["token"]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def request(self, path: str, method: str = "GET", data: dict | None = None,
                role: str = "MANAGER"):
        return _http(self.base_url + path, method, data, self.tokens[role])

    def test_health_and_rooms(self):
        code, payload = self.request("/api/health")
        self.assertEqual(code, 200)
        self.assertEqual(payload["status"], "ok")
        # Health is public; every other route requires a token.
        code, payload = _http(self.base_url + "/api/rooms")
        self.assertEqual(code, 401)
        self.assertIn("авторизация", payload["error"])
        code, payload = _http(self.base_url + "/api/rooms", token="bad-token")
        self.assertEqual(code, 401)
        code, payload = _http(self.base_url + "/api/login", "POST",
                              {"login": "manager", "password": "wrong"})
        self.assertEqual(code, 400)
        self.assertIn("Неверный логин", payload["error"])
        code, rooms = self.request("/api/rooms")
        self.assertEqual(code, 200)
        self.assertTrue(any(r["number"] == "101" for r in rooms))

    def test_create_and_conflict(self):
        code, result = self.request("/api/bookings", "POST", {
            "room_number": "101", "check_in": self.d1.isoformat(),
            "check_out": self.d2.isoformat(), "guests_count": 2,
        })
        self.assertEqual(code, 201)
        self.assertIn("id", result)
        code, payload = self.request("/api/bookings", "POST", {
            "room_number": "101", "check_in": self.d1.isoformat(),
            "check_out": self.d2.isoformat(), "guests_count": 1,
        })
        self.assertEqual(code, 409)
        self.assertIn("error", payload)

    def test_role_enforced_via_token(self):
        code, payload = self.request("/api/reports/revenue?from=" + self.d1.isoformat()
                                     + "&to=" + self.d2.isoformat(), role="CLEANER")
        self.assertEqual(code, 403)
        self.assertIn("права", payload["error"])
        code, payload = self.request("/api/reports/revenue?from=" + self.d1.isoformat()
                                     + "&to=" + self.d2.isoformat(), role="HEAD")
        self.assertEqual(code, 200)

    def test_unknown_route(self):
        code, payload = self.request("/api/nope")
        self.assertEqual(code, 404)
        code, payload = self.request("/api/bookings/BK-UNKNOWN")
        self.assertEqual(code, 404)

    def test_booking_card_and_catalog(self):
        _, created = self.request("/api/bookings", "POST", {
            "room_number": "201", "check_in": self.d1.isoformat(),
            "check_out": self.d2.isoformat(), "guests_count": 2,
        })
        code, card = self.request(f"/api/bookings/{created['id']}")
        self.assertEqual(code, 200)
        self.assertEqual(card["status"], "CONFIRMED")
        self.assertGreater(card["total_cents"], 0)
        code, tariffs = self.request("/api/tariffs")
        self.assertEqual(code, 200)
        self.assertTrue(tariffs)
        code, services = self.request("/api/services")
        self.assertEqual(code, 200)
        self.assertEqual(len(services), 3)

    def test_invalid_date_is_400(self):
        code, payload = self.request("/api/bookings", "POST", {
            "room_number": "101", "check_in": "10.12.2026",
            "check_out": "12.12.2026", "guests_count": 1,
        })
        self.assertEqual(code, 400)
        self.assertIn("YYYY-MM-DD", payload["error"])
