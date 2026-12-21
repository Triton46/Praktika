"""Race condition: many operators booking the same room at the same moment."""

from __future__ import annotations

import os
import tempfile
import threading
import unittest
from datetime import date, timedelta

from hotel_is.app import HotelIS
from hotel_is.errors import ConflictError, HotelError
from hotel_is.models import Role


class ConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = HotelIS(os.path.join(self.tmp.name, "hotel.db"))
        self.d1 = date.today() + timedelta(days=5)
        self.d2 = self.d1 + timedelta(days=3)

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_one_of_many_simultaneous_bookings_wins(self):
        workers = 8
        barrier = threading.Barrier(workers)
        results: list[str] = []
        lock = threading.Lock()

        def worker() -> None:
            barrier.wait()
            try:
                self.app.create_booking(
                    "101", self.d1.isoformat(), self.d2.isoformat(), 1,
                    actor=Role.MANAGER,
                )
                outcome = "ok"
            except ConflictError:
                outcome = "conflict"
            except HotelError as exc:  # pragma: no cover - unexpected domain error
                outcome = f"error: {exc}"
            except Exception as exc:  # pragma: no cover - locked database etc.
                outcome = f"crash: {exc}"
            with lock:
                results.append(outcome)

        threads = [threading.Thread(target=worker) for _ in range(workers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        self.assertEqual(results.count("ok"), 1, results)
        self.assertEqual(results.count("conflict"), workers - 1, results)
        with self.app.db.connection() as conn:
            rows = conn.execute(
                "SELECT COUNT(*) AS n FROM bookings WHERE room_number='101'"
            ).fetchone()
        self.assertEqual(rows["n"], 1)

    def test_parallel_bookings_of_different_rooms_all_succeed(self):
        rooms = ["101", "102", "201", "202"]
        barrier = threading.Barrier(len(rooms))
        results: list[str] = []
        lock = threading.Lock()

        def worker(room: str) -> None:
            barrier.wait()
            try:
                self.app.create_booking(
                    room, self.d1.isoformat(), self.d2.isoformat(), 1,
                    actor=Role.MANAGER,
                )
                outcome = "ok"
            except Exception as exc:  # pragma: no cover
                outcome = f"error: {exc}"
            with lock:
                results.append(outcome)

        threads = [threading.Thread(target=worker, args=(room,)) for room in rooms]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertEqual(results, ["ok"] * len(rooms))

    def test_simultaneous_check_out_creates_one_cleaning_task(self):
        booking = self.app.create_booking(
            "101", self.d1.isoformat(), self.d2.isoformat(), 1, actor=Role.MANAGER)
        self.app.check_in(booking.id, self.d1.isoformat(), actor=Role.MANAGER)
        workers = 6
        barrier = threading.Barrier(workers)
        results: list[str] = []
        lock = threading.Lock()

        def check_out() -> None:
            barrier.wait()
            try:
                self.app.check_out(booking.id, self.d2.isoformat(), actor=Role.MANAGER)
                outcome = "ok"
            except HotelError:
                outcome = "rejected"
            with lock:
                results.append(outcome)

        threads = [threading.Thread(target=check_out) for _ in range(workers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        self.assertEqual(results.count("ok"), 1, results)
        self.assertEqual(results.count("rejected"), workers - 1, results)
        with self.app.db.connection() as conn:
            tasks = conn.execute(
                "SELECT COUNT(*) AS n FROM housekeeping_tasks "
                "WHERE room_number='101' AND status='PENDING'"
            ).fetchone()["n"]
            status = conn.execute(
                "SELECT status FROM bookings WHERE id=?", (booking.id,)
            ).fetchone()["status"]
        self.assertEqual(tasks, 1)
        self.assertEqual(status, "CHECKED_OUT")

    def test_simultaneous_cancel_is_applied_once(self):
        booking = self.app.create_booking(
            "102", self.d1.isoformat(), self.d2.isoformat(), 1, actor=Role.MANAGER)
        workers = 5
        barrier = threading.Barrier(workers)
        results: list[str] = []
        lock = threading.Lock()

        def cancel() -> None:
            barrier.wait()
            try:
                self.app.cancel_booking(booking.id, actor=Role.MANAGER)
                outcome = "ok"
            except HotelError:
                outcome = "rejected"
            with lock:
                results.append(outcome)

        threads = [threading.Thread(target=cancel) for _ in range(workers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        self.assertEqual(results.count("ok"), 1, results)
        self.assertEqual(results.count("rejected"), workers - 1, results)
        invoice = self.app.invoice(booking.id, actor=Role.ADMIN)
        self.assertEqual(invoice["total_cents"], 0)
        events = [e["event"] for e in self.app.booking_events(booking.id, actor=Role.ADMIN)]
        self.assertEqual(events.count("CANCELLED"), 1)

    def test_simultaneous_check_in_of_one_booking(self):
        booking = self.app.create_booking(
            "201", self.d1.isoformat(), self.d2.isoformat(), 1, actor=Role.MANAGER)
        barrier = threading.Barrier(4)
        results: list[str] = []
        lock = threading.Lock()

        def check_in() -> None:
            barrier.wait()
            try:
                self.app.check_in(booking.id, self.d1.isoformat(), actor=Role.MANAGER)
                outcome = "ok"
            except HotelError:
                outcome = "rejected"
            with lock:
                results.append(outcome)

        threads = [threading.Thread(target=check_in) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertEqual(results.count("ok"), 1, results)
        self.assertEqual(results.count("rejected"), 3, results)
        with self.app.db.connection() as conn:
            row = conn.execute(
                "SELECT status FROM bookings WHERE id=?", (booking.id,)
            ).fetchone()
        self.assertEqual(row["status"], "CHECKED_IN")
