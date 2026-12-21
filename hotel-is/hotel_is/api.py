"""REST API (stdlib http.server) for the mobile housekeeping client.

Run: python main.py api --port 8000
Auth: POST /api/login with {"login": ..., "password": ...} returns a token;
send it in every other request as `Authorization: Bearer <token>`.
POST /api/logout invalidates the token. There is no anonymous access and no
role header trusting the client: roles come from the stored account.

HTTP status codes: 400 invalid input, 401 missing/invalid token, 403 role not
allowed, 404 unknown entity or route, 409 business conflict, 201 created.
"""

from __future__ import annotations

import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .app import HotelIS
from .errors import (
    ConflictError,
    ForbiddenError,
    HotelError,
    NotFoundError,
    ValidationError,
)
from .models import Role

STATUS = {
    ForbiddenError: 403,
    NotFoundError: 404,
    ConflictError: 409,
    ValidationError: 400,
}


class Tokens:
    """In-memory API tokens. The API server is local and single-process."""

    def __init__(self) -> None:
        self._roles: dict[str, Role] = {}
        self._lock = threading.Lock()

    def issue(self, role: Role) -> str:
        token = secrets.token_urlsafe(24)
        with self._lock:
            self._roles[token] = role
        return token

    def get(self, token: str | None) -> Role | None:
        if not token:
            return None
        with self._lock:
            return self._roles.get(token)

    def drop(self, token: str | None) -> None:
        if token:
            with self._lock:
                self._roles.pop(token, None)


