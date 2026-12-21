"""Room fund module: inventory, statuses and the daily board."""

from __future__ import annotations

from datetime import date

from ..errors import ConflictError, NotFoundError, ValidationError
from ..models import ROOM_STATUS_RU, Room, RoomStatus, parse_date
from ..storage import Database


class RoomFund:
    def __init__(self, db: Database):
        self.db = db

    # -- inventory -----------------------------------------------------------
    def add(self, number: str, category: str, capacity: int, rate_cents: int) -> Room:
        if not number.strip() or not category.strip():
            raise ValidationError("Номер и категория не могут быть пустыми")
        if capacity <= 0 or rate_cents < 0:
            raise ValidationError("Вместимость должна быть > 0, цена >= 0")
        with self.db.connection() as conn:
            try:
                conn.execute(
                    "INSERT INTO rooms(number,category,capacity,rate_cents,status) "
                    "VALUES (?,?,?,?,'FREE')",
                    (number.strip(), category.strip(), capacity, rate_cents),
                )
            except Exception as exc:
                raise ConflictError(f"Номер '{number}' уже существует") from exc
        return self.get(number)

    def get(self, number: str) -> Room:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM rooms WHERE number=?", (number,)).fetchone()
        if row is None:
            raise NotFoundError(f"Номер '{number}' не найден")
        return Room(
            number=row["number"], category=row["category"],
            capacity=row["capacity"], rate_cents=row["rate_cents"],
            status=RoomStatus(row["status"]),
        )

    def list(self, category: str | None = None) -> list[Room]:
        sql = "SELECT * FROM rooms"
        params: tuple = ()
        if category:
            sql += " WHERE category=?"
            params = (category,)
        sql += " ORDER BY number"
        with self.db.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            Room(r["number"], r["category"], r["capacity"], r["rate_cents"],
                 RoomStatus(r["status"]))
            for r in rows
        ]

    def set_status(self, number: str, status: RoomStatus) -> Room:
        with self.db.connection() as conn:
            cur = conn.execute(
                "UPDATE rooms SET status=? WHERE number=?", (status.value, number)
            )
            if cur.rowcount == 0:
                raise NotFoundError(f"Номер '{number}' не найден")
        return self.get(number)

    # -- business rules ------------------------------------------------------
    def overlaps(self, number: str, check_in: date, check_out: date,
                 exclude_id: str | None = None) -> bool:
        """True when an active booking of this room intersects [check_in, check_out)."""
        sql = (
            "SELECT 1 FROM bookings WHERE room_number=? "
            "AND status IN ('NEW','CONFIRMED','CHECKED_IN') "
            "AND check_in < ? AND ? < check_out"
        )
        params: list = [number, check_out.isoformat(), check_in.isoformat()]
        if exclude_id:
            sql += " AND id<>?"
            params.append(exclude_id)
        with self.db.connection() as conn:
            return conn.execute(sql + " LIMIT 1", params).fetchone() is not None

    def has_pending_cleaning(self, number: str) -> bool:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM housekeeping_tasks "
                "WHERE room_number=? AND status='PENDING'", (number,)
            ).fetchone()
        return row["n"] > 0

    def ensure_bookable(self, number: str, check_in: date, check_out: date,
                        exclude_id: str | None = None) -> Room:
        """A room accepts a booking for the period if it is in service and free.

        Availability is decided by the booking calendar, not by the display
        status: an occupied room may still be reserved for later dates, but an
        out-of-order room cannot be sold at all.
        """
        room = self.get(number)
        if room.status == RoomStatus.UNAVAILABLE:
            raise ConflictError(
                f"Номер {number} временно недоступен (ремонт или задержка уборки)"
            )
        if self.overlaps(number, check_in, check_out, exclude_id=exclude_id):
            raise ConflictError("Номер занят на выбранные даты: есть пересечение бронирований")
        return room

    def available(self, check_in: str | date, check_out: str | date,
                  guests_count: int = 1) -> list[Room]:
        """Rooms that can be sold for the period (in service, free, big enough)."""
        d1 = parse_date(check_in, "дата заселения")
        d2 = parse_date(check_out, "дата выселения")
        if d2 <= d1:
            raise ValidationError("Дата выселения должна быть позже даты заселения")
        need = max(1, guests_count)
        return [
            room for room in self.list()
            if room.status != RoomStatus.UNAVAILABLE
            and room.capacity >= need
            and not self.overlaps(room.number, d1, d2)
        ]

    def sync_status(self, number: str, today: date | None = None) -> Room:
        """Recalculate the display status from bookings and cleaning tasks."""
        today = today or date.today()
        room = self.get(number)
        if room.status == RoomStatus.UNAVAILABLE:
            return room  # an explicit out-of-order flag is cleared manually
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT status, check_in, check_out FROM bookings WHERE room_number=? "
                "AND status IN ('NEW','CONFIRMED','CHECKED_IN')", (number,)
            ).fetchall()
        if any(r["status"] == "CHECKED_IN" for r in rows):
            return self.set_status(number, RoomStatus.OCCUPIED)
        if self.has_pending_cleaning(number):
            return self.set_status(number, RoomStatus.CLEANING)
        if rows:
            starts_now = any(
                parse_date(r["check_in"]) <= today < parse_date(r["check_out"])
                for r in rows
            )
            return self.set_status(
                number, RoomStatus.PREPARING if starts_now else RoomStatus.BOOKED
            )
        return self.set_status(number, RoomStatus.FREE)

    def board(self, from_date: str | date, to_date: str | date) -> list[dict]:
        """Information about occupancy, preparation and cleaning needs."""
        d1 = parse_date(from_date, "дата начала")
        d2 = parse_date(to_date, "дата окончания")
        if d2 <= d1:
            raise ValidationError("Дата окончания должна быть позже даты начала")
        result = []
        with self.db.connection() as conn:
            rows = conn.execute("SELECT * FROM rooms ORDER BY number").fetchall()
            for r in rows:
                bookings = conn.execute(
                    "SELECT * FROM bookings WHERE room_number=? "
                    "AND status IN ('NEW','CONFIRMED','CHECKED_IN') "
                    "AND check_in < ? AND ? < check_out ORDER BY check_in",
                    (r["number"], d2.isoformat(), d1.isoformat()),
                ).fetchall()
                pending_tasks = conn.execute(
                    "SELECT COUNT(*) AS n FROM housekeeping_tasks "
                    "WHERE room_number=? AND status='PENDING'", (r["number"],)
                ).fetchone()["n"]
                delayed = conn.execute(
                    "SELECT COUNT(*) AS n FROM housekeeping_tasks "
                    "WHERE room_number=? AND status='PENDING' AND delay_minutes>0",
                    (r["number"],),
                ).fetchone()["n"]
                result.append({
                    "number": r["number"],
                    "category": r["category"],
                    "capacity": r["capacity"],
                    "rate_cents": r["rate_cents"],
                    "status": r["status"],
                    "status_ru": ROOM_STATUS_RU[RoomStatus(r["status"])],
                    "bookings": [
                        {
                            "id": b["id"],
                            "check_in": b["check_in"],
                            "check_out": b["check_out"],
                            "status": b["status"],
                        }
                        for b in bookings
                    ],
                    "needs_cleaning": pending_tasks > 0,
                    "cleaning_delayed": delayed > 0,
                })
        return result
