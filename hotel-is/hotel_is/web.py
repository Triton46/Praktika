"""Browser interface: one HTML server for all four roles.

Run: python main.py web --port 8000  ->  http://127.0.0.1:8000/

Every page is rendered on the server from the same HotelIS facade the CLI and
REST API use, so permissions, business rules and money calculations cannot
diverge between the three entry points.
"""

from __future__ import annotations

import html
import re
import secrets
import threading
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

from .app import HotelIS
from .auth import resolve_role
from .errors import (
    ConflictError,
    ForbiddenError,
    HotelError,
    NotFoundError,
    ValidationError,
)
from .models import (
    BOOKING_STATUS_RU,
    ROOM_STATUS_RU,
    BookingStatus,
    Role,
    RoomStatus,
)

# --------------------------------------------------------------------------
# formatting helpers
# --------------------------------------------------------------------------
def esc(value: object) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def rub(cents: object) -> str:
    cents = int(cents or 0)
    sign = "−" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}{cents // 100:,}".replace(",", " ") + f",{cents % 100:02d} ₽"


def rubles_to_cents(value: str, field: str = "цена") -> int:
    text = (value or "").replace(" ", "").replace(",", ".").strip()
    try:
        amount = Decimal(text)
    except (InvalidOperation, ValueError) as exc:
        raise ValidationError(f"{field}: введите сумму, например 4500") from exc
    if not amount.is_finite() or amount < 0:
        raise ValidationError(f"{field}: сумма должна быть конечной и неотрицательной")
    cents = int((amount * 100).to_integral_value())
    if cents > 10**14:
        raise ValidationError(f"{field}: сумма слишком большая")
    return cents


def to_int(value: object, field: str, minimum: int = 0) -> int:
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{field}: нужно целое число") from exc
    if number < minimum or number > 10**12:
        raise ValidationError(f"{field}: значение должно быть от {minimum} до 10^12")
    return number


def day(value: object) -> str:
    text = str(value)
    return text[8:10] + "." + text[5:7] + "." + text[0:4] if len(text) >= 10 else text


STATUS_CLASS = {
    "FREE": "ok", "BOOKED": "info", "PREPARING": "warn", "OCCUPIED": "acc",
    "CLEANING": "warn", "UNAVAILABLE": "err",
    "CONFIRMED": "info", "CHECKED_IN": "acc", "CHECKED_OUT": "ok",
    "CANCELLED": "muted", "NEW": "info", "PENDING": "warn", "DONE": "ok",
}


def badge(code: str, text: str | None = None) -> str:
    return f"<span class='badge {STATUS_CLASS.get(code, 'muted')}'>{esc(text or code)}</span>"


def table(headers: list[str], rows: list[list[str]], empty: str = "Нет данных") -> str:
    if not rows:
        return f"<p class='empty'>{esc(empty)}</p>"
    head = "".join(f"<th>{esc(h)}</th>" for h in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows
    )
    return (
        "<div class='scroll'><table class='tbl'><thead><tr>"
        + head + "</tr></thead><tbody>" + body + "</tbody></table></div>"
    )


STYLE = """
:root{--bg:#f4f6fb;--card:#fff;--ink:#182031;--muted:#68718a;--acc:#2f6fdf;
--ok:#1a8a58;--warn:#a9700a;--err:#c0392b;--line:#e4e8f1;--soft:#eef2fa}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.55 "Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif}
a{color:var(--acc);text-decoration:none}
a:hover{text-decoration:underline}
header.top{background:#1d2a44;color:#fff;padding:12px 24px;display:flex;
flex-wrap:wrap;gap:16px;align-items:center;justify-content:space-between}
header.top .brand{font-weight:700;font-size:18px;letter-spacing:.2px}
header.top .brand small{display:block;font-weight:400;font-size:12px;color:#b9c6e2}
header.top .who{font-size:13px;color:#cfd9ee}
header.top form{margin:0}
header.top button{background:transparent;border:1px solid #6b7ea6;color:#fff;
border-radius:8px;padding:6px 12px;cursor:pointer;font-size:13px}
nav{background:#fff;border-bottom:1px solid var(--line);padding:0 24px;display:flex;
flex-wrap:wrap;gap:4px;overflow-x:auto}
nav a{padding:12px 14px;font-size:14px;color:#41506e;border-bottom:3px solid transparent;
white-space:nowrap}
nav a:hover{text-decoration:none;background:var(--soft)}
nav a.active{color:var(--acc);border-bottom-color:var(--acc);font-weight:600}
main{max-width:1180px;margin:0 auto;padding:22px 24px 60px}
h1{font-size:23px;margin:0 0 4px}
h2{font-size:17px;margin:26px 0 10px}
p.lead{margin:0 0 18px;color:var(--muted);font-size:14px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;
padding:18px;margin-bottom:18px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;
margin-bottom:18px}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px}
.kpi b{display:block;font-size:26px;line-height:1.2}
.kpi span{font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.4px}
.tbl{width:100%;border-collapse:collapse;font-size:14px}
.tbl th{text-align:left;font-weight:600;font-size:12px;text-transform:uppercase;
letter-spacing:.4px;color:var(--muted);border-bottom:1px solid var(--line);padding:8px 10px}
.tbl td{border-bottom:1px solid var(--line);padding:9px 10px;vertical-align:middle}
.tbl tr:last-child td{border-bottom:none}
.scroll{overflow-x:auto}
.badge{display:inline-block;padding:2px 9px;border-radius:999px;font-size:12px;
font-weight:600;white-space:nowrap}
.badge.ok{background:#e4f6ec;color:var(--ok)}
.badge.info{background:#e7eefc;color:#2456b0}
.badge.acc{background:#e5edff;color:var(--acc)}
.badge.warn{background:#fdf1db;color:var(--warn)}
.badge.err{background:#fdeaea;color:var(--err)}
.badge.muted{background:#eef0f5;color:#5b6478}
form.inline{display:inline;margin:0}
.row{display:flex;flex-wrap:wrap;gap:10px;align-items:flex-end}
.field{display:flex;flex-direction:column;gap:4px;min-width:140px;flex:0 1 auto}
.field label{font-size:12px;color:var(--muted);font-weight:600}
input,select,textarea{font:inherit;padding:8px 10px;border:1px solid #ccd4e4;
border-radius:8px;background:#fff;color:var(--ink);min-width:0}
input[type=number]{width:110px}
textarea{min-width:240px;resize:vertical}
button,.btn{font:inherit;font-weight:600;padding:9px 15px;border-radius:8px;
border:1px solid transparent;background:var(--acc);color:#fff;cursor:pointer}
button.ghost{background:#fff;color:var(--acc);border-color:#c3d2ee}
button.danger{background:#fff;color:var(--err);border-color:#f0c6c0}
button.small{padding:6px 10px;font-size:13px}
.flash{border-radius:10px;padding:12px 14px;margin-bottom:16px;font-size:14px}
.flash.ok{background:#e6f7ee;border:1px solid #bfe8d1;color:#14663f}
.flash.err{background:#fdeceb;border:1px solid #f5c9c4;color:#8f2b20}
.empty{color:var(--muted);font-size:14px;margin:8px 0}
.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:18px}
dl.meta{display:grid;grid-template-columns:170px 1fr;gap:6px 14px;margin:0;font-size:14px}
dl.meta dt{color:var(--muted)}
dl.meta dd{margin:0}
.login{max-width:420px;margin:60px auto}
.login h1{font-size:22px;margin-bottom:6px}
.roles{font-size:13px;color:var(--muted);margin-top:14px;line-height:1.9}
.roles code{background:var(--soft);padding:2px 6px;border-radius:5px;color:#33405c}
footer{color:var(--muted);font-size:12px;padding:20px 24px;text-align:center}
@media print{nav,header.top,form{display:none}}
"""

NAV = (
    ("/", "Панель", "room.view"),
    ("/board", "Занятость", "room.view"),
    ("/bookings", "Бронирования", "booking.view"),
    ("/guests", "Гости", "guest.view"),
    ("/services", "Услуги", "service.view"),
    ("/cleaning", "Уборка", "housekeeping.view"),
    ("/reports", "Отчёты", "report.view"),
    ("/users", "Учётные записи", "user.view"),
)

ROLE_RU = {
    Role.ADMIN: "Администратор",
    Role.MANAGER: "Менеджер",
    Role.CLEANER: "Служба уборки",
    Role.HEAD: "Руководитель",
}


class Sessions:
    """In-memory sessions: the demo server is single-process and local."""

    def __init__(self) -> None:
        self._data: dict[str, dict] = {}
        self._lock = threading.Lock()

    def create(self, login: str, role: Role) -> dict:
        token = secrets.token_urlsafe(24)
        session = {"login": login, "role": role, "csrf": secrets.token_urlsafe(24)}
        with self._lock:
            self._data[token] = session
        session["token"] = token
        return session

    def get(self, token: str | None) -> dict | None:
        if not token:
            return None
        with self._lock:
            return self._data.get(token)

    def drop(self, token: str | None) -> None:
        if not token:
            return
        with self._lock:
            self._data.pop(token, None)


# --------------------------------------------------------------------------
# pages
# --------------------------------------------------------------------------
def layout(app: HotelIS, session: dict, title: str, body: str,
           current: str = "", flash: tuple[str, str] | None = None) -> str:
    role: Role = session["role"]
    links = "".join(
        f"<a href='{href}' class='{'active' if href == current else ''}'>{esc(label)}</a>"
        for href, label, perm in NAV
        if app.auth.can(role, perm)
    )
    try:
        full_name = app.auth.user(session["login"])["full_name"]
    except HotelError:
        full_name = ""
    who = f"{full_name} · {session['login']} · {ROLE_RU[role]}" if full_name \
        else f"{session['login']} · {ROLE_RU[role]}"
    notice = flash_html(flash[1], flash[0]) if flash else ""
    # Every POST form carries the session token; adding it centrally keeps the
    # page builders from forgetting it.
    csrf_input = f"<input type='hidden' name='_csrf' value='{esc(session['csrf'])}'>"
    body = re.sub(
        r'<form method="post"([^>]*)>',
        lambda m: f'<form method="post"{m.group(1)}>{csrf_input}',
        body,
    )
    return f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)} — HotelIS</title><style>{STYLE}</style></head><body>
