"""Business rules that protect real hotel work: dates, cleaning, statuses."""

from datetime import date, timedelta

from hotel_is.errors import ConflictError, ValidationError
from hotel_is.models import BookingStatus, RoomStatus

from .base import HotelTestCase


class AvailabilityTests(HotelTestCase):
    def test_past_check_in_rejected(self):
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        with self.assertRaises(ValidationError):
            self.app.create_booking("101", yesterday, date.today().isoformat(), 1,
                                    actor=self.manager)

    def test_booking_for_today_prepares_the_room(self):
        b = self.app.create_booking("101", date.today().isoformat(),
                                    (date.today() + timedelta(days=2)).isoformat(),
                                    1, actor=self.manager)
        self.assertEqual(b.status, BookingStatus.CONFIRMED)
        self.assertEqual(self.app.rooms.get("101").status, RoomStatus.PREPARING)

    def test_future_booking_is_allowed_while_room_is_occupied(self):
        today = date.today()
        stay = self.app.create_booking(
            "102", today.isoformat(), (today + timedelta(days=2)).isoformat(), 1,
            actor=self.manager,
        )
        self.app.check_in(stay.id, today.isoformat(), actor=self.manager)
        self.assertEqual(self.app.rooms.get("102").status, RoomStatus.OCCUPIED)
        later = self.app.create_booking(
            "102", self.d1.isoformat(), self.d2.isoformat(), 1, actor=self.manager)
        self.assertEqual(later.status, BookingStatus.CONFIRMED)
        self.assertEqual(self.app.rooms.get("102").status, RoomStatus.OCCUPIED)

    def test_check_in_waits_for_cleaning(self):
        b = self.booking()
        task = self.app.create_cleaning_task(
            "101", self.d1.isoformat(), actor=self.cleaner)
        self.assertEqual(self.app.rooms.get("101").status, RoomStatus.CLEANING)
        with self.assertRaises(ConflictError):
            self.app.check_in(b.id, self.d1.isoformat(), actor=self.manager)
        self.app.complete_cleaning(task["id"], actor=self.cleaner)
        # The room is cleaned, but it is still reserved for the guest.
        self.assertEqual(self.app.rooms.get("101").status, RoomStatus.BOOKED)
        checked = self.app.check_in(b.id, self.d1.isoformat(), actor=self.manager)
        self.assertEqual(checked.status, BookingStatus.CHECKED_IN)
        self.assertEqual(self.app.rooms.get("101").status, RoomStatus.OCCUPIED)

    def test_check_in_after_planned_checkout_rejected(self):
        b = self.booking()
        with self.assertRaises(ValidationError):
            self.app.check_in(b.id, self.d2.isoformat(), actor=self.manager)

    def test_late_checkout_is_charged_for_actual_nights(self):
        b = self.booking()
        self.app.check_in(b.id, self.d1.isoformat(), actor=self.manager)
        late = (self.d2 + timedelta(days=2)).isoformat()
        self.app.check_out(b.id, late, actor=self.manager)
        invoice = self.app.invoice(b.id, actor=self.manager)
        self.assertEqual(invoice["nights"], 5)
        events = [e["event"] for e in self.app.booking_events(b.id, actor=self.manager)]
        self.assertIn("LATE_CHECKOUT", events)

    def test_breakdown_explains_the_invoice(self):
        b = self.booking()
        breakdown = self.app.billing.breakdown(b.id)
        invoice = self.app.invoice(b.id, actor=self.manager)
        self.assertEqual(breakdown["total_cents"], invoice["total_cents"])
        self.assertEqual(breakdown["nights"], 3)
        self.assertEqual(breakdown["base_cents"], 450000 * 3)

    def test_relocation_keeps_the_room_calendar_consistent(self):
        today = date.today()
        self.app.add_room("104", "Standard", 2, 450000, actor=self.admin)
        first = self.app.create_booking(
            "104", today.isoformat(), (today + timedelta(days=3)).isoformat(), 1,
            actor=self.manager,
        )
        self.app.check_in(first.id, today.isoformat(), actor=self.manager)
        moved = self.app.relocate_guest(first.id, "101", actor=self.manager)
        self.assertEqual(moved.room_number, "101")
        self.assertEqual(self.app.rooms.get("104").status, RoomStatus.CLEANING)
        self.assertEqual(self.app.rooms.get("101").status, RoomStatus.OCCUPIED)
        # The old room is clean again and can be sold for new dates.
        tasks = [t for t in self.app.list_cleaning_tasks(only_pending=True,
                                                         actor=self.cleaner)
                 if t["room_number"] == "104"]
        self.app.complete_cleaning(tasks[0]["id"], actor=self.cleaner)
        self.assertEqual(self.app.rooms.get("104").status, RoomStatus.FREE)
