"""Value objects and enums. All money values are integer cents."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import Enum


class RoomStatus(str, Enum):
    FREE = "FREE"
    BOOKED = "BOOKED"
    PREPARING = "PREPARING"
    OCCUPIED = "OCCUPIED"
    CLEANING = "CLEANING"
    UNAVAILABLE = "UNAVAILABLE"


class BookingStatus(str, Enum):
    NEW = "NEW"
    CONFIRMED = "CONFIRMED"
    CHECKED_IN = "CHECKED_IN"
    CHECKED_OUT = "CHECKED_OUT"
    CANCELLED = "CANCELLED"


class TaskStatus(str, Enum):
    PENDING = "PENDING"
    DONE = "DONE"


class Role(str, Enum):
    ADMIN = "ADMIN"
    MANAGER = "MANAGER"
    CLEANER = "CLEANER"
    HEAD = "HEAD"


class ServiceKind(str, Enum):
    MEAL = "MEAL"
    PARKING = "PARKING"
    LAUNDRY = "LAUNDRY"


ROOM_STATUS_RU = {
    RoomStatus.FREE: "Свободен",
    RoomStatus.BOOKED: "Забронирован",
    RoomStatus.PREPARING: "Подготовка к заселению",
    RoomStatus.OCCUPIED: "Заселён",
    RoomStatus.CLEANING: "Нужна уборка",
    RoomStatus.UNAVAILABLE: "Недоступен",
}
BOOKING_STATUS_RU = {
    BookingStatus.NEW: "Новая",
    BookingStatus.CONFIRMED: "Подтверждена",
    BookingStatus.CHECKED_IN: "Заселение оформлено",
    BookingStatus.CHECKED_OUT: "Выселение оформлено",
    BookingStatus.CANCELLED: "Отменена",
}


def parse_date(value: str | date, field_name: str = "дата") -> date:
    """Strict ISO date parser: rejects '10.12.2026' and other formats."""
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError(f"{field_name}: ожидается строка YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{field_name}: неверный формат '{value}', нужен YYYY-MM-DD") from exc


@dataclass(frozen=True)
class Tariff:
    id: int
    name: str
    season_factor: Decimal
    discount_percent: Decimal
    penalty_cents: int


@dataclass(frozen=True)
class Room:
    number: str
    category: str
    capacity: int
    rate_cents: int
    status: RoomStatus


@dataclass(frozen=True)
class Booking:
    id: str
    room_number: str
    check_in: date
    check_out: date
    guests_count: int
    special_requests: str
    status: BookingStatus
    tariff_id: int
    created_at: str
    guest_passports: tuple[str, ...] = field(default_factory=tuple)
    service_ids: tuple[int, ...] = field(default_factory=tuple)

    def overlaps(self, other_in: date, other_out: date) -> bool:
        """Half-open intervals [in, out): adjacent bookings do not intersect."""
        return self.check_in < other_out and other_in < self.check_out