<header class="top"><div class="brand">HotelIS<small>информационная система гостиницы</small></div>
<div class="who">{esc(who)}
<form method="post" action="/logout" class="inline">
<input type="hidden" name="_csrf" value="{esc(session['csrf'])}">
<button type="submit">Выйти</button></form></div></header>
<nav>{links}</nav><main>{notice}{body}</main>
<footer>HotelIS 1.0 · Python standard library · SQLite</footer></body></html>"""


def flash_html(message: str, kind: str = "err") -> str:
    if not message:
        return ""
    return f"<div class='flash {esc(kind)}'>{esc(message)}</div>"


def _public_page(title: str, heading: str, lead: str, form: str,
                 footer: str = "") -> str:
    """Shared shell for the welcome, login and registration screens."""
    return f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)} — HotelIS</title><style>{STYLE}</style></head><body>
<div class="login"><div class="card"><h1>{esc(heading)}</h1>
<p class="lead">{esc(lead)}</p>{form}{footer}</div></div></body></html>"""


DEMO_ACCOUNTS = """<div class="roles">Демо-доступ:<br>
<code>admin / admin123</code> — администратор<br>
<code>manager / man123</code> — менеджер<br>
<code>cleaner / clean123</code> — служба уборки<br>
<code>head / head123</code> — руководитель</div>"""


def page_welcome() -> str:
    """First screen: choose between entering and registering."""
    form = """<a class='btn' href='/login'>Войти</a>
<p class='lead' style='margin-top:16px'>Нет учётной записи?
<a href='/register'>Зарегистрироваться</a></p>"""
    return _public_page(
        "Главная", "Информационная система гостиницы",
        "Вход для сотрудников или регистрация новой учётной записи.",
        form, DEMO_ACCOUNTS,
    )


def page_login(message: str = "", kind: str = "err", csrf: str = "") -> str:
    form = flash_html(message, kind) + f"""
<form method="post" action="/login" class="row" style="flex-direction:column;align-items:stretch">
<input type="hidden" name="_csrf" value="{esc(csrf)}">
<div class="field"><label>Логин</label>
<input name="login" autocomplete="username" required autofocus></div>
<div class="field"><label>Пароль</label>
<input name="password" type="password" autocomplete="current-password" required></div>
<button type="submit">Войти</button></form>
<p class="lead">Нет учётной записи? <a href="/register">Регистрация</a></p>"""
    return _public_page("Вход", "Вход в систему",
                        "Введите логин и пароль сотрудника.", form, DEMO_ACCOUNTS)


def page_register(message: str = "", kind: str = "err", csrf: str = "") -> str:
    form = flash_html(message, kind) + f"""
<form method="post" action="/register" class="row"
style="flex-direction:column;align-items:stretch">
<input type="hidden" name="_csrf" value="{esc(csrf)}">
<div class="field"><label>Логин</label><input name="login" required
pattern="[A-Za-z0-9_.-]{{3,32}}"
title="3–32 символа: латиница, цифры, точка, дефис, подчёркивание"
autocomplete="username"></div>
<div class="field"><label>ФИО</label><input name="full_name"></div>
<div class="field"><label>Пароль (от 6 символов)</label>
<input name="password" type="password" minlength="6"
required autocomplete="new-password"></div>
<button type="submit">Зарегистрироваться и войти</button></form>
<p class="lead">Новая учётная запись получает роль менеджера: аренда и брони.
Службу уборки, руководителя и администратора назначает администратор
в разделе «Учётные записи».</p>
<p class="lead">Уже есть учётная запись? <a href="/login">Войти</a></p>"""
    return _public_page(
        "Регистрация", "Регистрация",
        "Общая учётная запись для бронирования номеров.", form,
    )


