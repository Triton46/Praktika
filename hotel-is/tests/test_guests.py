from hotel_is.errors import ConflictError, ValidationError

from .base import HotelTestCase


class GuestTests(HotelTestCase):
    def test_registration_and_duplicate(self):
        self.guest("111", "Гость Один")
        with self.assertRaises(ConflictError):
            self.app.add_guest("111", "Дубликат", actor=self.manager)

    def test_empty_fields_rejected(self):
        with self.assertRaises(ValidationError):
            self.app.add_guest("", "ФИО", actor=self.manager)

    def test_history_includes_booking_and_events(self):
        self.guest("111", "Гость Один")
        b = self.app.create_booking(
            "101", self.d1.isoformat(), self.d2.isoformat(), 1,
            special_requests="без шума", guest_passports=["111"], actor=self.manager,
        )
        history = self.app.guest_history("111", actor=self.manager)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["id"], b.id)
        self.assertEqual(history[0]["special_requests"], "без шума")
        events = [e["event"] for e in self.app.booking_events(b.id, actor=self.manager)]
        self.assertIn("CREATED", events)
