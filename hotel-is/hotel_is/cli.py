"""Command line interface, end-to-end demo and web launcher."""

from __future__ import annotations

import argparse
import json
import uuid
from dataclasses import asdict, is_dataclass
from datetime import date, timedelta
from enum import Enum

from .app import HotelIS
from .errors import HotelError
from .models import Role

def demo_db_uri() -> str:
    """A brand-new in-memory database for every demo run."""
    return f"file:hotelis_demo_{uuid.uuid4().hex}?mode=memory&cache=shared"


def _json_default(value):
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value):
        return asdict(value)
    return str(value)


def show(title: str, value) -> None:
    print(f"\n--- {title} ---")
    print(json.dumps(value, ensure_ascii=False, indent=2, default=_json_default))


def demo(app: HotelIS) -> None:
    """Runs every scenario from the assignment on a throw-away database."""
    today = date.today()
    d1 = today + timedelta(days=7)
    d2 = d1 + timedelta(days=3)

    print("== Демонстрация информационной системы гостиницы ==")
    role_manager = app.login("manager", "man123")
    role_cleaner = app.login("cleaner", "clean123")
    role_head = app.login("head", "head123")
    show("Вход в систему (роли)", [role_manager.value, role_cleaner.value, role_head.value])

    show("Номерной фонд", app.list_rooms(actor=role_manager))
    try:
        app.guests.get("4500123456")
    except HotelError:
        app.add_guest("4500123456", "Иванов Иван Иванович", "+7 999 123-45-67",
                      actor=role_manager)
    show("Регистрация гостя", app.guests.get("4500123456"))

    b = app.create_booking("101", d1.isoformat(), d2.isoformat(), 2,
                           "тихий номер, завтрак", guest_passports=["4500123456"],
                           actor=role_manager)
    show("Бронирование создано", b)
    show("Счёт (тариф + сезон + скидка)", app.invoice(b.id, actor=role_manager))

    try:
        app.create_booking("101", d1.isoformat(), d2.isoformat(), 1, actor=role_manager)
        raise AssertionError("Пересечение бронирований должно быть отклонено")
    except HotelError as exc:
        print(f"\n[OK] Пересечение отклонено: {exc}")

    app.add_service_to_booking(b.id, 1, 2, actor=role_manager)  # завтрак x2
    show("Счёт после доп. услуг", app.invoice(b.id, actor=role_manager))

    b = app.check_in(b.id, d1.isoformat(), actor=role_manager)
    show("Заселение", b)
    show("Доска занятости", app.room_board(d1.isoformat(), d2.isoformat(), actor=role_manager))

    b = app.extend_booking(b.id, (d2 + timedelta(days=1)).isoformat(), actor=role_manager)
    show("Продление проживания", b)

    b = app.check_out(b.id, (d2 + timedelta(days=1)).isoformat(), actor=role_manager)
    show("Выселение", b)
    tasks = app.list_cleaning_tasks(only_pending=True, actor=role_cleaner)
    show("Задание на уборку", tasks)
    if tasks:
        app.delay_cleaning(tasks[0]["id"], 30, actor=role_cleaner)
        show("Задержка уборки", app.list_cleaning_tasks(actor=role_cleaner))
        try:
            app.create_booking("101", today.isoformat(), (today + timedelta(days=1)).isoformat(),
                               1, actor=role_manager)
            raise AssertionError("Заселение в неубранный номер должно быть отклонено")
        except HotelError as exc:
            print(f"\n[OK] Неубранный номер не продаётся: {exc}")
        app.complete_cleaning(tasks[0]["id"], actor=role_cleaner)
        show("Уборка завершена", app.list_cleaning_tasks(actor=role_cleaner))

    show("История проживания гостя", app.guest_history("4500123456", actor=role_manager))
    show("События бронирования", app.booking_events(b.id, actor=role_manager))

    # Unavailable booked room -> relocation
    try:
        app.rooms.get("103")
    except HotelError:
        app.add_room("103", "Standard", 2, 450000, actor=Role.ADMIN)
    b2 = app.create_booking("102", d1.isoformat(), d2.isoformat(), 1, actor=role_manager)
    show("Вторая бронь", b2)
    show("Номер временно недоступен", app.set_room_unavailable(
        "102", "поломка кондиционера", actor=Role.ADMIN))
    show("Переселение в 103", app.resolve_unavailable(
        "102", action="relocate", new_room="103", actor=Role.ADMIN))

    try:
        app.report_revenue(d1.isoformat(), d2.isoformat(), actor=role_cleaner)
        raise AssertionError("Уборщик не должен видеть отчёты")
    except HotelError as exc:
        print(f"\n[OK] Разделение прав: {exc}")

    show("Отчёт по загрузке", app.report_occupancy(d1.isoformat(), d2.isoformat(), actor=role_head))
    show("Отчёт по доходам", app.report_revenue(d1.isoformat(), d2.isoformat(), actor=role_head))
    show("Отчёт по бронированиям", app.report_bookings(actor=role_head))
    show("Популярность категорий", app.report_popularity(
        d1.isoformat(), d2.isoformat(), actor=role_head))
    print("\n== Демонстрация завершена без ошибок ==")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="hotel-is", description="Информационная система гостиницы (Python, stdlib, SQLite)"
    )
    sub = p.add_subparsers(dest="command")
    sub.add_parser("demo", help="полный сценарий на временной базе (можно запускать многократно)")
    sub.add_parser("init", help="создать БД data/hotel.db и демо-данные")
    sub.add_parser("rooms", help="список номеров").add_argument("--category")
    board = sub.add_parser("board", help="доска занятости")
    board.add_argument("--from", dest="from_date", required=True)
    board.add_argument("--to", required=True)
    sub.add_parser("guests", help="список гостей")
    bookings = sub.add_parser("bookings", help="список бронирований")
    bookings.add_argument("--status")
    book = sub.add_parser("book", help="создать бронирование")
    for name in ("room", "in", "out", "guests"):
        book.add_argument("--" + name, required=True)
    book.add_argument("--passport", action="append", default=[])
    book.add_argument("--wishes", dest="wishes", default="")
    for cmd in ("checkin", "checkout", "cancel"):
        sub.add_parser(cmd).add_argument("id")
    ext = sub.add_parser("extend", help="продлить бронирование")
    ext.add_argument("id")
    ext.add_argument("--to", required=True)
    sub.add_parser("services", help="каталог дополнительных услуг")
    rep = sub.add_parser("reports", help="все отчёты за период")
    rep.add_argument("--from", dest="from_date", required=True)
    rep.add_argument("--to", required=True)
    web = sub.add_parser("web", help="открыть систему в браузере")
    web.add_argument("--port", type=int, default=8000)
    web.add_argument("--host", default="127.0.0.1")
    api = sub.add_parser("api", help="запустить REST API")
    api.add_argument("--port", type=int, default=8000)
    api.add_argument("--host", default="127.0.0.1")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cmd = args.command or "demo"
    try:
        if cmd == "web":
            from .web import serve_web
            serve_web(HotelIS(), args.host, args.port)
            return 0
        if cmd == "api":
            from .api import serve
            serve(HotelIS(), args.host, args.port)
            return 0
        app = HotelIS(demo_db_uri() if cmd == "demo" else "data/hotel.db")
        if cmd == "demo":
            demo(app)
        elif cmd == "init":
            app.db.seed()
            show("База готова", {"path": str(app.db.path), "rooms": len(app.list_rooms())})
        elif cmd == "rooms":
            show("Номера", app.list_rooms(category=args.category))
        elif cmd == "board":
            show("Доска занятости", app.room_board(args.from_date, args.to))
        elif cmd == "guests":
            show("Гости", app.list_guests())
        elif cmd == "bookings":
            show("Бронирования", [
                {"id": str(b.id), "room": b.room_number, "status": b.status.value,
                 "in": str(b.check_in), "out": str(b.check_out)}
                for b in app.list_bookings(status=args.status)
            ])
        elif cmd == "book":
            b = app.create_booking(
                args.room, args.__dict__["in"], args.out, int(args.guests),
                args.wishes, guest_passports=args.passport,
            )
            show("Бронирование создано", b)
        elif cmd == "checkin":
            show("Заселение", app.check_in(args.id))
        elif cmd == "checkout":
            show("Выселение", app.check_out(args.id))
        elif cmd == "cancel":
            show("Отмена", app.cancel_booking(args.id))
        elif cmd == "extend":
            show("Продление", app.extend_booking(args.id, args.to))
        elif cmd == "services":
            show("Дополнительные услуги", app.list_services())
        elif cmd == "reports":
            show("Загрузка", app.report_occupancy(args.from_date, args.to))
            show("Доходы", app.report_revenue(args.from_date, args.to))
            show("Бронирования", app.report_bookings())
            show("Популярность категорий", app.report_popularity(args.from_date, args.to))
        else:
            raise HotelError(f"Неизвестная команда: {cmd}")
    except HotelError as exc:
        print(f"ОШИБКА: {exc}")
        return 1
    return 0