def page_dashboard(app: HotelIS, role: Role) -> str:
    rooms = app.list_rooms(actor=role)
    today = date.today()
    counts = {status: 0 for status in RoomStatus}
    for room in rooms:
        counts[room.status] += 1
    bookings = app.list_bookings(actor=role)
    arrivals = [b for b in bookings
                if b.status in (BookingStatus.NEW, BookingStatus.CONFIRMED)
                and b.check_in <= today < b.check_out]
    departures = [b for b in bookings
                  if b.status == BookingStatus.CHECKED_IN and b.check_out <= today]
    kpis = "".join(
        f"<div class='kpi'><b>{value}</b><span>{label}</span></div>"
        for label, value in (
            ("Всего номеров", len(rooms)),
            ("Свободно", counts[RoomStatus.FREE]),
            ("Забронировано", counts[RoomStatus.BOOKED]),
            ("Подготовка", counts[RoomStatus.PREPARING]),
            ("Заселено", counts[RoomStatus.OCCUPIED]),
            ("Уборка", counts[RoomStatus.CLEANING]),
            ("Недоступно", counts[RoomStatus.UNAVAILABLE]),
        )
    )
    arrival_rows = [
        [f"<a href='/booking/{esc(b.id)}'>{esc(b.id)}</a>", esc(b.room_number),
         f"{day(b.check_in)} → {day(b.check_out)}", esc(b.guests_count),
         badge(b.status.value, BOOKING_STATUS_RU[b.status])]
        for b in arrivals
    ]
    departure_rows = [
        [f"<a href='/booking/{esc(b.id)}'>{esc(b.id)}</a>", esc(b.room_number),
         f"{day(b.check_in)} → {day(b.check_out)}", esc(b.guests_count)]
        for b in departures
    ]
    cleaning_html = ""
    if app.auth.can(role, "housekeeping.view"):
        tasks = app.list_cleaning_tasks(only_pending=True, actor=role)
        cleaning_html = (
            "<h2>Ожидают уборки</h2>"
            + table(["Задание", "Номер", "Плановая дата", "Задержка", ""],
                    [[esc(t["id"]), esc(t["room_number"]), day(t["scheduled_for"]),
                      f"{t['delay_minutes']} мин" if t["delay_minutes"] else "—",
                      "<a href='/cleaning'>к списку</a>"] for t in tasks],
                    "Заданий на уборку нет")
        )
    body = f"""<h1>Панель управления</h1>
<p class="lead">Состояние номерного фонда и работа на {day(today)}.</p>
<div class="kpis">{kpis}</div>
<div class="grid2">
<div><h2>Ожидаемые заезды</h2>{table(['Бронь', 'Номер', 'Даты', 'Гостей', 'Статус'],
                                   arrival_rows, 'Заездов на сегодня нет')}</div>
<div><h2>Выезды</h2>{table(['Бронь', 'Номер', 'Даты', 'Гостей'],
                          departure_rows, 'Выездов на сегодня нет')}</div>
</div>{cleaning_html}"""
    return body


def page_rooms(app: HotelIS, role: Role) -> str:
    rooms = app.list_rooms(actor=role)
    rows = [
        [esc(r.number), esc(r.category), esc(r.capacity), rub(r.rate_cents),
         badge(r.status.value, ROOM_STATUS_RU[r.status])]
        for r in rooms
    ]
    body = f"""<h1>Номерной фонд</h1>
<p class="lead">Категории, вместимость, базовая цена и текущее состояние номеров.</p>
<div class="card">{table(['Номер', 'Категория', 'Вместимость', 'Цена за ночь', 'Состояние'], rows)}</div>"""
    if app.auth.can(role, "room.create"):
        body += f"""<div class="card"><h2>Добавить номер</h2>
<form method="post" action="/rooms/add" class="row">
<div class="field"><label>Номер</label><input name="number" required></div>
<div class="field"><label>Категория</label><input name="category" required></div>
<div class="field"><label>Вместимость</label>
<input name="capacity" type="number" min="1" value="2" required></div>
<div class="field"><label>Цена за ночь, ₽</label>
<input name="rate" value="4500" required></div>
<button type="submit">Добавить</button></form></div>"""
    if app.auth.can(role, "room.status"):
        body += f"""<div class="card"><h2>Временно недоступный номер</h2>
<p class="lead">Администраторская операция: поломка, ремонт или сорванная
уборка. Гостей по подтверждённым броням нужно переселить или отменить бронь.</p>
<form method="post" action="/rooms/unavailable" class="row">
<div class="field"><label>Номер</label>
<select name="room">{''.join(f'<option>{esc(r.number)}</option>' for r in rooms)}</select></div>
<div class="field"><label>Причина</label><input name="reason" value=""></div>
<button type="submit" class="danger">Пометить недоступным</button></form>
<h2>Вернуть номер в работу</h2>
<form method="post" action="/rooms/resolve" class="row">
<div class="field"><label>Номер</label>
<select name="room">{''.join(f'<option>{esc(r.number)}</option>' for r in rooms)}</select></div>
<div class="field"><label>Что сделать с бронями</label>
<select name="action"><option value="relocate">переселить</option>
<option value="cancel">отменить</option></select></div>
<div class="field"><label>Новый номер (для переселения)</label>
<input name="new_room" placeholder="102"></div>
<button type="submit" class="ghost">Вернуть в работу</button></form></div>"""
    return body


def page_board(app: HotelIS, role: Role, q: dict) -> str:
    today = date.today()
    from_date = q.get("from") or today.isoformat()
    to_date = q.get("to") or (today + timedelta(days=7)).isoformat()
    board = app.room_board(from_date, to_date, actor=role)
    rows = []
    for room in board:
        bookings = "<br>".join(
            f"<a href='/booking/{esc(b['id'])}'>{esc(b['id'])}</a> "
            f"{day(b['check_in'])} – {day(b['check_out'])}"
            for b in room["bookings"]
        ) or "—"
        flags = []
        if room["needs_cleaning"]:
            flags.append(badge("CLEANING", "нужна уборка"))
        if room["cleaning_delayed"]:
            flags.append(badge("UNAVAILABLE", "уборка задержана"))
        rows.append([
            esc(room["number"]), esc(room["category"]), esc(room["capacity"]),
            badge(room["status"], room["status_ru"]), bookings,
            "<br>".join(flags) or "—",
        ])
    return f"""<h1>Занятость номеров</h1>
<p class="lead">Кто в каком номере, что готовится к заселению и где нужна уборка.</p>
<div class="card"><form method="get" action="/board" class="row">
<div class="field"><label>С</label><input type="date" name="from" value="{esc(from_date)}"></div>
<div class="field"><label>По</label><input type="date" name="to" value="{esc(to_date)}"></div>
<button type="submit">Показать</button></form></div>
<div class="card">{table(['Номер', 'Категория', 'Мест', 'Состояние',
                          'Бронирования в периоде', 'Отметки'], rows)}</div>"""


