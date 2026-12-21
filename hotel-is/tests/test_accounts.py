"""Staff accounts: creation, storage and role checks."""

from __future__ import annotations

import http.cookiejar
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer

from hotel_is.errors import ConflictError, ForbiddenError, ValidationError
from hotel_is.models import Role
from hotel_is.web import Sessions, make_web_handler

from .base import HotelTestCase

CSRF_RE = re.compile(r"name=['\"]_csrf['\"] value=['\"]([^'\"]+)['\"]")


class AccountTests(HotelTestCase):
    def test_account_is_stored_and_can_log_in(self):
        account = self.app.register_user(
            "reception2", "secret123", Role.MANAGER.value,
            "Смирнова Анна", actor=self.admin,
        )
        self.assertEqual(account["login"], "reception2")
        self.assertEqual(account["role"], "MANAGER")
        self.assertEqual(self.app.login("reception2", "secret123"), Role.MANAGER)
        with self.app.db.connection() as conn:
            row = conn.execute(
                "SELECT password FROM users WHERE login='reception2'"
            ).fetchone()
        self.assertNotIn("secret123", row["password"])
        self.assertIn("$", row["password"])

    def test_duplicate_account_rejected(self):
        self.app.register_user("recep", "secret123", "MANAGER", "", actor=self.admin)
        with self.assertRaises(ConflictError):
            self.app.register_user("recep", "other123", "CLEANER", "", actor=self.admin)

    def test_weak_credentials_rejected(self):
        with self.assertRaises(ValidationError):
            self.app.register_user("ab", "secret123", "MANAGER", "", actor=self.admin)
        with self.assertRaises(ValidationError):
            self.app.register_user("recep3", "123", "MANAGER", "", actor=self.admin)
        with self.assertRaises(ValidationError):
            self.app.register_user("recep4", "secret123", "BOSS", "", actor=self.admin)
        with self.assertRaises(ValidationError):
            self.app.register_user("recep 5", "secret123", "MANAGER", "", actor=self.admin)

    def test_sign_up_always_creates_manager(self):
        account = self.app.sign_up("newbie", "secret123", "Новый Сотрудник")
        self.assertEqual(account["role"], "MANAGER")
        self.assertEqual(self.app.login("newbie", "secret123"), Role.MANAGER)

    def test_admin_appoints_administrator_and_head(self):
        boss = self.app.register_user(
            "boss2", "secret123", "ADMIN", "Второй Администратор", actor=self.admin)
        self.assertEqual(boss["role"], "ADMIN")
        chief = self.app.register_user(
            "chief2", "secret123", "HEAD", "Новый Руководитель", actor=self.admin)
        self.assertEqual(chief["role"], "HEAD")
        self.assertEqual(self.app.login("boss2", "secret123"), Role.ADMIN)
        self.assertEqual(self.app.login("chief2", "secret123"), Role.HEAD)
        self.assertEqual(len(self.app.list_users(actor=Role.ADMIN)), 6)

    def test_only_admin_manages_accounts(self):
        for actor in (self.manager, self.cleaner, self.head):
            with self.assertRaises(ForbiddenError):
                self.app.register_user("someone", "secret123", "MANAGER", "", actor=actor)
            with self.assertRaises(ForbiddenError):
                self.app.list_users(actor=actor)

    def test_new_cleaner_can_work_with_tasks_only(self):
        self.app.register_user("clean2", "secret123", "CLEANER", "", actor=self.admin)
        role = self.app.login("clean2", "secret123")
        task = self.app.create_cleaning_task("101", self.d1.isoformat(), actor=role)
        self.app.complete_cleaning(task["id"], actor=role)
        with self.assertRaises(ForbiddenError):
            self.app.create_booking("101", self.d1.isoformat(), self.d2.isoformat(),
                                    1, actor=role)

    def test_admin_can_change_role(self):
        self.app.register_user("staff1", "secret123", "MANAGER", "", actor=self.admin)
        self.app.set_user_role("staff1", "HEAD", actor=self.admin)
        self.assertEqual(self.app.login("staff1", "secret123"), Role.HEAD)


