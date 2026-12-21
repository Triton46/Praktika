"""Common test fixture.

One on-disk database is created once for the whole suite (avoiding slow file
creation on Windows) and all its tables are cleared and re-seeded per test,
so every test still starts from an identical state.
"""

from __future__ import annotations

import unittest
from datetime import date, timedelta

from hotel_is.app import HotelIS
from hotel_is.models import Role

# Shared in-memory SQLite: no disk writes, so the whole suite runs in seconds.
_DB_URI = "file:hotelis_tests?mode=memory&cache=shared"
_GLOBAL_APP = HotelIS(_DB_URI)

_CLEAR_ORDER = (
    "booking_guests", "booking_services", "stay_events", "invoices",
    "housekeeping_tasks", "bookings", "guests", "rooms", "tariffs",
    "extra_services", "users", "audit_log",
)


class HotelTestCase(unittest.TestCase):
    def setUp(self) -> None:
        with _GLOBAL_APP.db.connection() as conn:
            for table in _CLEAR_ORDER:
                conn.execute(f"DELETE FROM {table}")
            conn.execute(
                "DELETE FROM sqlite_sequence WHERE name IN "
                "('guests','bookings','housekeeping_tasks','invoices','tariffs',"
                "'extra_services','audit_log')"
            )
        _GLOBAL_APP.db.seed()
        self.app = _GLOBAL_APP
        self.admin = Role.ADMIN
        self.manager = Role.MANAGER
        self.cleaner = Role.CLEANER
        self.head = Role.HEAD
        self.d1 = date.today() + timedelta(days=10)
        self.d2 = self.d1 + timedelta(days=3)

    def guest(self, passport="1000000001", name="Тестовый Гость"):
        return self.app.add_guest(passport, name, actor=self.manager)

    def booking(self, room="101", start=None, end=None, guests=1):
        return self.app.create_booking(
            room, (start or self.d1).isoformat(), (end or self.d2).isoformat(),
            guests, actor=self.manager,
        )
