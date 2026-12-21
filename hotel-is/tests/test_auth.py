from hotel_is.errors import ForbiddenError, ValidationError
from hotel_is.models import Role

from .base import HotelTestCase


class AuthTests(HotelTestCase):
    def test_login_for_all_demo_users(self):
        for login, password, expected in (
            ("admin", "admin123", Role.ADMIN),
            ("manager", "man123", Role.MANAGER),
            ("cleaner", "clean123", Role.CLEANER),
            ("head", "head123", Role.HEAD),
        ):
            self.assertEqual(self.app.login(login, password), expected)

    def test_bad_login(self):
        with self.assertRaises(ValidationError):
            self.app.login("admin", "wrong")

    def test_cleaner_cannot_create_booking(self):
        with self.assertRaises(ForbiddenError):
            self.app.create_booking(
                "101", self.d1.isoformat(), self.d2.isoformat(), 1, actor=self.cleaner)

    def test_cleaner_cannot_view_revenue(self):
        with self.assertRaises(ForbiddenError):
            self.app.report_revenue(self.d1.isoformat(), self.d2.isoformat(),
                                    actor=self.cleaner)

    def test_manager_cannot_create_room(self):
        with self.assertRaises(ForbiddenError):
            self.app.add_room("999", "Standard", 2, 10000, actor=self.manager)

    def test_head_can_view_reports_only(self):
        report = self.app.report_bookings(actor=self.head)
        self.assertIsInstance(report, dict)
        with self.assertRaises(ForbiddenError):
            self.app.cancel_booking("any", actor=self.head)