def page_bookings(app: HotelIS, role: Role, q: dict) -> str:
    status = q.get("status") or ""
    bookings = app.list_bookings(status=status or None, actor=role)
    guests = app.list_guests(actor=role) if app.auth.can(role, "guest.view") else []
    rooms = app.list_rooms(actor=role)
    tariffs = app.list_tariffs(actor=role) if app.auth.can(role, "billing.view") else []

    filters = "".join(
        f"<option value='{s.value}' {'selected' if status == s.value else ''}>"
        f"{esc(BOOKING_STATUS_RU[s])}</option>"
        for s in BookingStatus
    )
    rows = [
        [f"<a href='/booking/{esc(b.id)}'>{esc(b.id)}</a>", esc(b.room_number),
         f"{day(b.check_in)} → {day(b.check_out)}", esc(b.guests_count),
         esc(b.special_requests or "—"),
         badge(b.status.value, BOOKING_STATUS_RU[b.status])]
        for b in bookings
    ]
    body = f"""<h1>Бронирования</h1>
<p class="lead">Все брони с фильтром по статусу. Карточка брони открывается по номеру.</p>
<div class="card"><form method="get" action="/bookings" class="row">
<div class="field"><label>Статус</label>
<select name="status"><option value="">все</option>{filters}</select></div>
<button type="submit">Фильтр</button></form></div>
<div class="card">{table(['Бронь', 'Номер', 'Даты', 'Гостей', 'Пожелания', 'Статус'],
                         rows, 'Бронирований нет')}</div>"""
    if app.auth.can(role, "booking.create"):
        today = date.today()
        room_options = "".join(
            f"<option value='{esc(r.number)}'>{esc(r.number)} · {esc(r.category)} · "
            f"до {r.capacity} гост. · {rub(r.rate_cents)}</option>"
            for r in rooms if r.status != RoomStatus.UNAVAILABLE
        )
        tariff_options = "".join(
            f"<option value='{t.id}'>{esc(t.name)} · сезон {esc(t.season_factor)} · "
            f"скидка {esc(t.discount_percent)}%</option>"
            for t in tariffs
        )
        guest_options = "".join(
            f"<option value='{esc(g['passport'])}'>{esc(g['full_name'])} "
            f"({esc(g['passport'])})</option>" for g in guests
        )
        body += f"""<div class="card"><h2>Новая бронь</h2>
<form method="post" action="/bookings/create" class="row">
<div class="field"><label>Номер</label><select name="room" required>{room_options}</select></div>
<div class="field"><label>Заселение</label><input type="date" name="check_in"
value="{(today + timedelta(days=1)).isoformat()}" required></div>
<div class="field"><label>Выселение</label><input type="date" name="check_out"
value="{(today + timedelta(days=3)).isoformat()}" required></div>
<div class="field"><label>Гостей</label><input type="number" name="guests" min="1" value="1" required></div>
<div class="field"><label>Тариф</label><select name="tariff_id">{tariff_options}</select></div>
<div class="field"><label>Гость</label><select name="passport">
<option value="">без привязки</option>{guest_options}</select></div>
<div class="field"><label>Особые пожелания</label><textarea name="wishes" rows="2"></textarea></div>
<button type="submit">Забронировать</button></form>
<p class="empty">Свободные номера на выбранные даты проверяются при сохранении;
пересечение бронирований будет отклонено.</p></div>"""
    return body


