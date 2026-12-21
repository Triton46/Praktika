"""Cost calculation: tariffs, seasonal factors, discounts, extras, penalties.

Money is stored as integer cents; all coefficients are Decimal to avoid
floating-point errors.
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP, InvalidOperation

from ..errors import ValidationError
from ..models import Tariff, parse_date
from ..storage import Database


def to_decimal(value: object, field: str, minimum: Decimal | None = None) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValidationError(f"{field}: неверное число '{value}'") from exc
    if not result.is_finite():
        raise ValidationError(f"{field}: число должно быть конечным")
    if minimum is not None and result < minimum:
        raise ValidationError(f"{field}: значение должно быть >= {minimum}")
    return result


class Billing:
    def __init__(self, db: Database):
        self.db = db

    def tariff(self, tariff_id: int) -> Tariff:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM tariffs WHERE id=?", (tariff_id,)).fetchone()
        if row is None:
            raise ValidationError(f"Тариф с id={tariff_id} не найден")
        return Tariff(
            id=row["id"], name=row["name"],
            season_factor=to_decimal(row["season_factor"], "сезонный коэффициент", Decimal("0")),
            discount_percent=to_decimal(row["discount_percent"], "скидка", Decimal("0")),
            penalty_cents=row["penalty_cents"],
        )

    def default_tariff_id(self) -> int:
        with self.db.connection() as conn:
            row = conn.execute("SELECT id FROM tariffs ORDER BY id LIMIT 1").fetchone()
        if row is None:
            raise ValidationError("В базе нет тарифов — выполните seed")
        return row["id"]

    def add_tariff(self, name: str, season_factor: str, discount_percent: str,
                   penalty_cents: int) -> Tariff:
        factor = to_decimal(season_factor, "сезонный коэффициент", Decimal("0"))
        disc = to_decimal(discount_percent, "скидка", Decimal("0"))
        if disc > Decimal("100"):
            raise ValidationError("Скидка не может превышать 100%")
        if penalty_cents < 0:
            raise ValidationError("Штраф не может быть отрицательным")
        with self.db.connection() as conn:
            cur = conn.execute(
                "INSERT INTO tariffs(name,season_factor,discount_percent,penalty_cents) "
                "VALUES (?,?,?,?)",
                (name, str(factor), str(disc), penalty_cents),
            )
            tid = cur.lastrowid
        return self.tariff(tid)

    def list_tariffs(self) -> list[Tariff]:
        with self.db.connection() as conn:
            rows = conn.execute("SELECT id FROM tariffs ORDER BY id").fetchall()
        return [self.tariff(r["id"]) for r in rows]

    def services_total_cents(self, booking_id: str) -> int:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT s.price_cents, bs.quantity FROM booking_services bs "
                "JOIN extra_services s ON s.id=bs.service_id WHERE bs.booking_id=?",
                (booking_id,),
            ).fetchall()
        return sum(r["price_cents"] * r["quantity"] for r in rows)

    def breakdown(self, booking_id: str, nights: int | None = None) -> dict:
        """Every component of the price, so the invoice can be explained."""
        with self.db.connection() as conn:
            b = conn.execute(
                "SELECT room_number, check_in, actual_check_in, check_out, tariff_id "
            "FROM bookings WHERE id=?",
                (booking_id,),
            ).fetchone()
            if b is None:
                raise ValidationError(f"Бронирование '{booking_id}' не найдено")
            rate = conn.execute(
                "SELECT rate_cents FROM rooms WHERE number=?", (b["room_number"],)
            ).fetchone()["rate_cents"]
        if nights is None:
            start = b["actual_check_in"] or b["check_in"]
            nights = (parse_date(b["check_out"]) - parse_date(start)).days
        if nights <= 0:
            raise ValidationError("Количество ночей должно быть > 0")
        tariff = self.tariff(b["tariff_id"])
        services = self.services_total_cents(booking_id)
        base = (Decimal(rate) * tariff.season_factor * nights).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
        discount = (base * tariff.discount_percent / Decimal("100")).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
        total = int(base - discount) + services + tariff.penalty_cents
        return {
            "booking_id": booking_id,
            "tariff": tariff.name,
            "nights": nights,
            "rate_cents": rate,
            "season_factor": str(tariff.season_factor),
            "discount_percent": str(tariff.discount_percent),
            "base_cents": int(base),
            "discount_cents": int(discount),
            "services_cents": services,
            "penalty_cents": tariff.penalty_cents,
            "total_cents": total,
            "total_ru": f"{total // 100} ₽ {total % 100:02d} коп.",
        }

    def recalculate(self, booking_id: str, nights: int | None = None) -> dict:
        data = self.breakdown(booking_id, nights)
        with self.db.connection() as conn:
            conn.execute(
                "INSERT INTO invoices(booking_id,nights,total_cents,paid,calculated_at) "
                "VALUES (?,?,?,0,datetime('now')) "
                "ON CONFLICT(booking_id) DO UPDATE SET "
                "nights=excluded.nights, total_cents=excluded.total_cents, "
                "calculated_at=excluded.calculated_at",
                (booking_id, data["nights"], data["total_cents"]),
            )
        return {
            "booking_id": booking_id,
            "nights": data["nights"],
            "total_cents": data["total_cents"],
            "total_ru": data["total_ru"],
        }

    def invoice(self, booking_id: str) -> dict:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM invoices WHERE booking_id=?", (booking_id,)
            ).fetchone()
        if row is None:
            raise ValidationError(f"Счёт для '{booking_id}' не найден")
        return dict(row)

    def pay(self, booking_id: str) -> dict:
        inv = self.invoice(booking_id)
        with self.db.connection() as conn:
            conn.execute("UPDATE invoices SET paid=1 WHERE booking_id=?", (booking_id,))
        inv["paid"] = 1
        return inv
