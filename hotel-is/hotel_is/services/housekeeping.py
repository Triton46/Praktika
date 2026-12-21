"""Housekeeping module: cleaning tasks, delays and room status synchronization."""

from __future__ import annotations

from datetime import date

from ..errors import ConflictError, ValidationError
from ..models import RoomStatus, parse_date
from ..storage import Database
from .rooms import RoomFund


class Housekeeping:
    def __init__(self, db: Database, rooms: RoomFund):
        self.db = db
        self.rooms = rooms

    def create_task(self, room_number: str, scheduled_for: str | date) -> dict:
        self.rooms.get(room_number)
        when = parse_date(scheduled_for, "дата уборки")
        with self.db.connection() as conn:
            cur = conn.execute(
                "INSERT INTO housekeeping_tasks(room_number,created_at,scheduled_for,status) "
                "VALUES (?,datetime('now'),?,'PENDING')",
                (room_number, when.isoformat()),
            )
            tid = cur.lastrowid
        self.rooms.sync_status(room_number)
        return self.get(tid)

    def get(self, task_id: int) -> dict:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM housekeeping_tasks WHERE id=?", (task_id,)
            ).fetchone()
        if row is None:
            raise ValidationError(f"Задание на уборку id={task_id} не найдено")
        return dict(row)

    def list(self, only_pending: bool = False) -> list[dict]:
        sql = "SELECT * FROM housekeeping_tasks"
        if only_pending:
            sql += " WHERE status='PENDING'"
        sql += " ORDER BY id"
        with self.db.connection() as conn:
            rows = conn.execute(sql).fetchall()
        return [dict(r) for r in rows]

    def delay(self, task_id: int, minutes: int) -> dict:
        if minutes < 0:
            raise ValidationError("Задержка не может быть отрицательной")
        task = self.get(task_id)
        if task["status"] != "PENDING":
            raise ConflictError("Нельзя задерживать уже выполненное задание")
        with self.db.write_transaction() as conn:
            updated = conn.execute(
                "UPDATE housekeeping_tasks SET delay_minutes=? "
                "WHERE id=? AND status='PENDING'",
                (minutes, task_id),
            )
            if updated.rowcount == 0:
                raise ConflictError("Нельзя задерживать уже выполненное задание")
        if minutes > 0:
            self.rooms.set_status(task["room_number"], RoomStatus.UNAVAILABLE)
        return self.get(task_id)

    def complete(self, task_id: int) -> dict:
        task = self.get(task_id)
        if task["status"] != "PENDING":
            raise ConflictError("Задание уже выполнено")
        with self.db.write_transaction() as conn:
            updated = conn.execute(
                "UPDATE housekeeping_tasks SET status='DONE', delay_minutes=0 "
                "WHERE id=? AND status='PENDING'",
                (task_id,),
            )
            if updated.rowcount == 0:
                raise ConflictError("Задание уже выполнено")
        # A delay-driven out-of-order flag is cleared after cleaning, but an
        # administrator's explicit "недоступен" flag must survive completion of
        # an unrelated (non-delayed) task. sync_status() leaves UNAVAILABLE alone.
        delayed = task["delay_minutes"] > 0
        if delayed or self.rooms.get(task["room_number"]).status != RoomStatus.UNAVAILABLE:
            self.rooms.set_status(task["room_number"], RoomStatus.FREE)
        self.rooms.sync_status(task["room_number"])
        return self.get(task_id)
