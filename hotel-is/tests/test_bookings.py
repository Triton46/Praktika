from datetime import timedelta

from hotel_is.errors import ConflictError, NotFoundError, ValidationError
from hotel_is.models import BookingStatus, RoomStatus

from .base import HotelTestCase


class BookingTests(HotelTestCase):
    def test_create_and_status_sync(self):
        b = self.booking()
        self.assertEqual(b.status, BookingStatus.CONFIRMED)
        self.assertEqual(self.app.rooms.get("101").status, RoomStatus.BOOKED)
        self.assertEqual(len(self.app.booking_events(b.id, actor=self.manager)), 1)

    def test_overlap_rejected(self):
        self.booking()
        with self.assertRaises(ConflictError):
            self.app.create_booking(
                "101", (self.d1 + timedelta(days=1)).isoformat(),
                (self.d2 + timedelta(days=1)).isoformat(), 1, actor=self.manager,
            )

    def test_adjacent_interval_allowed(self):
        self.booking()
        b2 = self.app.create_booking(
            "101", self.d2.isoformat(),
            (self.d2 + timedelta(days=2)).isoformat(), 1, actor=self.manager,
        )
        self.assertNotEqual(b2.id, "")

    def test_invalid_dates_and_guests(self):
        with self.assertRaises(ValidationError):
            self.app.create_booking(
                "101", self.d2.isoformat(), self.d1.isoformat(), 1, actor=self.manager)
        with self.assertRaises(ValidationError):
            self.app.create_booking(
                "101", self.d1.isoformat(), self.d2.isoformat(), 0, actor=self.manager)

    def test_capacity_of_room(self):
        with self.assertRaises(ConflictError):
            self.booking(room="101", guests=3)  # Standard capacity = 2

    def test_unknown_guest_rejected(self):
        with self.assertRaises(NotFoundError):
            self.app.create_booking(
                "101", self.d1.isoformat(), self.d2.isoformat(), 1,
                guest_passports=["NO-SUCH-PASSPORT"], actor=self.manager,
            )

    def test_cancel_frees_room(self):
        b = self.booking()
        self.app.cancel_booking(b.id, actor=self.manager)
        self.assertEqual(self.app.get_booking(b.id, actor=self.manager).status,
                         BookingStatus.CANCELLED)
        self.assertEqual(self.app.rooms.get("101").status, RoomStatus.FREE)
        self.assertEqual(self.app.invoice(b.id, actor=self.manager)["total_cents"], 0)

    def test_cannot_cancel_checked_in(self):
        b = self.booking()
        self.app.check_in(b.id, self.d1.isoformat(), actor=self.manager)
        with self.assertRaises(ConflictError):
            self.app.cancel_booking(b.id, actor=self.manager)

    def test_extend_conflict_and_success(self):
        self.booking()
        self.app.create_booking(
            "101", self.d2.isoformat(), (self.d2 + timedelta(days=3)).isoformat(),
            1, actor=self.manager,
        )
        first = self.app.list_bookings(actor=self.manager)[0]
        with self.assertRaises(ConflictError):
            self.app.extend_booking(first.id, (self.d2 + timedelta(days=1)).isoformat(),
                                    actor=self.manager)
        second = [x for x in self.app.list_bookings(actor=self.manager) if x.id != first.id][0]
        extended = self.app.extend_booking(
            second.id, (self.d2 + timedelta(days=5)).isoformat(), actor=self.manager)
        self.assertEqual(extended.check_out, self.d2 + timedelta(days=5))

    def test_check_in_check_out_relocate(self):
        self.guest()
        b = self.app.create_booking(
            "201", self.d1.isoformat(), self.d2.isoformat(), 2,
            guest_passports=["1000000001"], actor=self.manager,
        )
        self.app.check_in(b.id, self.d1.isoformat(), actor=self.manager)
        self.assertEqual(self.app.rooms.get("201").status, RoomStatus.OCCUPIED)
        moved = self.app.relocate_guest(b.id, "202", actor=self.manager)
        self.assertEqual(moved.room_number, "202")
        self.assertEqual(self.app.rooms.get("201").status, RoomStatus.CLEANING)
        out = self.app.check_out(b.id, self.d2.isoformat(), actor=self.manager)
        self.assertEqual(out.status, BookingStatus.CHECKED_OUT)
        self.assertEqual(self.app.rooms.get("202").status, RoomStatus.CLEANING)
        self.assertEqual(
            len(self.app.guest_history("1000000001", actor=self.manager)), 1
        )

    def test_unavailable_booked_room_resolution(self):
        b = self.booking(room="101")
        self.app.add_room("103", "Standard", 2, 450000, actor=self.admin)
        self.app.set_room_unavailable("101", "поломка", actor=self.admin)
        with self.assertRaises(ConflictError):
            self.app.check_in(b.id, self.d1.isoformat(), actor=self.manager)
        self.app.resolve_unavailable("101", "relocate", "103", actor=self.admin)
        self.assertEqual(self.app.get_booking(b.id, actor=self.manager).room_number, "103")
        self.assertEqual(self.app.rooms.get("101").status, RoomStatus.FREE)