def page_booking(app: HotelIS, role: Role, booking_id: str) -> str:
    data = app.booking_details(booking_id, actor=role)
    b = data["booking"]
    info = f"""<dl class="meta">
<dt>Статус</dt><dd>{badge(b.status.value, BOOKING_STATUS_RU[b.status])}</dd>
<dt>Номер</dt><dd>{esc(b.room_number)}</dd>
<dt>Даты</dt><dd>{day(b.check_in)} → {day(b.check_out)}</dd>
<dt>Ночей в брони</dt><dd>{(b.check_out - b.check_in).days}</dd>
<dt>Гостей</dt><dd>{esc(b.guests_count)}</dd>
<dt>Особые пожелания</dt><dd>{esc(b.special_requests or '—')}</dd>
<dt>Тариф</dt><dd>{esc(data['breakdown']['tariff']) if data['breakdown'] else '—'}</dd>
<dt>Создана</dt><dd>{esc(b.created_at)}</dd></dl>"""
    guests = "".join(
        f"<li>{esc(g['full_name'])} · паспорт {esc(g['passport'])} · "
        f"<a href='/guest/{esc(g['passport'])}'>история</a></li>"
        for g in data["guests"]
    ) or "<li>Гости не привязаны</li>"

    invoice_html = ""
    if data["breakdown"]:
        k = data["breakdown"]
        invoice_html = table(
            ["Составляющая", "Значение"],
            [
                ["Базовая цена за ночь", rub(k["rate_cents"])],
                ["Сезонный коэффициент", esc(k["season_factor"])],
                ["Ночей", esc(k["nights"])],
                ["Проживание с сезоном", rub(k["base_cents"])],
                [f"Скидка {esc(k['discount_percent'])} %", "− " + rub(k["discount_cents"])],
                ["Дополнительные услуги", rub(k["services_cents"])],
                ["Штраф по тарифу", rub(k["penalty_cents"])],
                ["<b>Итого</b>", f"<b>{rub(k['total_cents'])}</b>"],
            ],
        )
    if data["invoice"]:
        paid = "оплачен" if data["invoice"]["paid"] else "не оплачен"
        invoice_html += f"<p class='empty'>Счёт: {esc(paid)}</p>"
        if app.auth.can(role, "invoice.pay") and not data["invoice"]["paid"]:
            invoice_html += f"""<form method="post" action="/booking/{esc(b.id)}/pay" class="inline">
<button type="submit" class="ghost">Отметить оплату</button></form>"""

    actions = []
    if b.status == BookingStatus.CONFIRMED and app.auth.can(role, "booking.checkin"):
        actions.append(f"""<form method="post" action="/booking/{esc(b.id)}/checkin" class="row">
<div class="field"><label>Фактическое заселение</label>
<input type="date" name="date" value="{max(date.today(), b.check_in).isoformat()}"></div>
<button type="submit">Заселить</button></form>""")
    if b.status == BookingStatus.CHECKED_IN and app.auth.can(role, "booking.checkout"):
        actions.append(f"""<form method="post" action="/booking/{esc(b.id)}/checkout" class="row">
<div class="field"><label>Фактическое выселение</label>
<input type="date" name="date" value="{max(date.today(), b.check_in).isoformat()}"></div>
<button type="submit">Выселить</button></form>""")
    if b.status in (BookingStatus.NEW, BookingStatus.CONFIRMED,
                    BookingStatus.CHECKED_IN) and app.auth.can(role, "booking.extend"):
        actions.append(f"""<form method="post" action="/booking/{esc(b.id)}/extend" class="row">
<div class="field"><label>Продлить до</label>
<input type="date" name="new_check_out"
value="{(b.check_out + timedelta(days=1)).isoformat()}"></div>
<button type="submit" class="ghost">Продлить</button></form>""")
    if b.status in (BookingStatus.NEW, BookingStatus.CONFIRMED,
                    BookingStatus.CHECKED_IN) and app.auth.can(role, "booking.relocate"):
        rooms = [r for r in app.list_rooms(actor=role)
                 if r.number != b.room_number and r.status != RoomStatus.UNAVAILABLE]
        actions.append(f"""<form method="post" action="/booking/{esc(b.id)}/room" class="row">
<div class="field"><label>Перевести в номер</label>
<select name="new_room">{''.join(f'<option>{esc(r.number)}</option>' for r in rooms)}</select></div>
<button type="submit" class="ghost">Сменить номер</button></form>""")
    if b.status in (BookingStatus.NEW, BookingStatus.CONFIRMED) and app.auth.can(role, "booking.cancel"):
        actions.append(f"""<form method="post" action="/booking/{esc(b.id)}/cancel" class="inline">
<button type="submit" class="danger">Отменить бронь</button></form>""")

    services_html = ""
    if app.auth.can(role, "service.view") and b.status in (
        BookingStatus.NEW, BookingStatus.CONFIRMED, BookingStatus.CHECKED_IN
    ):
        services = app.list_services(actor=role)
        services_html = f"""<div class="card"><h2>Дополнительные услуги</h2>
<form method="post" action="/booking/{esc(b.id)}/service" class="row">
<div class="field"><label>Услуга</label><select name="service_id">
{''.join(f"<option value='{s['id']}'>{esc(s['name'])} · {rub(s['price_cents'])}</option>" for s in services)}
</select></div>
<div class="field"><label>Количество</label>
<input type="number" name="quantity" min="1" value="1"></div>
<button type="submit">Добавить</button></form>
<p class="empty">Добавленные услуги: {', '.join(f'#{i}' for i in b.service_ids) or 'нет'}</p></div>"""

    events = table(
        ["Событие", "Когда", "Примечание"],
        [[esc(e["event"]), esc(e["event_at"]), esc(e["note"] or "—")] for e in data["events"]],
        "Событий нет",
    )
    body = f"""<h1>Бронь {esc(b.id)}</h1>
<p class="lead"><a href="/bookings">← к списку броней</a></p>
<div class="grid2"><div class="card">{info}
<h2>Гости</h2><ul>{guests}</ul></div>
<div class="card"><h2>Расчёт стоимости</h2>{invoice_html}</div></div>
<div class="card"><h2>Операции</h2>{''.join(actions) or '<p class="empty">Для этой роли операций нет</p>'}</div>
{services_html}
<div class="card"><h2>История брони</h2>{events}</div>"""
    return body


def page_guests(app: HotelIS, role: Role) -> str:
    guests = app.list_guests(actor=role)
    rows = [
        [f"<a href='/guest/{esc(g['passport'])}'>{esc(g['full_name'])}</a>",
         esc(g["passport"]), esc(g["phone"] or "—")]
        for g in guests
    ]
    body = f"""<h1>Гости</h1>
<p class="lead">Регистрация гостей и история проживания.</p>
<div class="card">{table(['ФИО', 'Паспорт', 'Телефон'], rows, 'Гостей пока нет')}</div>"""
    if app.auth.can(role, "guest.create"):
        body += """<div class="card"><h2>Зарегистрировать гостя</h2>
<form method="post" action="/guests/add" class="row">
<div class="field"><label>ФИО</label><input name="full_name" required></div>
<div class="field"><label>Паспорт</label><input name="passport" required></div>
<div class="field"><label>Телефон</label><input name="phone"></div>
<button type="submit">Зарегистрировать</button></form></div>"""
    return body


def page_guest(app: HotelIS, role: Role, passport: str) -> str:
    # Check rights before looking the passport up: otherwise 403/404 leaks
    # whether a passport exists to a role that may not view guests.
    history = app.guest_history(passport, actor=role)
    guest = app.guests.get(passport)
    rows = [
        [f"<a href='/booking/{esc(h['id'])}'>{esc(h['id'])}</a>", esc(h["room"]),
         f"{day(h['check_in'])} → {day(h['check_out'])}",
         badge(h["status"], BOOKING_STATUS_RU.get(BookingStatus(h["status"]), "—")),
         esc(h["special_requests"] or "—")]
        for h in history
    ]
    return f"""<h1>{esc(guest['full_name'])}</h1>
<p class="lead"><a href="/guests">← к списку гостей</a></p>
<div class="card"><dl class="meta">
<dt>Паспорт</dt><dd>{esc(guest['passport'])}</dd>
<dt>Телефон</dt><dd>{esc(guest['phone'] or '—')}</dd>
<dt>Проживаний</dt><dd>{len(history)}</dd></dl></div>
<div class="card"><h2>История проживания</h2>
{table(['Бронь', 'Номер', 'Даты', 'Статус', 'Пожелания'], rows, 'Истории нет')}</div>"""


def page_services(app: HotelIS, role: Role) -> str:
    services = app.list_services(actor=role)
    rows = [[esc(s["id"]), esc(s["name"]), esc(s["kind"]), rub(s["price_cents"])]
            for s in services]
    body = f"""<h1>Дополнительные услуги</h1>
<p class="lead">Питание, парковка, прачечная. Услуга добавляется в карточке брони.</p>
<div class="card">{table(['Код', 'Название', 'Тип', 'Цена'], rows)}</div>"""
    if app.auth.can(role, "service.create"):
        body += """<div class="card"><h2>Добавить услугу в каталог</h2>
<form method="post" action="/services/add" class="row">
<div class="field"><label>Название</label><input name="name" required></div>
<div class="field"><label>Тип</label><select name="kind">
<option value="MEAL">Питание</option><option value="PARKING">Парковка</option>
<option value="LAUNDRY">Прачечная</option></select></div>
<div class="field"><label>Цена, ₽</label><input name="price" value="500" required></div>
<button type="submit">Добавить</button></form></div>"""
    return body


