"""Reports: occupancy, revenue, bookings and category popularity."""

from __future__ import annotations

from datetime import date

from ..errors import ValidationError
from ..models import parse_date
from ..storage import Database


def _period(from_date: str | date, to_date: str | date) -> tuple[date, date]:
    d1 = parse_date(from_date, "дата начала периода")
    d2 = parse_date(to_date, "дата окончания периода")
    if d2 <= d1:
        raise ValidationError("Дата окончания периода должна быть позже даты начала")
    return d1, d2


class Reports:
    def __init__(self, db: Database):
        self.db = db

    def occupancy(self, from_date: str | date, to_date: str | date) -> dict:
        d1, d2 = _period(from_date, to_date)
        total_days = (d2 - d1).days
        with self.db.connection() as conn:
            rooms = conn.execute("SELECT number, category FROM rooms ORDER BY number").fetchall()
            bookings = conn.execute(
                "SELECT room_number, check_in, check_out FROM bookings WHERE status<>'CANCELLED'"
            ).fetchall()
        rows = []
        for room in rooms:
            busy = 0
            for b in bookings:
                if b["room_number"] != room["number"]:
                    continue
                start = max(parse_date(b["check_in"]), d1)
                end = min(parse_date(b["check_out"]), d2)
                if end > start:
                    busy += (end - start).days
            rows.append({
                "room": room["number"], "category": room["category"],
                "busy_days": busy, "total_days": total_days,
                "occupancy_percent": round(busy * 100 / total_days, 2),
            })
        overall_busy = sum(r["busy_days"] for r in rows)
        overall_total = total_days * len(rows)
        return {
            "from": d1.isoformat(), "to": d2.isoformat(), "rooms": rows,
            "hotel_occupancy_percent": (
                round(overall_busy * 100 / overall_total, 2) if overall_total else 0.0
            ),
        }

    def revenue(self, from_date: str | date, to_date: str | date) -> dict:
        d1, d2 = _period(from_date, to_date)
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT b.id, b.room_number, b.check_in, i.total_cents, i.paid "
                "FROM invoices i JOIN bookings b ON b.id=i.booking_id "
                "WHERE b.check_in >= ? AND b.check_in < ? AND b.status<>'CANCELLED' "
                "ORDER BY b.check_in",
                (d1.isoformat(), d2.isoformat()),
            ).fetchall()
        total = sum(r["total_cents"] for r in rows)
        paid = sum(r["total_cents"] for r in rows if r["paid"])
        return {
            "from": d1.isoformat(), "to": d2.isoformat(),
            "bookings": len(rows),
            "total_cents": total, "paid_cents": paid,
            "total_ru": f"{total // 100} ₽ {total % 100:02d} коп.",
            "items": [dict(r) for r in rows],
        }

    def bookings_by_status(self) -> dict:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS n FROM bookings GROUP BY status ORDER BY status"
            ).fetchall()
        return {r["status"]: r["n"] for r in rows}

    def category_popularity(self, from_date: str | date, to_date: str | date) -> dict:
        d1, d2 = _period(from_date, to_date)
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT r.category, COUNT(*) AS bookings, "
                "SUM(CAST(julianday(MIN(b.check_out, ?)) - julianday(MAX(b.check_in, ?)) AS INTEGER)) AS nights "
                "FROM bookings b JOIN rooms r ON r.number=b.room_number "
                "WHERE b.status<>'CANCELLED' AND b.check_in < ? AND b.check_out > ? "
                "GROUP BY r.category ORDER BY bookings DESC",
                (d2.isoformat(), d1.isoformat(), d2.isoformat(), d1.isoformat()),
            ).fetchall()
        return {
            "from": d1.isoformat(), "to": d2.isoformat(),
            "categories": [
                {"category": r["category"], "bookings": r["bookings"],
                 "nights": int(r["nights"] or 0)}
                for r in rows
            ],
        }
