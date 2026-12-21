"""Facade: role checks, module wiring and transaction-level operations."""

from __future__ import annotations

from pathlib import Path

from .auth import Auth
from .errors import ConflictError
from .models import Role, RoomStatus
from .services.billing import Billing
from .services.bookings import Bookings
from .services.extras import Extras
from .services.guests import Guests
from .services.housekeeping import Housekeeping
from .services.reports import Reports
from .services.rooms import RoomFund
from .storage import Database

class HotelIS:
    def __init__(self, db_path: str | Path = "data/hotel.db", seeded: bool = True):
        self.db = Database(db_path)
        self.auth = Auth(self.db)
        self.rooms = RoomFund(self.db)
        self.billing = Billing(self.db)
        self.bookings = Bookings(self.db, self.billing, self.rooms)
        self.guests = Guests(self.db)
        self.extras = Extras(self.db)
        self.housekeeping = Housekeeping(self.db, self.rooms)
        self.reports = Reports(self.db)
        if seeded and self.db.is_empty():
            self.db.seed()

    # -- infrastructure ------------------------------------------------------
    def login(self, login: str, password: str) -> Role:
        return self.auth.login(login, password)

    def _log(self, actor, action: str, details: str = "") -> None:
        with self.db.connection() as conn:
            conn.execute(
                "INSERT INTO audit_log(at,actor,action,details) VALUES (datetime('now'),?,?,?)",
                (getattr(actor, "value", str(actor)), action, details),
            )

    def _audit(self, actor, action: str, details: str = "") -> None:
        self.auth.require(actor, action)
        self._log(actor, action, details)

    # -- room fund -----------------------------------------------------------
    def add_room(self, number, category, capacity, rate_cents, actor=Role.ADMIN):
        self._audit(actor, "room.create", number)
        return self.rooms.add(number, category, capacity, rate_cents)

    def list_rooms(self, category=None, actor=Role.MANAGER):
        self.auth.require(actor, "room.view")
        return self.rooms.list(category)

    def room_board(self, from_date, to_date, actor=Role.MANAGER):
        self.auth.require(actor, "room.view")
        return self.rooms.board(from_date, to_date)

    def available_rooms(self, check_in, check_out, guests_count=1, actor=Role.MANAGER):
        self.auth.require(actor, "room.view")
        return self.rooms.available(check_in, check_out, int(guests_count))

    def list_tariffs(self, actor=Role.MANAGER):
        self.auth.require(actor, "billing.view")
        return self.billing.list_tariffs()

    def set_room_unavailable(self, room_number, reason="", actor=Role.ADMIN):
        self._audit(actor, "room.status", room_number)
        room = self.rooms.get(room_number)
        if room.status in (RoomStatus.OCCUPIED,):
            raise ConflictError("Заселённый номер нельзя просто пометить недоступным — переселите гостя")
        self.rooms.set_status(room_number, RoomStatus.UNAVAILABLE)
        affected = [
            b for b in self.bookings.list()
            if b.room_number == room_number and b.status.value in ("NEW", "CONFIRMED")
        ]
        for b in affected:
            self.bookings._event(b.id, "ROOM_UNAVAILABLE", reason)
        return {"room": room_number, "affected_bookings": [b.id for b in affected]}

    def resolve_unavailable(self, room_number, action="relocate", new_room=None,
                            actor=Role.ADMIN):
        self._audit(actor, "room.status", room_number)
        if action not in ("relocate", "cancel"):
            raise ConflictError("action должен быть 'relocate' или 'cancel'")
        affected = [b for b in self.bookings.list(status="CONFIRMED")
                    if b.room_number == room_number]
        if not affected:
            self.rooms.set_status(room_number, RoomStatus.FREE)
            self.rooms.sync_status(room_number)
            return {"resolved": [], "room_status": self.rooms.get(room_number).status.value}
        for b in affected:
            if action == "relocate":
                if not new_room:
                    raise ConflictError("Для переселения нужен new_room")
                self.bookings.change_room(b.id, new_room)
            else:
                self.bookings.cancel(b.id)
        self.rooms.set_status(room_number, RoomStatus.FREE)
        self.rooms.sync_status(room_number)
        return {
            "resolved": [b.id for b in affected],
            "room_status": self.rooms.get(room_number).status.value,
        }

    # -- guests --------------------------------------------------------------
    def add_guest(self, passport, full_name, phone="", actor=Role.MANAGER):
        self._audit(actor, "guest.create", passport)
        return self.guests.add(passport, full_name, phone)

    def list_guests(self, actor=Role.MANAGER):
        self.auth.require(actor, "guest.view")
        return self.guests.list()

    def guest_history(self, passport, actor=Role.MANAGER):
        self.auth.require(actor, "guest.view")
        self.guests.get(passport)
        return self.bookings.history(passport)

    # -- bookings ------------------------------------------------------------
    def create_booking(self, room_number, check_in, check_out, guests_count,
                       special_requests="", tariff_id=None, guest_passports=None,
                       actor=Role.MANAGER):
        self._audit(actor, "booking.create", room_number)
        return self.bookings.create(room_number, check_in, check_out, guests_count,
                                    special_requests, tariff_id, guest_passports)

    def get_booking(self, booking_id, actor=Role.MANAGER):
        self.auth.require(actor, "booking.view")
        return self.bookings.get(booking_id)

    def list_bookings(self, status=None, from_date=None, to_date=None, actor=Role.MANAGER):
        self.auth.require(actor, "booking.view")
        return self.bookings.list(status, from_date, to_date)

    def cancel_booking(self, booking_id, actor=Role.MANAGER):
        self._audit(actor, "booking.cancel", booking_id)
        return self.bookings.cancel(booking_id)

    def extend_booking(self, booking_id, new_check_out, actor=Role.MANAGER):
        self._audit(actor, "booking.extend", booking_id)
        return self.bookings.extend(booking_id, new_check_out)

    def check_in(self, booking_id, actual_date=None, actor=Role.MANAGER):
        self._audit(actor, "booking.checkin", booking_id)
        return self.bookings.check_in(booking_id, actual_date)

    def check_out(self, booking_id, actual_date=None, actor=Role.MANAGER):
        self._audit(actor, "booking.checkout", booking_id)
        return self.bookings.check_out(booking_id, actual_date)

    def relocate_guest(self, booking_id, new_room, actor=Role.MANAGER):
        self._audit(actor, "booking.relocate", booking_id)
        return self.bookings.relocate(booking_id, new_room)

    def change_booking_room(self, booking_id, new_room, actor=Role.MANAGER):
        """Move a booking that is not checked in yet to another room."""
        self._audit(actor, "booking.relocate", booking_id)
        return self.bookings.change_room(booking_id, new_room)

    def booking_events(self, booking_id, actor=Role.MANAGER):
        self.auth.require(actor, "booking.view")
        return self.bookings.events(booking_id)

    # -- services and billing ------------------------------------------------
    def add_tariff(self, name, season_factor="1.00", discount_percent="0.00",
                   penalty_cents=0, actor=Role.ADMIN):
        self._audit(actor, "billing.configure", name)
        return self.billing.add_tariff(name, season_factor, discount_percent, penalty_cents)

    def add_service_catalog(self, name, kind, price_cents, actor=Role.MANAGER):
        self._audit(actor, "service.create", name)
        return self.extras.add_catalog_item(name, kind, price_cents)

    def list_services(self, actor=Role.MANAGER):
        self.auth.require(actor, "service.view")
        return self.extras.list()

    def add_service_to_booking(self, booking_id, service_id, quantity=1, actor=Role.MANAGER):
        self._audit(actor, "service.create", booking_id)
        result = self.extras.add_to_booking(booking_id, service_id, quantity)
        self.billing.recalculate(booking_id)
        return result

    def invoice(self, booking_id, actor=Role.MANAGER):
        self.auth.require(actor, "invoice.view")
        return self.billing.invoice(booking_id)

    def booking_details(self, booking_id, actor=Role.MANAGER):
        """Booking with invoice breakdown, guest card and event log."""
        self.auth.require(actor, "booking.view")
        booking = self.bookings.get(booking_id)
        data = {
            "booking": booking,
            "events": self.bookings.events(booking_id),
            "invoice": None,
            "breakdown": None,
            "guests": [],
        }
        if self.auth.can(actor, "guest.view"):
            data["guests"] = [
                self.guests.get(p) for p in booking.guest_passports
            ]
        if self.auth.can(actor, "invoice.view"):
            data["invoice"] = self.billing.invoice(booking_id)
            if booking.status.value != "CANCELLED":
                data["breakdown"] = self.billing.breakdown(booking_id)
        return data

    def pay_invoice(self, booking_id, actor=Role.ADMIN):
        self._audit(actor, "invoice.pay", booking_id)
        return self.billing.pay(booking_id)

    # -- staff accounts ------------------------------------------------------
    def list_users(self, actor=Role.ADMIN):
        self.auth.require(actor, "user.view")
        return self.auth.list_users()

    def register_user(self, login, password, role=Role.MANAGER.value, full_name="",
                      actor=Role.ADMIN):
        self._audit(actor, "user.create", login)
        return self.auth.register(login, password, role, full_name)

    def set_user_role(self, login, role, actor=Role.ADMIN):
        self._audit(actor, "user.update", login)
        return self.auth.set_role(login, role)

    def sign_up(self, login, password, full_name=""):
        """Public registration from the welcome screen: a general manager account.

        The role is fixed here, so no posted field can grant more rights. Cleaner,
        head and administrator accounts are appointed by an administrator in the
        "Учётные записи" section.
        """
        account = self.auth.register(
            login, password, Role.MANAGER.value, full_name)
        self._log(account["login"], "user.signup", account["login"])
        return account

    # -- housekeeping --------------------------------------------------------
    def create_cleaning_task(self, room_number, scheduled_for, actor=Role.CLEANER):
        self._audit(actor, "housekeeping.create", room_number)
        return self.housekeeping.create_task(room_number, scheduled_for)

    def list_cleaning_tasks(self, only_pending=False, actor=Role.CLEANER):
        self.auth.require(actor, "housekeeping.view")
        return self.housekeeping.list(only_pending)

    def delay_cleaning(self, task_id, minutes, actor=Role.CLEANER):
        self._audit(actor, "housekeeping.update", str(task_id))
        return self.housekeeping.delay(task_id, minutes)

    def complete_cleaning(self, task_id, actor=Role.CLEANER):
        self._audit(actor, "housekeeping.update", str(task_id))
        return self.housekeeping.complete(task_id)

    # -- reports -------------------------------------------------------------
    def report_occupancy(self, from_date, to_date, actor=Role.HEAD):
        self.auth.require(actor, "report.view")
        return self.reports.occupancy(from_date, to_date)

    def report_revenue(self, from_date, to_date, actor=Role.HEAD):
        self.auth.require(actor, "report.view")
        return self.reports.revenue(from_date, to_date)

    def report_bookings(self, actor=Role.HEAD):
        self.auth.require(actor, "report.view")
        return self.reports.bookings_by_status()

    def report_popularity(self, from_date, to_date, actor=Role.HEAD):
        self.auth.require(actor, "report.view")
        return self.reports.category_popularity(from_date, to_date)
