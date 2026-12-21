"""Booking module: reservations, cancellation, extension, check-in/out, relocation."""

from __future__ import annotations

import uuid
from datetime import date, datetime

from ..errors import ConflictError, NotFoundError, ValidationError
from ..models import Booking, BookingStatus, RoomStatus, parse_date
from ..storage import Database
from .billing import Billing
from .rooms import RoomFund


class Bookings:
    def __init__(self, db: Database, billing: Billing, rooms: RoomFund):
        self.db = db
        self.billing = billing
        self.rooms = rooms

    # -- helpers -------------------------------------------------------------
    def _exists(self, booking_id: str) -> None:
        with self.db.connection() as conn:
            if conn.execute("SELECT 1 FROM bookings WHERE id=?", (booking_id,)).fetchone() is None:
                raise NotFoundError(f"Бронирование '{booking_id}' не найдено")

    def _row(self, booking_id: str):
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM bookings WHERE id=?", (booking_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"Бронирование '{booking_id}' не найдено")
        return row

    def _has_overlap(self, room: str, check_in: date, check_out: date,
                     exclude_id: str | None = None) -> bool:
        return self.rooms.overlaps(room, check_in, check_out, exclude_id)

    @staticmethod
    def _overlap_in(conn, room: str, check_in: date, check_out: date,
                    exclude_id: str | None = None) -> bool:
        """Overlap test inside the caller's write transaction."""
        sql = (
            "SELECT 1 FROM bookings WHERE room_number=? "
            "AND status IN ('NEW','CONFIRMED','CHECKED_IN') "
            "AND check_in < ? AND ? < check_out"
        )
        params: list = [room, check_out.isoformat(), check_in.isoformat()]
        if exclude_id:
            sql += " AND id<>?"
            params.append(exclude_id)
        return conn.execute(sql + " LIMIT 1", params).fetchone() is not None

    def _event(self, booking_id: str, event: str, note: str = "") -> None:
        with self.db.connection() as conn:
            conn.execute(
                "INSERT INTO stay_events(booking_id,event,event_at,note) VALUES (?,?,datetime('now'),?)",
                (booking_id, event, note),
            )

    def _hydrate(self, row) -> Booking:
        with self.db.connection() as conn:
            guests = conn.execute(
                "SELECT g.passport FROM booking_guests bg JOIN guests g ON g.id=bg.guest_id "
                "WHERE bg.booking_id=? ORDER BY g.passport", (row["id"],)
            ).fetchall()
            services = conn.execute(
                "SELECT service_id FROM booking_services WHERE booking_id=? ORDER BY service_id",
                (row["id"],),
            ).fetchall()
        return Booking(
            id=row["id"], room_number=row["room_number"],
            check_in=parse_date(row["check_in"]), check_out=parse_date(row["check_out"]),
            guests_count=row["guests_count"], special_requests=row["special_requests"],
            status=BookingStatus(row["status"]), tariff_id=row["tariff_id"],
            created_at=row["created_at"],
            guest_passports=tuple(g["passport"] for g in guests),
            service_ids=tuple(s["service_id"] for s in services),
        )

    # -- commands ------------------------------------------------------------
    def create(self, room_number: str, check_in: str | date, check_out: str | date,
               guests_count: int, special_requests: str = "", tariff_id: int | None = None,
               guest_passports: list[str] | None = None) -> Booking:
        d1 = parse_date(check_in, "дата заселения")
        d2 = parse_date(check_out, "дата выселения")
        today = date.today()
        if d2 <= d1:
            raise ValidationError("Дата выселения должна быть позже даты заселения")
        if d1 < today:
            raise ValidationError("Дата заселения не может быть в прошлом")
        if not isinstance(guests_count, int) or guests_count <= 0:
            raise ValidationError("Количество гостей должно быть > 0")
        room = self.rooms.ensure_bookable(room_number, d1, d2)
        if guests_count > room.capacity:
            raise ConflictError(
                f"Номер {room_number} вмещает {room.capacity} гостей, запрошено {guests_count}"
            )
        if d1 <= today and self.rooms.has_pending_cleaning(room_number):
            raise ConflictError(
                f"Номер {room_number} не подготовлен к заселению: сначала завершите уборку"
            )

        if tariff_id is None:
            tariff_id = self.billing.default_tariff_id()
        self.billing.tariff(tariff_id)
        passports = list(dict.fromkeys(guest_passports or []))
        if len(passports) > guests_count:
            raise ValidationError("Список гостей больше указанного количества")

        bid = "BK-" + datetime.now().strftime("%Y%m%d") + "-" + uuid.uuid4().hex[:6].upper()
        # Check and insert under one write lock: two operators booking the same
        # room at the same moment must not both pass the availability test.
        with self.db.write_transaction() as conn:
            room_row = conn.execute(
                "SELECT status FROM rooms WHERE number=?", (room_number,)
            ).fetchone()
            if room_row is None:
                raise NotFoundError(f"Номер '{room_number}' не найден")
            if room_row["status"] == RoomStatus.UNAVAILABLE.value:
                raise ConflictError(
                    f"Номер {room_number} временно недоступен (ремонт или задержка уборки)"
                )
            if conn.execute(
                "SELECT 1 FROM bookings WHERE room_number=? "
                "AND status IN ('NEW','CONFIRMED','CHECKED_IN') "
                "AND check_in < ? AND ? < check_out LIMIT 1",
                (room_number, d2.isoformat(), d1.isoformat()),
            ).fetchone() is not None:
                raise ConflictError(
                    "Номер занят на выбранные даты: есть пересечение бронирований"
                )
            for p in passports:
                if conn.execute("SELECT 1 FROM guests WHERE passport=?", (p,)).fetchone() is None:
                    raise NotFoundError(f"Гость с паспортом '{p}' не найден")
            conn.execute(
                "INSERT INTO bookings(id,room_number,check_in,check_out,guests_count,"
                "special_requests,status,tariff_id,created_at) VALUES (?,?,?,?,?,?,?,?,datetime('now'))",
                (bid, room_number, d1.isoformat(), d2.isoformat(), guests_count,
                 (special_requests or "").strip(), BookingStatus.CONFIRMED.value, tariff_id),
            )
            for p in passports:
                gid = conn.execute("SELECT id FROM guests WHERE passport=?", (p,)).fetchone()["id"]
                conn.execute(
                    "INSERT INTO booking_guests(booking_id,guest_id) VALUES (?,?)", (bid, gid)
                )
        self.rooms.sync_status(room_number)
        self._event(bid, "CREATED", f"{d1.isoformat()} — {d2.isoformat()}")
        self.billing.recalculate(bid)
        return self.get(bid)

    def get(self, booking_id: str) -> Booking:
        return self._hydrate(self._row(booking_id))

    def list(self, status: str | None = None, from_date: str | None = None,
             to_date: str | None = None) -> list[Booking]:
        sql = "SELECT * FROM bookings WHERE 1=1"
        params: list = []
        if status:
            sql += " AND status=?"
            params.append(status)
        if from_date:
            sql += " AND check_out > ?"
            params.append(parse_date(from_date, "from_date").isoformat())
        if to_date:
            sql += " AND check_in < ?"
            params.append(parse_date(to_date, "to_date").isoformat())
        sql += " ORDER BY check_in, id"
        with self.db.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._hydrate(r) for r in rows]

    def cancel(self, booking_id: str) -> Booking:
        row = self._row(booking_id)
        if BookingStatus(row["status"]) not in (BookingStatus.NEW, BookingStatus.CONFIRMED):
            raise ConflictError("Отменять можно только новую или подтверждённую бронь")
        with self.db.write_transaction() as conn:
            updated = conn.execute(
                "UPDATE bookings SET status='CANCELLED' "
                "WHERE id=? AND status IN ('NEW','CONFIRMED')",
                (booking_id,),
            )
            if updated.rowcount == 0:
                raise ConflictError("Бронь уже отменена или закрыта другим оператором")
            conn.execute(
                "UPDATE invoices SET total_cents=0, nights=0, calculated_at=datetime('now') "
                "WHERE booking_id=?", (booking_id,),
            )
        self._event(booking_id, "CANCELLED", "Отмена без штрафа")
        self.rooms.sync_status(row["room_number"])
        return self.get(booking_id)

    def extend(self, booking_id: str, new_check_out: str | date) -> Booking:
        row = self._row(booking_id)
        old_out = parse_date(row["check_out"])
        new_out = parse_date(new_check_out, "новая дата выселения")
        if new_out <= old_out:
            raise ValidationError("Новая дата выселения должна быть позже текущей")
        if BookingStatus(row["status"]) not in (
            BookingStatus.NEW, BookingStatus.CONFIRMED, BookingStatus.CHECKED_IN
        ):
            raise ConflictError("Продление невозможно для закрытой или отменённой брони")
        if self._has_overlap(row["room_number"], old_out, new_out, exclude_id=booking_id):
            raise ConflictError("Продление невозможно: номер занят на новые даты")
        with self.db.write_transaction() as conn:
            if conn.execute(
                "SELECT 1 FROM bookings WHERE room_number=? AND id<>? "
                "AND status IN ('NEW','CONFIRMED','CHECKED_IN') "
                "AND check_in < ? AND ? < check_out LIMIT 1",
                (row["room_number"], booking_id, new_out.isoformat(), old_out.isoformat()),
            ).fetchone() is not None:
                raise ConflictError("Продление невозможно: номер занят на новые даты")
            conn.execute("UPDATE bookings SET check_out=? WHERE id=?",
                         (new_out.isoformat(), booking_id))
        self._event(booking_id, "EXTENDED", f"{old_out.isoformat()} → {new_out.isoformat()}")
        self.billing.recalculate(booking_id)
        return self.get(booking_id)

    def check_in(self, booking_id: str, actual_date: str | date | None = None) -> Booking:
        row = self._row(booking_id)
        if BookingStatus(row["status"]) != BookingStatus.CONFIRMED:
            raise ConflictError("Заселение оформляется только для подтверждённой брони")
        when = parse_date(actual_date) if actual_date else date.today()
        planned_in = parse_date(row["check_in"])
        planned_out = parse_date(row["check_out"])
        if when < planned_in:
            raise ValidationError("Дата фактического заселения раньше даты бронирования")
        if when >= planned_out:
            raise ValidationError(
                "Дата фактического заселения должна быть раньше даты выселения — продлите бронь"
            )
        room = self.rooms.get(row["room_number"])
        if room.status == RoomStatus.UNAVAILABLE:
            raise ConflictError(
                "Забронированный номер временно недоступен — сначала переселите гостя или отмените бронь"
            )
        if self.rooms.has_pending_cleaning(row["room_number"]):
            raise ConflictError(
                f"Номер {row['room_number']} ещё не убран: гостя нельзя заселить до завершения уборки"
            )
        with self.db.write_transaction() as conn:
            other = conn.execute(
                "SELECT id FROM bookings WHERE room_number=? AND status='CHECKED_IN' AND id<>?",
                (row["room_number"], booking_id),
            ).fetchone()
            if other is not None:
                raise ConflictError(
                    f"В номере {row['room_number']} уже проживает гость по брони {other['id']}"
                )
            updated = conn.execute(
                "UPDATE bookings SET status='CHECKED_IN', actual_check_in=? "
                "WHERE id=? AND status='CONFIRMED'",
                (when.isoformat(), booking_id),
            )
            if updated.rowcount == 0:
                raise ConflictError("Бронь уже обработана другим оператором")
        self.rooms.sync_status(row["room_number"])
        self._event(booking_id, "CHECKED_IN", when.isoformat())
        # The real arrival date is stored, so later extensions and extra
        # services recalculate from the same date instead of the planned one.
        self.billing.recalculate(booking_id)
        return self.get(booking_id)

    def check_out(self, booking_id: str, actual_date: str | date | None = None) -> Booking:
        row = self._row(booking_id)
        if BookingStatus(row["status"]) != BookingStatus.CHECKED_IN:
            raise ConflictError("Выселение оформляется только для заселённой брони")
        when = parse_date(actual_date) if actual_date else date.today()
        check_in = parse_date(row["actual_check_in"] or row["check_in"])
        planned_out = parse_date(row["check_out"])
        if when < check_in:
            raise ValidationError("Дата выселения раньше даты заселения")
        nights = max(1, (when - check_in).days)
        # One guarded UPDATE decides who checks the guest out; only that request
        # creates the cleaning task, so a double click cannot queue two cleanings.
        with self.db.write_transaction() as conn:
            updated = conn.execute(
                "UPDATE bookings SET status='CHECKED_OUT' "
                "WHERE id=? AND status='CHECKED_IN'",
                (booking_id,),
            )
            if updated.rowcount == 0:
                raise ConflictError("Выселение уже оформлено другим оператором")
            conn.execute(
                "INSERT INTO housekeeping_tasks(room_number,created_at,scheduled_for,status) "
                "SELECT ?,datetime('now'),?,'PENDING' "
                "WHERE NOT EXISTS (SELECT 1 FROM housekeeping_tasks "
                "WHERE room_number=? AND status='PENDING')",
                (row["room_number"], when.isoformat(), row["room_number"]),
            )
        self.rooms.sync_status(row["room_number"])
        self._event(booking_id, "CHECKED_OUT", when.isoformat())
        self.billing.recalculate(booking_id, nights=nights)
        if when < planned_out:
            self._event(booking_id, "EARLY_CHECKOUT", f"план {planned_out.isoformat()}")
        elif when > planned_out:
            self._event(booking_id, "LATE_CHECKOUT", f"план {planned_out.isoformat()}")
        return self.get(booking_id)

    def relocate(self, booking_id: str, new_room: str) -> Booking:
        row = self._row(booking_id)
        if BookingStatus(row["status"]) != BookingStatus.CHECKED_IN:
            raise ConflictError("Переселение возможно только для заселённого гостя")
        if new_room == row["room_number"]:
            raise ConflictError("Гость уже проживает в этом номере")
        target = self.rooms.ensure_bookable(
            new_room, parse_date(row["check_in"]), parse_date(row["check_out"]),
            exclude_id=booking_id,
        )
        if row["guests_count"] > target.capacity:
            raise ConflictError("Новый номер слишком маленький для количества гостей")
        old_room = row["room_number"]
        with self.db.write_transaction() as conn:
            if self._overlap_in(conn, new_room, parse_date(row["check_in"]),
                                parse_date(row["check_out"]), exclude_id=booking_id):
                raise ConflictError("В новом номере есть пересекающиеся бронирования")
            target_status = conn.execute(
                "SELECT status FROM rooms WHERE number=?", (new_room,)
            ).fetchone()["status"]
            if target_status == RoomStatus.UNAVAILABLE.value:
                raise ConflictError(f"Номер {new_room} временно недоступен")
            conn.execute("UPDATE bookings SET room_number=? WHERE id=?", (new_room, booking_id))
            conn.execute(
                "INSERT INTO housekeeping_tasks(room_number,created_at,scheduled_for,status) "
                "VALUES (?,datetime('now'),date('now'),'PENDING')", (old_room,),
            )
        self.rooms.sync_status(old_room)
        self.rooms.sync_status(new_room)
        self._event(booking_id, "RELOCATED", f"{old_room} → {new_room}")
        self.billing.recalculate(booking_id)
        return self.get(booking_id)

    def change_room(self, booking_id: str, new_room: str) -> Booking:
        """Move a not-yet-checked-in booking to another room."""
        row = self._row(booking_id)
        if BookingStatus(row["status"]) not in (BookingStatus.NEW, BookingStatus.CONFIRMED):
            raise ConflictError("Смену номера до заселения можно только для ещё не заселённой брони")
        if new_room == row["room_number"]:
            raise ConflictError("Бронь уже оформлена на этот номер")
        target = self.rooms.ensure_bookable(
            new_room, parse_date(row["check_in"]), parse_date(row["check_out"]),
            exclude_id=booking_id,
        )
        if row["guests_count"] > target.capacity:
            raise ConflictError("Новый номер слишком маленький")
        old_room = row["room_number"]
        with self.db.write_transaction() as conn:
            if self._overlap_in(conn, new_room, parse_date(row["check_in"]),
                                parse_date(row["check_out"]), exclude_id=booking_id):
                raise ConflictError("В новом номере есть пересекающиеся бронирования")
            target_status = conn.execute(
                "SELECT status FROM rooms WHERE number=?", (new_room,)
            ).fetchone()["status"]
            if target_status == RoomStatus.UNAVAILABLE.value:
                raise ConflictError(f"Номер {new_room} временно недоступен")
            conn.execute("UPDATE bookings SET room_number=? WHERE id=?", (new_room, booking_id))
        self.rooms.sync_status(old_room)
        self.rooms.sync_status(new_room)
        self._event(booking_id, "ROOM_CHANGED", f"{old_room} → {new_room}")
        self.billing.recalculate(booking_id)
        return self.get(booking_id)

    def events(self, booking_id: str) -> list[dict]:
        self._exists(booking_id)
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT event,event_at,note FROM stay_events WHERE booking_id=? ORDER BY id",
                (booking_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def history(self, passport: str) -> list[dict]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT b.* FROM bookings b JOIN booking_guests bg ON bg.booking_id=b.id "
                "JOIN guests g ON g.id=bg.guest_id WHERE g.passport=? ORDER BY b.check_in DESC",
                (passport,),
            ).fetchall()
        return [
            {
                "id": r["id"], "room": r["room_number"],
                "check_in": r["check_in"], "check_out": r["check_out"],
                "status": r["status"], "special_requests": r["special_requests"],
            }
            for r in rows
        ]