class AccountWebTests(HotelTestCase):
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

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    def client(self):
        jar = http.cookiejar.CookieJar()
        return urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(jar), self._NoRedirect()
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

    def test_admin_creates_account_in_browser_and_new_user_logs_in(self):
        opener = self.client()
        self.login(opener, "admin", "admin123")
        code, page, _ = self.call(opener, "/users")
        self.assertEqual(code, 200)
        csrf = CSRF_RE.search(page).group(1)
        code, _, headers = self.call(opener, "/users/add", {
            "_csrf": csrf, "login": "frontdesk", "full_name": "Орлова Мария",
            "password": "front123", "role": "MANAGER",
        })
        self.assertEqual(code, 303)
        self.assertEqual(headers["Location"].split("?")[0], "/users")

        fresh = self.client()
        self.assertEqual(self.login(fresh, "frontdesk", "front123")[0], 303)
        code, dashboard, _ = self.call(fresh, "/")
        self.assertEqual(code, 200)
        self.assertIn("Орлова Мария", dashboard)
        self.assertIn("Менеджер", dashboard)
        # A role change by an administrator takes effect in an open session.
        self.app.set_user_role("frontdesk", "CLEANER", actor=self.admin)
        self.assertEqual(self.call(fresh, "/users")[0], 403)

    def test_non_admin_cannot_open_accounts_page(self):
        opener = self.client()
        self.login(opener, "manager", "man123")
        code, _, _ = self.call(opener, "/users")
        self.assertEqual(code, 403)

    def test_login_and_registration_are_separate_pages(self):
        opener = self.client()
        code, landing, _ = self.call(opener, "/")
        self.assertEqual(code, 200)
        self.assertIn("href='/login'", landing)
        self.assertIn("href='/register'", landing)
        code, login, _ = self.call(opener, "/login")
        self.assertEqual(code, 200)
        self.assertIn('action="/login"', login)
        self.assertNotIn('action="/register"', login)
        code, register, _ = self.call(opener, "/register")
        self.assertEqual(code, 200)
        self.assertIn('action="/register"', register)
        self.assertNotIn('action="/login"', register)

    def test_public_signup_creates_manager_account_and_logs_in(self):
        opener = self.client()
        code, _, headers = self.call(opener, "/register", {
            "login": "newstaff", "full_name": "Новый Сотрудник",
            "password": "secret123",
        })
        self.assertEqual(code, 303)
        self.assertEqual(headers["Location"], "/")
        code, dashboard, _ = self.call(opener, "/")
        self.assertEqual(code, 200)
        self.assertIn("Новый Сотрудник", dashboard)
        self.assertIn("Менеджер", dashboard)
        self.assertNotIn("Учётные записи", dashboard)
        self.assertEqual(self.app.login("newstaff", "secret123"), Role.MANAGER)

    def test_signup_role_field_is_ignored(self):
        for index, role in enumerate(("ADMIN", "HEAD", "CLEANER", "admin")):
            opener = self.client()
            login = f"wannabe_{index}"
            code, _, _ = self.call(opener, "/register", {
                "login": login, "full_name": "Без Прав",
                "password": "secret123", "role": role,
            })
            self.assertEqual(code, 303, role)
            self.assertEqual(self.app.login(login, "secret123"), Role.MANAGER, role)
            self.assertEqual(self.call(opener, "/users")[0], 403, role)

    def test_register_form_has_no_role_choice(self):
        code, page, _ = self.call(self.client(), "/register")
        self.assertEqual(code, 200)
        self.assertNotIn("<select", page)
        self.assertNotIn("value='ADMIN'", page)
        self.assertNotIn("value='CLEANER'", page)
        self.assertIn("роль менеджера", page)

    def test_public_signup_rejects_duplicates_and_weak_passwords(self):
        opener = self.client()
        self.assertEqual(self.call(opener, "/register", {
            "login": "repeatuser", "password": "secret123",
        })[0], 303)
        other = self.client()
        code, page, _ = self.call(other, "/register", {
            "login": "repeatuser", "password": "other123",
        })
        self.assertEqual(code, 400)
        self.assertIn("уже существует", page)
        code, page, _ = self.call(other, "/register", {
            "login": "weakuser2", "password": "123",
        })
        self.assertEqual(code, 400)
        self.assertIn("не короче", page)

    def test_public_signup_gets_manager_rights_only(self):
        opener = self.client()
        self.assertEqual(self.call(opener, "/register", {
            "login": "clean3", "full_name": "Общая Учётная Запись",
            "password": "secret123",
        })[0], 303)
        role = self.app.login("clean3", "secret123")
        booking = self.app.create_booking(
            "101", self.d1.isoformat(), self.d2.isoformat(), 1, actor=role)
        with self.assertRaises(ForbiddenError):
            self.app.pay_invoice(booking.id, actor=role)
        self.assertEqual(self.call(opener, "/users")[0], 403)

    def test_broken_encoding_gets_400_not_a_crash(self):
        request = urllib.request.Request(
            self.base + "/register",
            data=b"login=badenc&full_name=\xcf\xf0&password=secret123",
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                code = response.status
        except urllib.error.HTTPError as exc:
            code = exc.code
        self.assertEqual(code, 400)

    def test_weak_password_reported_in_browser(self):
        opener = self.client()
        self.login(opener, "admin", "admin123")
        page = self.call(opener, "/users")[1]
        csrf = CSRF_RE.search(page).group(1)
        code, body, _ = self.call(opener, "/users/add", {
            "_csrf": csrf, "login": "weakuser", "password": "123",
            "role": "CLEANER", "full_name": "",
        })
        self.assertEqual(code, 400)
        self.assertIn("не короче", body)
