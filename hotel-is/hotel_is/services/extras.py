"""Additional services catalog: meals, parking, laundry."""

from __future__ import annotations

from ..errors import ConflictError, ValidationError
from ..models import ServiceKind
from ..storage import Database


class Extras:
    def __init__(self, db: Database):
        self.db = db

    def add_catalog_item(self, name: str, kind: str, price_cents: int) -> dict:
        if kind not in {k.value for k in ServiceKind}:
            raise ValidationError(
                f"Неизвестный тип услуги '{kind}'. Допустимо: MEAL, PARKING, LAUNDRY"
            )
        if price_cents < 0:
            raise ValidationError("Цена не может быть отрицательной")
        with self.db.connection() as conn:
            try:
                cur = conn.execute(
                    "INSERT INTO extra_services(name,kind,price_cents) VALUES (?,?,?)",
                    (name, kind, price_cents),
                )
            except Exception as exc:
                raise ConflictError(f"Услуга '{name}' уже есть в каталоге") from exc
            sid = cur.lastrowid
        return self.get(sid)

    def get(self, service_id: int) -> dict:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM extra_services WHERE id=?", (service_id,)
            ).fetchone()
        if row is None:
            raise ValidationError(f"Услуга id={service_id} не найдена")
        return dict(row)

    def list(self) -> list[dict]:
        with self.db.connection() as conn:
            rows = conn.execute("SELECT * FROM extra_services ORDER BY id").fetchall()
        return [dict(r) for r in rows]

    def add_to_booking(self, booking_id: str, service_id: int, quantity: int = 1) -> dict:
        if quantity <= 0:
            raise ValidationError("Количество услуги должно быть > 0")
        self.get(service_id)
        with self.db.connection() as conn:
            b = conn.execute("SELECT status FROM bookings WHERE id=?", (booking_id,)).fetchone()
            if b is None:
                raise ValidationError(f"Бронирование '{booking_id}' не найдено")
            if b["status"] not in ("NEW", "CONFIRMED", "CHECKED_IN"):
                raise ConflictError("Нельзя добавить услугу к закрытой брони")
            conn.execute(
                "INSERT INTO booking_services(booking_id,service_id,quantity) VALUES (?,?,?) "
                "ON CONFLICT(booking_id,service_id) DO UPDATE SET "
                "quantity=quantity+excluded.quantity",
                (booking_id, service_id, quantity),
            )
        return {"booking_id": booking_id, "service_id": service_id, "quantity": quantity}
