from datetime import timedelta

from hotel_is.errors import ConflictError
from hotel_is.models import RoomStatus

from .base import HotelTestCase


class HousekeepingTests(HotelTestCase):
    def test_delay_and_complete(self):
        task = self.app.create_cleaning_task("101", self.d1.isoformat(), actor=self.cleaner)
        self.app.delay_cleaning(task["id"], 45, actor=self.cleaner)
        self.assertEqual(self.app.rooms.get("101").status, RoomStatus.UNAVAILABLE)
        board = self.app.room_board(
            (self.d1 - timedelta(days=1)).isoformat(),
            (self.d2 + timedelta(days=1)).isoformat(),
            actor=self.cleaner,
        )
        room = [r for r in board if r["number"] == "101"][0]
        self.assertTrue(room["needs_cleaning"])
        self.assertTrue(room["cleaning_delayed"])
        self.app.complete_cleaning(task["id"], actor=self.cleaner)
        self.assertEqual(self.app.rooms.get("101").status, RoomStatus.FREE)
        # An administrator's out-of-order flag must survive completion of an
        # unrelated cleaning task (the old code silently reset it to FREE).
        other = self.app.create_cleaning_task(
            "101", self.d1.isoformat(), actor=self.cleaner
        )
        self.app.set_room_unavailable("101", "ремонт", actor=self.admin)
        self.app.complete_cleaning(other["id"], actor=self.cleaner)
        self.assertEqual(self.app.rooms.get("101").status, RoomStatus.UNAVAILABLE)

    def test_double_complete_rejected(self):
        task = self.app.create_cleaning_task("101", self.d1.isoformat(), actor=self.cleaner)
        self.app.complete_cleaning(task["id"], actor=self.cleaner)
        with self.assertRaises(ConflictError):
            self.app.complete_cleaning(task["id"], actor=self.cleaner)

    def test_checkout_creates_cleaning_task(self):
        b = self.booking()
        self.app.check_in(b.id, self.d1.isoformat(), actor=self.manager)
        self.app.check_out(b.id, self.d2.isoformat(), actor=self.manager)
        tasks = self.app.list_cleaning_tasks(only_pending=True, actor=self.cleaner)
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["room_number"], "101")
