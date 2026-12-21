"""Permission holes: room status and payments are administrator-only."""

from __future__ import annotations

import http.cookiejar
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer

from hotel_is.errors import ForbiddenError
from hotel_is.web import Sessions, make_web_handler

from .base import HotelTestCase

CSRF_RE = re.compile(r"name=['\"]_csrf['\"] value=['\"]([^'\"]+)['\"]")


class PermissionTests(HotelTestCase):
    # -- facade ------------------------------------------------------------
    def test_cleaner_cannot_change_room_status(self):
        with self.assertRaises(ForbiddenError):
            self.app.set_room_unavailable("101", "поломка", actor=self.cleaner)
        with self.assertRaises(ForbiddenError):
            self.app.resolve_unavailable("101", "cancel", actor=self.cleaner)

    def test_manager_cannot_change_room_status(self):
        with self.assertRaises(ForbiddenError):
            self.app.set_room_unavailable("101", "поломка", actor=self.manager)
        with self.assertRaises(ForbiddenError):
            self.app.resolve_unavailable("101", "cancel", actor=self.manager)

    def test_admin_changes_room_status(self):
        result = self.app.set_room_unavailable("101", "ремонт", actor=self.admin)
        self.assertEqual(result["room"], "101")
        self.assertEqual(self.app.rooms.get("101").status.value, "UNAVAILABLE")
        self.app.resolve_unavailable("101", "cancel", actor=self.admin)
        self.assertEqual(self.app.rooms.get("101").status.value, "FREE")

    def test_only_admin_marks_invoice_paid(self):
        b = self.booking()
        for actor in (self.manager, self.cleaner, self.head):
            with self.assertRaises(ForbiddenError):
                self.app.pay_invoice(b.id, actor=actor)
        self.assertEqual(self.app.invoice(b.id, actor=self.manager)["paid"], 0)
        self.app.pay_invoice(b.id, actor=self.admin)
        self.assertEqual(self.app.invoice(b.id, actor=self.manager)["paid"], 1)

    def test_manager_cannot_configure_tariffs(self):
        with self.assertRaises(ForbiddenError):
            self.app.add_tariff("Хитрый", "1.00", "0.00", 0, actor=self.manager)

    def test_manager_keeps_working_permissions(self):
        b = self.booking()
        self.app.check_in(b.id, self.d1.isoformat(), actor=self.manager)
        self.app.check_out(b.id, self.d2.isoformat(), actor=self.manager)
        self.assertTrue(self.app.invoice(b.id, actor=self.manager))
        self.assertTrue(self.app.list_cleaning_tasks(actor=self.manager))
        self.app.add_service_to_booking(
            self.booking(room="102").id, 1, 1, actor=self.manager)


class PermissionWebTests(HotelTestCase):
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

    def client(self):
        jar = http.cookiejar.CookieJar()
        return urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(jar), _NoRedirect()
        )

    def call(self, opener, path, data=None):
        if path in ("/login", "/register") and data is not None and "_csrf" not in data:
            _, page, _ = self.call(opener, path)
            match = CSRF_RE.search(page)
            if match:
                data = dict(data, _csrf=match.group(1))
        payload = urllib.parse.urlencode(data).encode() if data is not None else None
        request = urllib.request.Request(
            self.base + path, data=payload,
            method="POST" if payload is not None else "GET")
        try:
            with opener.open(request, timeout=5) as response:
                return response.status, response.read().decode("utf-8"), response.headers
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace"), exc.headers

    def login(self, opener, name, password):
        return self.call(opener, "/login", {"login": name, "password": password})

    def csrf(self, opener, path):
        code, body, _ = self.call(opener, path)
        self.assertEqual(code, 200)
        match = CSRF_RE.search(body)
        self.assertIsNotNone(match)
        return match.group(1)

    def test_cleaner_does_not_see_room_status_controls(self):
        opener = self.client()
        self.login(opener, "cleaner", "clean123")
        code, body, _ = self.call(opener, "/rooms")
        self.assertEqual(code, 200)
        self.assertNotIn("Пометить недоступным", body)
        csrf = self.csrf(opener, "/cleaning")
        code, _, _ = self.call(opener, "/rooms/unavailable", {
            "room": "101", "reason": "сам себе ремонт", "_csrf": csrf})
        self.assertEqual(code, 403)

    def test_manager_does_not_see_room_status_or_pay_button(self):
        booking = self.booking()
        opener = self.client()
        self.login(opener, "manager", "man123")
        code, rooms, _ = self.call(opener, "/rooms")
        self.assertEqual(code, 200)
        self.assertNotIn("Пометить недоступным", rooms)
        code, card, _ = self.call(opener, f"/booking/{booking.id}")
        self.assertEqual(code, 200)
        self.assertNotIn("Отметить оплату", card)
        csrf = self.csrf(opener, "/bookings")
        code, _, _ = self.call(opener, f"/booking/{booking.id}/pay", {"_csrf": csrf})
        self.assertEqual(code, 403)

    def test_admin_sees_controls_and_can_pay(self):
        booking = self.booking()
        opener = self.client()
        self.login(opener, "admin", "admin123")
        csrf = self.csrf(opener, "/rooms")
        code, rooms, _ = self.call(opener, "/rooms")
        self.assertIn("Пометить недоступным", rooms)
        code, card, _ = self.call(opener, f"/booking/{booking.id}")
        self.assertIn("Отметить оплату", card)
        code, _, headers = self.call(opener, f"/booking/{booking.id}/pay", {"_csrf": csrf})
        self.assertEqual(code, 303)
        self.assertEqual(self.app.invoice(booking.id, actor=self.admin)["paid"], 1)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None