def make_handler(app: HotelIS):
    tokens = Tokens()
    class Handler(BaseHTTPRequestHandler):
        server_version = "HotelIS/1.0"
        protocol_version = "HTTP/1.1"

        def _bearer(self) -> str | None:
            value = self.headers.get("Authorization", "")
            prefix = "Bearer "
            return value[len(prefix):].strip() if value.startswith(prefix) else None

        def _send(self, code: int, payload: object) -> None:
            body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _query(self) -> dict[str, str]:
            return {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}

        def _body(self) -> dict:
            length = int(self.headers.get("Content-Length", "0"))
            if not length:
                return {}
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
            except (ValueError, UnicodeDecodeError) as exc:
                raise ValidationError("Тело запроса должно быть корректным JSON") from exc
            if not isinstance(data, dict):
                raise ValidationError("Тело запроса должно быть объектом JSON")
            return data

        def _dispatch(self, method: str) -> None:
            path = urlparse(self.path).path.rstrip("/") or "/"
            q = self._query()
            try:
                if path == "/api/health":
                    return self._send(200, {"status": "ok"})
                if path == "/api/login":
                    if method != "POST":
                        return self._send(405, {"error": "Метод не поддерживается"})
                    data = self._body()
                    role = app.login(data["login"], data["password"])
                    return self._send(200, {
                        "token": tokens.issue(role), "role": role.value,
                    })
                token = self._bearer()
                role = tokens.get(token)
                if role is None:
                    return self._send(401, {
                        "error": "Требуется авторизация: POST /api/login, "
                                 "затем Authorization: Bearer <токен>"
                    })
                if path == "/api/logout":
                    if method != "POST":
                        return self._send(405, {"error": "Метод не поддерживается"})
                    tokens.drop(token)
                    return self._send(200, {"status": "ok"})
                segments = [s for s in path.split("/") if s]
                if method == "GET":
                    return self._get(path, segments, q, role)
                if method == "POST":
                    return self._post(path, segments, self._body(), role)
                return self._send(405, {"error": "Метод не поддерживается"})
            except (HotelError, KeyError, TypeError, ValueError) as exc:
                code = next(
                    (status for kind, status in STATUS.items() if isinstance(exc, kind)),
                    400,
                )
                message = f"отсутствует поле '{exc}'" if isinstance(exc, KeyError) else str(exc)
                return self._send(code, {"error": message})

        # -- GET -------------------------------------------------------------
        def _get(self, path: str, segments: list[str], q: dict, role: Role) -> None:
            if path == "/api/health":
                return self._send(200, {"status": "ok"})
            if path == "/api/rooms":
                return self._send(200, [
                    {"number": r.number, "category": r.category,
                     "capacity": r.capacity, "rate_cents": r.rate_cents,
                     "status": r.status.value}
                    for r in app.list_rooms(actor=role)
                ])
            if path == "/api/board":
                return self._send(200, app.room_board(
                    q.get("from"), q.get("to"), actor=role))
            if path == "/api/tariffs":
                return self._send(200, [
                    {"id": t.id, "name": t.name, "season_factor": str(t.season_factor),
                     "discount_percent": str(t.discount_percent),
                     "penalty_cents": t.penalty_cents}
                    for t in app.list_tariffs(actor=role)
                ])
            if path == "/api/services":
                return self._send(200, app.list_services(actor=role))
            if path == "/api/guests":
                return self._send(200, app.list_guests(actor=role))
            if path == "/api/bookings":
                return self._send(200, [
                    {"id": str(b.id), "room": b.room_number,
                     "check_in": str(b.check_in), "check_out": str(b.check_out),
                     "status": b.status.value, "guests": b.guests_count,
                     "special_requests": b.special_requests}
                    for b in app.list_bookings(status=q.get("status"), actor=role)
                ])
            if len(segments) == 3 and segments[:2] == ["api", "bookings"]:
                return self._send(200, self._booking(app.booking_details(
                    segments[2], actor=role)))
            if path == "/api/cleaning":
                return self._send(200, app.list_cleaning_tasks(
                    only_pending=q.get("pending") == "1", actor=role))
            if path == "/api/reports/occupancy":
                return self._send(200, app.report_occupancy(
                    q.get("from"), q.get("to"), actor=role))
            if path == "/api/reports/revenue":
                return self._send(200, app.report_revenue(
                    q.get("from"), q.get("to"), actor=role))
            if path == "/api/reports/popularity":
                return self._send(200, app.report_popularity(
                    q.get("from"), q.get("to"), actor=role))
            if path == "/api/reports/bookings":
                return self._send(200, app.report_bookings(actor=role))
            return self._send(404, {"error": "Маршрут не найден", "path": path})

        @staticmethod
        def _booking(data: dict) -> dict:
            booking = data["booking"]
            invoice = data["invoice"] or {}
            breakdown = data["breakdown"] or {}
            return {
                "id": booking.id, "room": booking.room_number,
                "check_in": str(booking.check_in), "check_out": str(booking.check_out),
                "guests": booking.guests_count,
                "special_requests": booking.special_requests,
                "status": booking.status.value,
                "guests_cards": data["guests"],
                "total_cents": invoice.get("total_cents"),
                "paid": bool(invoice.get("paid")),
                "breakdown": breakdown,
                "events": data["events"],
            }

        # -- POST ------------------------------------------------------------
        def _post(self, path: str, segments: list[str], data: dict, role: Role) -> None:
            if path == "/api/bookings":
                b = app.create_booking(
                    data["room_number"], data["check_in"], data["check_out"],
                    int(data["guests_count"]), data.get("special_requests", ""),
                    data.get("tariff_id"), data.get("guest_passports"), actor=role,
                )
                return self._send(201, {"id": b.id, "status": b.status.value})
            if path == "/api/guests":
                return self._send(201, app.add_guest(
                    data["passport"], data["full_name"], data.get("phone", ""),
                    actor=role))
            if path == "/api/cleaning":
                return self._send(201, app.create_cleaning_task(
                    data["room_number"], data["scheduled_for"], actor=role))
            if len(segments) == 4 and segments[:2] == ["api", "bookings"]:
                return self._booking_action(segments[2], segments[3], data, role)
            if len(segments) == 4 and segments[:2] == ["api", "cleaning"]:
                task_id = int(segments[2])
                if segments[3] == "complete":
                    return self._send(200, app.complete_cleaning(task_id, actor=role))
                if segments[3] == "delay":
                    return self._send(200, app.delay_cleaning(
                        task_id, int(data["minutes"]), actor=role))
            return self._send(404, {"error": "Маршрут не найден", "path": path})

        def _booking_action(self, booking_id: str, action: str, data: dict,
                            role: Role) -> None:
            if action == "check-in":
                b = app.check_in(booking_id, data.get("actual_date"), actor=role)
                return self._send(200, {"id": b.id, "status": b.status.value})
            if action == "check-out":
                b = app.check_out(booking_id, data.get("actual_date"), actor=role)
                return self._send(200, {"id": b.id, "status": b.status.value})
            if action == "extend":
                b = app.extend_booking(booking_id, data["new_check_out"], actor=role)
                return self._send(200, {"id": b.id, "check_out": str(b.check_out)})
            if action == "cancel":
                b = app.cancel_booking(booking_id, actor=role)
                return self._send(200, {"id": b.id, "status": b.status.value})
            if action == "relocate":
                b = app.relocate_guest(booking_id, data["new_room"], actor=role)
                return self._send(200, {"id": b.id, "room": b.room_number})
            if action == "room":
                b = app.change_booking_room(booking_id, data["new_room"], actor=role)
                return self._send(200, {"id": b.id, "room": b.room_number})
            if action == "services":
                return self._send(200, app.add_service_to_booking(
                    booking_id, int(data["service_id"]),
                    int(data.get("quantity", 1)), actor=role))
            if action == "pay":
                return self._send(200, app.pay_invoice(booking_id, actor=role))
            raise NotFoundError(f"Неизвестное действие '{action}'")

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def log_message(self, fmt, *args):
            pass

    return Handler


def serve(app: HotelIS, host: str = "127.0.0.1", port: int = 8000) -> None:
    server = ThreadingHTTPServer((host, port), make_handler(app))
    print(f"HotelIS API: http://{host}:{port}/api/health")
    print("Вход: POST /api/login {login, password} -> token; "
          "дальше Authorization: Bearer <token>")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
