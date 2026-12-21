"""End-to-end tests: module interaction and data flow."""

from datetime import timedelta

from hotel_is.errors import ConflictError
from hotel_is.models import RoomStatus

from .base import HotelTestCase


class IntegrationTests(HotelTestCase):
    def test_full_stay_cycle(self):
        self.guest("2000000001", "Интеграционный Гость")
        b = self.app.create_booking(
            "301", self.d1.isoformat(), self.d2.isoformat(), 3,
            special_requests="парковка", guest_passports=["2000000001"],
            actor=self.manager,
        )
        self.app.add_service_to_booking(b.id, 2, 1, actor=self.manager)  # парковка
        invoice_before = self.app.invoice(b.id, actor=self.manager)["total_cents"]
        self.app.check_in(b.id, self.d1.isoformat(), actor=self.manager)
        self.app.extend_booking(b.id, (self.d2 + timedelta(days=2)).isoformat(),
                                actor=self.manager)
        self.app.check_out(b.id, (self.d2 + timedelta(days=2)).isoformat(),
                           actor=self.manager)
        invoice_after = self.app.invoice(b.id, actor=self.manager)["total_cents"]
        self.assertGreater(invoice_after, invoice_before)

        task = self.app.list_cleaning_tasks(only_pending=True, actor=self.cleaner)[0]
        self.app.delay_cleaning(task["id"], 15, actor=self.cleaner)
        self.app.complete_cleaning(task["id"], actor=self.cleaner)

        events = [e["event"] for e in self.app.booking_events(b.id, actor=self.manager)]
        for expected in ("CREATED", "CHECKED_IN", "EXTENDED", "CHECKED_OUT"):
            self.assertIn(expected, events)
        self.assertEqual(
            len(self.app.guest_history("2000000001", actor=self.manager)), 1
        )
        self.assertEqual(
            self.app.report_bookings(actor=self.head).get("CHECKED_OUT"), 1
        )

    def test_cancel_then_rebook_same_dates(self):
        b = self.booking(room="102")
        self.app.cancel_booking(b.id, actor=self.manager)
        again = self.app.create_booking(
            "102", self.d1.isoformat(), self.d2.isoformat(), 1, actor=self.manager
        )
        self.assertNotEqual(again.id, b.id)

    def test_audit_log_records_actions(self):
        self.booking()
        with self.app.db.connection() as conn:
            rows = conn.execute("SELECT action FROM audit_log").fetchall()
        actions = [r["action"] for r in rows]
        self.assertIn("booking.create", actions)

    def test_relocation_to_free_room_and_overlap_protection(self):
        self.guest("2000000002", "Гость Переселения")
        b1 = self.app.create_booking(
            "201", self.d1.isoformat(), self.d2.isoformat(), 2,
            guest_passports=["2000000002"], actor=self.manager,
        )
        self.app.check_in(b1.id, self.d1.isoformat(), actor=self.manager)
        # A free room can be used for relocation.
        moved = self.app.relocate_guest(b1.id, "202", actor=self.manager)
        self.assertEqual(moved.room_number, "202")
        self.assertEqual(self.app.rooms.get("201").status, RoomStatus.CLEANING)
        # A room busy with another booking cannot be used.
        self.app.create_booking(
            "101", self.d1.isoformat(), self.d2.isoformat(), 1, actor=self.manager
        )
        with self.assertRaises(ConflictError):
            self.app.relocate_guest(b1.id, "101", actor=self.manager)
