"""Web interface tests: login, role gates, forms, CSRF and escaping."""

from __future__ import annotations

import http.cookiejar
import re
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer

from hotel_is.web import Sessions, make_web_handler

from .base import HotelTestCase

CSRF_RE = re.compile(r"name=['\"]_csrf['\"] value=['\"]([^'\"]+)['\"]")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class WebTests(HotelTestCase):
    @classmethod
    def setUpClass(cls):
        from .base import _GLOBAL_APP

        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_web_handler(_GLOBAL_APP, Sessions())
        )
        cls.server.daemon_threads = True
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    # -- helpers ---------------------------------------------------------
    def client(self):
        jar = http.cookiejar.CookieJar()
        return urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(jar), _NoRedirect()
        )

    def call(self, opener, path: str, data: dict | None = None):
        if path in ("/login", "/register") and data is not None and "_csrf" not in data:
            _, page, _ = self.call(opener, path)
            match = CSRF_RE.search(page)
            if match:
                data = dict(data, _csrf=match.group(1))
        payload = urllib.parse.urlencode(data).encode() if data is not None else None
        request = urllib.request.Request(
            self.base + path, data=payload,
            method="POST" if payload is not None else "GET",
        )
        try:
            with opener.open(request, timeout=5) as response:
                return response.status, response.read().decode("utf-8"), response.headers
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace"), exc.headers

    def login(self, opener, name="manager", password="man123"):
        return self.call(opener, "/login", {"login": name, "password": password})

    def csrf(self, opener, path="/bookings") -> str:
        code, body, _ = self.call(opener, path)
        self.assertEqual(code, 200)
        match = CSRF_RE.search(body)
        self.assertIsNotNone(match, "форма без CSRF-токена")
        return match.group(1)

    # -- tests -----------------------------------------------------------
    def test_welcome_page_offers_login_and_registration(self):
        opener = self.client()
        code, body, _ = self.call(opener, "/")
        self.assertEqual(code, 200)
        self.assertIn("href='/login'", body)
        self.assertIn("href='/register'", body)
        code, _, headers = self.call(opener, "/bookings")
        self.assertEqual(code, 303)
        self.assertEqual(headers["Location"], "/")

    def test_manager_sees_dashboard(self):
        opener = self.client()
        self.assertEqual(self.login(opener)[0], 303)
        code, body, _ = self.call(opener, "/")
        self.assertEqual(code, 200)
        self.assertIn("Панель управления", body)
        self.assertIn("Менеджер", body)
        self.assertIn("/bookings", body)
        # Malformed period parameters are a client error, not a 500.
        code, _, _ = self.call(opener, "/board?from=10.12.2026&to=12.12.2026")
        self.assertEqual(code, 400)
        code, _, _ = self.call(opener, "/reports?from=10.12.2026&to=12.12.2026")
        self.assertEqual(code, 400)

    def test_wrong_password_keeps_login_page(self):
        code, body, _ = self.call(
            self.client(), "/login", {"login": "admin", "password": "nope"})
        self.assertEqual(code, 401)
        self.assertIn("Неверный логин или пароль", body)

    def test_cleaner_has_no_reports(self):
        opener = self.client()
        self.login(opener, "cleaner", "clean123")
        code, body, _ = self.call(opener, "/")
        self.assertEqual(code, 200)
        self.assertNotIn("href='/reports'", body)
        code, _, _ = self.call(opener, "/reports")
        self.assertEqual(code, 403)

    def test_booking_created_through_form(self):
        opener = self.client()
        self.login(opener)
        csrf = self.csrf(opener, "/guests")
        code, _, _ = self.call(opener, "/guests/add", {
            "full_name": "Пётр Петров", "passport": "7711223", "phone": "+7 900 000-00-00",
            "_csrf": csrf,
        })
        self.assertEqual(code, 303)
        csrf = self.csrf(opener, "/bookings")
        code, _, headers = self.call(opener, "/bookings/create", {
            "_csrf": csrf, "room": "101", "guests": "1", "tariff_id": "",
            "check_in": self.d1.isoformat(), "check_out": self.d2.isoformat(),
            "passport": "7711223", "wishes": "верхний этаж",
        })
        self.assertEqual(code, 303)
        location = headers["Location"]
        self.assertIn("/booking/BK-", location)
        code, body, _ = self.call(opener, location)
        self.assertEqual(code, 200)
        self.assertIn("Расчёт стоимости", body)
        self.assertIn("13 500,00 ₽", body)
        self.assertIn("верхний этаж", body)

    def test_conflict_is_reported_not_swallowed(self):
        opener = self.client()
        self.login(opener)
        csrf = self.csrf(opener)
        data = {
            "_csrf": csrf, "room": "101", "guests": "1", "tariff_id": "",
            "check_in": self.d1.isoformat(), "check_out": self.d2.isoformat(),
        }
        self.assertEqual(self.call(opener, "/bookings/create", data)[0], 303)
        code, body, _ = self.call(opener, "/bookings/create", data)
        self.assertEqual(code, 409)
        self.assertIn("пересечение", body.lower())

    def test_csrf_token_is_mandatory(self):
        opener = self.client()
        self.login(opener)
        code, _, _ = self.call(opener, "/guests/add", {
            "full_name": "Без Токена", "passport": "000", "phone": "",
        })
        self.assertEqual(code, 400)

    def test_special_requests_are_escaped(self):
        opener = self.client()
        self.login(opener)
        csrf = self.csrf(opener)
        payload = "<script>alert('x')</script>"
        _, _, headers = self.call(opener, "/bookings/create", {
            "_csrf": csrf, "room": "201", "guests": "1", "tariff_id": "",
            "check_in": self.d1.isoformat(), "check_out": self.d2.isoformat(),
            "wishes": payload,
        })
        code, body, _ = self.call(opener, headers["Location"])
        self.assertEqual(code, 200)
        self.assertIn("&lt;script&gt;", body)
        self.assertNotIn("<script>alert('x')</script>", body)

    def test_logout_closes_the_session(self):
        opener = self.client()
        self.login(opener)
        csrf = self.csrf(opener, "/")
        code, _, headers = self.call(opener, "/logout", {"_csrf": csrf})
        self.assertEqual(code, 303)
        self.assertEqual(headers["Location"], "/login")
        code, body, _ = self.call(opener, "/")
        self.assertEqual(code, 200)
        self.assertIn("href='/register'", body)


# The demo must be repeatable: a teacher runs it more than once.
class DemoCommandTests(unittest.TestCase):
    def test_demo_runs_twice(self):
        import contextlib
        import io

        from hotel_is.cli import main

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            self.assertEqual(main(["demo"]), 0)
            self.assertEqual(main(["demo"]), 0)
        self.assertEqual(buffer.getvalue().count("Демонстрация завершена без ошибок"), 2)