def page_cleaning(app: HotelIS, role: Role) -> str:
    tasks = app.list_cleaning_tasks(actor=role)
    rooms = app.list_rooms(actor=role)
    rows = []
    for t in tasks:
        room = next((r for r in rooms if r.number == t["room_number"]), None)
        state = badge(room.status.value, ROOM_STATUS_RU[room.status]) if room else "—"
        actions = "—"
        if t["status"] == "PENDING":
            if app.auth.can(role, "housekeeping.update"):
                actions = f"""<form method="post" action="/cleaning/{t['id']}/complete"
class="inline"><button type="submit" class="small">Завершить</button></form>
<form method="post" action="/cleaning/{t['id']}/delay" class="inline">
<input name="minutes" type="number" min="1" value="30" style="width:82px">
<button type="submit" class="small ghost">Задержка</button></form>"""
        rows.append([
            esc(t["id"]), esc(t["room_number"]), day(t["scheduled_for"]),
            badge(t["status"], "Ожидает" if t["status"] == "PENDING" else "Выполнено"),
            esc(t["delay_minutes"] or "—"), state, actions,
        ])
    body = f"""<h1>Служба уборки</h1>
<p class="lead">Задания после выселения и при переселении; задержка делает номер
недоступным до завершения уборки.</p>
<div class="card">{table(['№', 'Номер', 'План', 'Задание', 'Задержка, мин',
                          'Состояние номера', 'Действия'], rows, 'Заданий нет')}</div>"""
    if app.auth.can(role, "housekeeping.create"):
        body += f"""<div class="card"><h2>Внеплановое задание</h2>
<form method="post" action="/cleaning/create" class="row">
<div class="field"><label>Номер</label>
<select name="room">{''.join(f'<option>{esc(r.number)}</option>' for r in rooms)}</select></div>
<div class="field"><label>Дата</label>
<input type="date" name="date" value="{date.today().isoformat()}"></div>
<button type="submit">Создать задание</button></form></div>"""
    return body


def page_users(app: HotelIS, role: Role) -> str:
    users = app.list_users(actor=role)
    rows = [
        [esc(u["login"]), esc(u["full_name"] or "—"),
         badge(u["role"], ROLE_RU.get(Role(u["role"]), u["role"])),
         esc(u["created_at"] or "—")]
        for u in users
    ]
    options = "".join(
        f"<option value='{r.value}'>{esc(ROLE_RU[r])}</option>"
        for r in (Role.MANAGER, Role.CLEANER, Role.HEAD, Role.ADMIN)
    )
    return f"""<h1>Учётные записи</h1>
<p class="lead">Сотрудники гостиницы. Новая запись сразу сохраняется в базе
(таблица users), пароль хранится как соль + SHA-256.</p>
<div class="card">{table(['Логин', 'ФИО', 'Роль', 'Создана'], rows)}</div>
<div class="card"><h2>Создать учётную запись</h2>
<form method="post" action="/users/add" class="row">
<div class="field"><label>Логин</label><input name="login" required
pattern="[A-Za-z0-9_.-]{{3,32}}" title="3-32 символа: латиница, цифры, . - _"></div>
<div class="field"><label>ФИО</label><input name="full_name"></div>
<div class="field"><label>Пароль (от 6 символов)</label>
<input name="password" type="password" minlength="6" required></div>
<div class="field"><label>Роль</label><select name="role">{options}</select></div>
<button type="submit">Создать</button></form>
<p class="empty">Самостоятельно можно получить только менеджера или службу
уборки. Руководителя и администратора назначает администратор здесь.</p></div>"""


def page_reports(app: HotelIS, role: Role, q: dict) -> str:
    today = date.today()
    from_date = q.get("from") or (today - timedelta(days=30)).isoformat()
    to_date = q.get("to") or (today + timedelta(days=30)).isoformat()
    occupancy = app.report_occupancy(from_date, to_date, actor=role)
    revenue = app.report_revenue(from_date, to_date, actor=role)
    statuses = app.report_bookings(actor=role)
    popularity = app.report_popularity(from_date, to_date, actor=role)

    occ_rows = [
        [esc(r["room"]), esc(r["category"]), esc(r["busy_days"]),
         esc(r["total_days"]), f"{r['occupancy_percent']} %"]
        for r in occupancy["rooms"]
    ]
    rev_rows = [
        [f"<a href='/booking/{esc(i['id'])}'>{esc(i['id'])}</a>",
         esc(i["room_number"]), day(i["check_in"]), rub(i["total_cents"]),
         "да" if i["paid"] else "нет"]
        for i in revenue["items"]
    ]
    status_rows = [
        [badge(code, BOOKING_STATUS_RU.get(BookingStatus(code), BookingStatus.NEW)),
         esc(count)]
        for code, count in statuses.items()
    ]
    pop_rows = [[esc(c["category"]), esc(c["bookings"]), esc(c["nights"])]
                for c in popularity["categories"]]
    return f"""<h1>Отчёты</h1>
<p class="lead">Загрузка, доходы, бронирования и популярность категорий за период.</p>
<div class="card"><form method="get" action="/reports" class="row">
<div class="field"><label>С</label><input type="date" name="from" value="{esc(from_date)}"></div>
<div class="field"><label>По</label><input type="date" name="to" value="{esc(to_date)}"></div>
<button type="submit">Построить</button></form></div>
<div class="kpis">
<div class="kpi"><b>{occupancy['hotel_occupancy_percent']} %</b><span>Загрузка гостиницы</span></div>
<div class="kpi"><b>{rub(revenue['total_cents'])}</b><span>Доход за период</span></div>
<div class="kpi"><b>{rub(revenue['paid_cents'])}</b><span>Оплачено</span></div>
<div class="kpi"><b>{revenue['bookings']}</b><span>Броней с заездом</span></div>
</div>
<div class="grid2">
<div class="card"><h2>Загрузка по номерам</h2>
{table(['Номер', 'Категория', 'Занято дней', 'Дней в периоде', 'Загрузка'], occ_rows)}</div>
<div class="card"><h2>Бронирования по статусам</h2>{table(['Статус', 'Количество'], status_rows)}</div>
</div>
<div class="card"><h2>Доходы</h2>
{table(['Бронь', 'Номер', 'Заезд', 'Сумма', 'Оплачено'], rev_rows, 'Доходов нет')}</div>
<div class="card"><h2>Популярность категорий</h2>
{table(['Категория', 'Броней', 'Ночей'], pop_rows)}</div>"""


# --------------------------------------------------------------------------
# HTTP handler
# --------------------------------------------------------------------------
class WebApp:
    def __init__(self, app: HotelIS):
        self.app = app
        self.sessions = Sessions()


