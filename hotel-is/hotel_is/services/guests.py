"""Guest registration module."""

from __future__ import annotations

from ..errors import ConflictError, NotFoundError, ValidationError
from ..storage import Database


class Guests:
    def __init__(self, db: Database):
        self.db = db

    def add(self, passport: str, full_name: str, phone: str = "") -> dict:
        if not passport.strip() or not full_name.strip():
            raise ValidationError("Паспорт и ФИО обязательны")
        with self.db.connection() as conn:
            try:
                cur = conn.execute(
                    "INSERT INTO guests(passport,full_name,phone) VALUES (?,?,?)",
                    (passport.strip(), full_name.strip(), phone.strip()),
                )
            except Exception as exc:
                raise ConflictError(f"Гость с паспортом '{passport}' уже зарегистрирован") from exc
            gid = cur.lastrowid
        return self.get(passport)

    def get(self, passport: str) -> dict:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM guests WHERE passport=?", (passport,)).fetchone()
        if row is None:
            raise NotFoundError(f"Гость с паспортом '{passport}' не найден")
        return dict(row)

    def list(self) -> list[dict]:
        with self.db.connection() as conn:
            rows = conn.execute("SELECT * FROM guests ORDER BY full_name").fetchall()
        return [dict(r) for r in rows]