def make_web_handler(app: HotelIS, sessions: Sessions):
    # Public login/registration have no session yet; protect them with a
    # cookie-bound token stored server-side until the form is submitted.
    public_tokens: dict[str, str] = {}

    def public_csrf(cookie: str | None) -> tuple[str, str]:
        token = public_tokens.get(cookie) if cookie else None
        if not token or not cookie:
            cookie = secrets.token_urlsafe(24)
            token = secrets.token_urlsafe(24)
            public_tokens[cookie] = token
        return cookie, token

    class Handler(BaseHTTPRequestHandler):
        server_version = "HotelIS-Web/1.0"
        protocol_version = "HTTP/1.1"

        # -- plumbing --------------------------------------------------------
        def log_message(self, fmt, *args):
            pass

        def _cookie(self, name: str) -> str | None:
            for part in self.headers.get("Cookie", "").split(";"):
                key, _, value = part.strip().partition("=")
                if key == name:
                    return value
            return None

        def _session(self) -> dict | None:
            session = sessions.get(self._cookie("sid"))
            if not session:
                return None
            # Roles can be changed by an administrator while someone is logged
            # in: always read the current role instead of keeping a stale copy.
            try:
                session["role"] = resolve_role(app.db, session["login"])
            except HotelError:
                sessions.drop(self._cookie("sid"))
                return None
            return session

        def _query(self) -> dict[str, str]:
            return {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}

        def _form(self) -> dict[str, str]:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            try:
                raw = body.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ValidationError(
                    "Форма отправлена в неизвестной кодировке — ожидается UTF-8"
                ) from exc
            return {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}

        def _send_html(self, body: str, code: int = 200,
                       cookie: str | None = None) -> None:
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.end_headers()
            self.wfile.write(data)

        def _redirect(self, location: str, cookie: str | None = None) -> None:
            self.send_response(303)
            self.send_header("Location", location)
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _done(self, path: str, message: str, kind: str = "ok") -> None:
            sep = "&" if "?" in path else "?"
            self._redirect(path + sep + urlencode({"msg": message, "kind": kind}))

        def _flash(self, q: dict) -> tuple[str, str]:
            return q.get("kind", "ok"), q.get("msg", "")

        def _render(self, session: dict, title: str, body: str,
                    current: str = "", q: dict | None = None) -> None:
            self._send_html(layout(app, session, title, body, current, self._flash(q or {})))

        def _error(self, session: dict | None, exc: Exception) -> None:
            text = str(exc) or exc.__class__.__name__
            if isinstance(exc, ForbiddenError):
                code = 403
            elif isinstance(exc, NotFoundError):
                code = 404
            elif isinstance(exc, ConflictError):
                code = 409
            elif isinstance(exc, ValidationError):
                code = 400
            else:
                code = 500
            if session is None:
                if isinstance(exc, ValidationError):
                    return self._send_html(page_login(text, "err"), 400)
                return self._send_html(page_login("Требуется вход", "err"), 401)
            body = f"""<h1>Не удалось выполнить действие</h1>
<div class="card"><div class="flash err">{esc(text)}</div>
<p><a href="/">На панель управления</a></p></div>"""
            self._send_html(layout(app, session, "Ошибка", body), code)

        # -- GET -------------------------------------------------------------
        def do_GET(self):
            path = urlparse(self.path).path.rstrip("/") or "/"
            q = self._query()
            if path == "/favicon.ico":
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            session = self._session()
            if path in ("/login", "/register"):
                if session:
                    return self._redirect("/")
                kind, message = self._flash(q)
                cookie, csrf = public_csrf(self._cookie("pcsrf"))
                page = page_login if path == "/login" else page_register
                return self._send_html(
                    page(message, kind, csrf),
                    cookie=f"pcsrf={cookie}; Path=/; HttpOnly; SameSite=Lax; Max-Age=43200",
                )
            if path == "/" and session is None:
                return self._send_html(page_welcome())
            if session is None:
                return self._redirect("/")
            try:
                return self._route_get(path, q, session)
            except ValueError as exc:
                # parse_date() raises ValueError for a bad ?from=/?to= query.
                return self._error(session, ValidationError(str(exc)))
            except HotelError as exc:
                return self._error(session, exc)
            except Exception as exc:  # pragma: no cover - safety net for the demo
                return self._error(session, exc)

        def _route_get(self, path: str, q: dict, session: dict) -> None:
            role: Role = session["role"]
            parts = [p for p in path.split("/") if p]
            if path == "/":
                return self._render(session, "Панель", page_dashboard(app, role),
                                    "/", q)
            if path == "/rooms":
                return self._render(session, "Номерной фонд", page_rooms(app, role),
                                    "/rooms", q)
            if path == "/board":
                return self._render(session, "Занятость", page_board(app, role, q),
                                    "/board", q)
            if path == "/bookings":
                return self._render(session, "Бронирования",
                                    page_bookings(app, role, q), "/bookings", q)
            if len(parts) == 2 and parts[0] == "booking":
                return self._render(session, f"Бронь {parts[1]}",
                                    page_booking(app, role, parts[1]), "/bookings", q)
            if path == "/guests":
                return self._render(session, "Гости", page_guests(app, role),
                                    "/guests", q)
            if len(parts) == 2 and parts[0] == "guest":
                return self._render(session, "Гость",
                                    page_guest(app, role, parts[1]), "/guests", q)
            if path == "/services":
                return self._render(session, "Услуги", page_services(app, role),
                                    "/services", q)
            if path == "/cleaning":
                return self._render(session, "Уборка", page_cleaning(app, role),
                                    "/cleaning", q)
            if path == "/reports":
                return self._render(session, "Отчёты", page_reports(app, role, q),
                                    "/reports", q)
            if path == "/users":
                return self._render(session, "Учётные записи", page_users(app, role),
                                    "/users", q)
            self._send_html(layout(app, session, "Страница не найдена", "<h1>404</h1>"
                                   "<p class='lead'>Такой страницы нет.</p>"), 404)

        # -- POST ------------------------------------------------------------
        def do_POST(self):
            path = urlparse(self.path).path.rstrip("/") or "/"
            try:
                form = self._form()
            except HotelError as exc:
                return self._error(self._session(), exc)
            if path in ("/login", "/register"):
                pcsrf = self._cookie("pcsrf")
                if not pcsrf or form.get("_csrf") != public_tokens.get(pcsrf):
                    cookie, csrf = public_csrf(None)
                    page = page_login if path == "/login" else page_register
                    return self._send_html(
                        page("Форма устарела. Обновите страницу.", "err", csrf),
                        400,
                        cookie=f"pcsrf={cookie}; Path=/; HttpOnly; SameSite=Lax; Max-Age=43200",
                    )
                public_tokens.pop(pcsrf, None)
                return self._login(form) if path == "/login" else self._signup(form)
            session = self._session()
            if session is None:
                return self._redirect("/")
            if form.get("_csrf") != session["csrf"]:
                return self._send_html(
                    layout(app, session, "Ошибка",
                           "<div class='flash err'>Форма устарела. Обновите страницу.</div>"),
                    400,
                )
            try:
                return self._route_post(path, form, session)
            except HotelError as exc:
                return self._error(session, exc)
            except Exception as exc:  # pragma: no cover
                return self._error(session, exc)

        def _start_session(self, login: str, role: Role) -> None:
            session = sessions.create(login, role)
            cookie = (
                f"sid={session['token']}; Path=/; HttpOnly; SameSite=Lax; Max-Age=43200"
            )
            self._redirect("/", cookie)

        def _login(self, form: dict) -> None:
            login = form.get("login", "")
            try:
                role = app.login(login, form.get("password", ""))
            except HotelError as exc:
                return self._send_html(page_login(str(exc)), 401)
            self._start_session(login, role)

        def _signup(self, form: dict) -> None:
            """Public registration: always a general manager account."""
            try:
                account = app.sign_up(
                    form.get("login", ""), form.get("password", ""),
                    form.get("full_name", ""),
                )
            except HotelError as exc:
                return self._send_html(page_register(str(exc), "err"), 400)
            self._start_session(account["login"], Role(account["role"]))

        def _route_post(self, path: str, form: dict, session: dict) -> None:
            role: Role = session["role"]
            parts = [p for p in path.split("/") if p]
            if path == "/logout":
                sessions.drop(session.get("token"))
                return self._redirect(
                    "/login", "sid=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
                )
            if path == "/rooms/add":
                app.add_room(
                    form.get("number", ""), form.get("category", ""),
                    to_int(form.get("capacity"), "вместимость", 1),
                    rubles_to_cents(form.get("rate", ""), "цена за ночь"),
                    actor=role,
                )
                return self._done("/rooms", "Номер добавлен")
            if path == "/rooms/unavailable":
                result = app.set_room_unavailable(
                    form.get("room", ""), form.get("reason", ""), actor=role)
                note = (f", затронуто броней: {len(result['affected_bookings'])}"
                        if result["affected_bookings"] else "")
                return self._done("/rooms", "Номер помечен недоступным" + note)
            if path == "/rooms/resolve":
                new_room = (form.get("new_room") or "").strip() or None
                result = app.resolve_unavailable(
                    form.get("room", ""), form.get("action", "relocate"), new_room,
                    actor=role,
                )
                return self._done(
                    "/rooms",
                    f"Номер в работе, броней обработано: {len(result['resolved'])}",
                )
            if path == "/bookings/create":
                passport = (form.get("passport") or "").strip()
                booking = app.create_booking(
                    form.get("room", ""), form.get("check_in", ""),
                    form.get("check_out", ""),
                    to_int(form.get("guests"), "количество гостей", 1),
                    form.get("wishes", ""),
                    to_int(form["tariff_id"], "тариф", 1)
                    if form.get("tariff_id") else None,
                    [passport] if passport else None, actor=role,
                )
                return self._done(f"/booking/{booking.id}", "Бронь создана")
            if path == "/guests/add":
                guest = app.add_guest(
                    form.get("passport", ""), form.get("full_name", ""),
                    form.get("phone", ""), actor=role)
                return self._done(f"/guest/{guest['passport']}", "Гость зарегистрирован")
            if path == "/services/add":
                app.add_service_catalog(
                    form.get("name", ""), form.get("kind", "MEAL"),
                    rubles_to_cents(form.get("price", ""), "цена услуги"),
                    actor=role,
                )
                return self._done("/services", "Услуга добавлена")
            if path == "/users/add":
                account = app.register_user(
                    form.get("login", ""), form.get("password", ""),
                    form.get("role", Role.MANAGER.value),
                    form.get("full_name", ""), actor=role,
                )
                return self._done("/users",
                                   f"Учётная запись '{account['login']}' создана")
            if path == "/cleaning/create":
                task = app.create_cleaning_task(
                    form.get("room", ""), form.get("date", ""), actor=role)
                return self._done("/cleaning", f"Задание №{task['id']} создано")
            if len(parts) == 3 and parts[0] == "booking":
                return self._booking_action(parts[1], parts[2], form, role)
            if len(parts) == 3 and parts[0] == "cleaning":
                task_id, action = parts[1], parts[2]
                if action == "complete":
                    app.complete_cleaning(to_int(task_id, "задание", 1), actor=role)
                    return self._done("/cleaning", "Уборка завершена")
                if action == "delay":
                    app.delay_cleaning(
                        to_int(task_id, "задание", 1),
                        to_int(form.get("minutes"), "задержка, минут", 1),
                        actor=role,
                    )
                    return self._done("/cleaning", "Задержка уборки зафиксирована",
                                      "err")
                raise NotFoundError(f"Неизвестное действие '{action}'")
            raise NotFoundError("Страница не найдена")

        def _booking_action(self, booking_id: str, action: str, form: dict,
                            role: Role) -> None:
            if action == "checkin":
                app.check_in(booking_id, form.get("date") or None, actor=role)
                return self._done(f"/booking/{booking_id}", "Заселение оформлено")
            if action == "checkout":
                app.check_out(booking_id, form.get("date") or None, actor=role)
                return self._done(f"/booking/{booking_id}", "Выселение оформлено")
            if action == "cancel":
                app.cancel_booking(booking_id, actor=role)
                return self._done(f"/booking/{booking_id}", "Бронь отменена")
            if action == "extend":
                app.extend_booking(booking_id, form.get("new_check_out", ""), actor=role)
                return self._done(f"/booking/{booking_id}", "Проживание продлено")
            if action == "room":
                booking = app.get_booking(booking_id, actor=role)
                if booking.status == BookingStatus.CHECKED_IN:
                    app.relocate_guest(booking_id, form.get("new_room", ""), actor=role)
                    return self._done(f"/booking/{booking_id}", "Гость переселен")
                app.change_booking_room(booking_id, form.get("new_room", ""), actor=role)
                return self._done(f"/booking/{booking_id}", "Номер в брони изменён")
            if action == "service":
                app.add_service_to_booking(
                    booking_id, to_int(form.get("service_id"), "услуга", 1),
                    to_int(form.get("quantity"), "количество", 1), actor=role)
                return self._done(f"/booking/{booking_id}", "Услуга добавлена в бронь")
            if action == "pay":
                app.pay_invoice(booking_id, actor=role)
                return self._done(f"/booking/{booking_id}", "Оплата отмечена")
            raise NotFoundError(f"Неизвестное действие '{action}'")

    return Handler


def serve_web(app: HotelIS, host: str = "127.0.0.1", port: int = 8000) -> None:
    server = ThreadingHTTPServer((host, port), make_web_handler(app, Sessions()))
    print(f"HotelIS: http://{host}:{port}/")
    print("Демо-доступ: admin/admin123, manager/man123, cleaner/clean123, head/head123")
    print("Остановка: Ctrl+C")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nСервер остановлен")
    finally:
        server.server_close()
