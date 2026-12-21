"""Role-based access control and staff accounts.

Four roles from the assignment, plus account management for the administrator:

* ADMIN   — everything, including room status, payments, tariffs and accounts;
* MANAGER — bookings, guests, services, invoices (view), reports;
* CLEANER — cleaning tasks and room state;
* HEAD    — reports and read-only views.

Changing the *display status* of a room (out of order / back in service) and
marking an invoice as paid are administrator operations, not manager ones.
"""

from __future__ import annotations

import re

from .errors import ConflictError, ForbiddenError, NotFoundError, ValidationError
from .models import Role
from .storage import Database, hash_password, verify_password

PERMISSIONS: dict[Role, set[str]] = {
    Role.ADMIN: {"*"},
    Role.MANAGER: {
        "room.view",
        "booking.view", "booking.create", "booking.cancel",
        "booking.extend", "booking.checkin", "booking.checkout",
        "booking.relocate",
        "guest.*",
        "service.view", "service.create",
        "billing.view", "invoice.view",
        "report.view",
        "housekeeping.view",          # read-only: what needs cleaning
    },
    Role.CLEANER: {"room.view", "housekeeping.*", "booking.view"},
    Role.HEAD: {
        "room.view", "booking.view", "report.view", "invoice.view", "billing.view",
    },
}

LOGIN_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
MIN_PASSWORD = 6


def _matches(pattern: str, action: str) -> bool:
    if pattern == "*":
        return True
    if pattern.endswith(".*"):
        return action.startswith(pattern[:-1])
    return pattern == action


def resolve_role(db: Database, actor: str | Role) -> Role:
    """Accept either a Role or a user login (looked up in the DB)."""
    if isinstance(actor, Role):
        return actor
    if isinstance(actor, str):
        with db.connection() as conn:
            row = conn.execute("SELECT role FROM users WHERE login=?", (actor,)).fetchone()
        if row is None:
            raise NotFoundError(f"Пользователь '{actor}' не найден")
        try:
            return Role(row["role"])
        except ValueError as exc:
            raise ValidationError(f"Неизвестная роль: {row['role']}") from exc
    raise ValidationError("actor должен быть Role или логином")


class Auth:
    def __init__(self, db: Database):
        self.db = db

    # -- sessions ------------------------------------------------------------
    def login(self, login: str, password: str) -> Role:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT password, role FROM users WHERE login=?", ((login or "").strip(),)
            ).fetchone()
        if row is None or not verify_password(password or "", row["password"]):
            raise ValidationError("Неверный логин или пароль")
        try:
            return Role(row["role"])
        except ValueError as exc:
            raise ValidationError(f"Неизвестная роль: {row['role']}") from exc

    def require(self, actor: str | Role, action: str) -> Role:
        role = resolve_role(self.db, actor)
        allowed = PERMISSIONS.get(role, set())
        if not any(_matches(p, action) for p in allowed):
            raise ForbiddenError(
                f"Роль {role.value} не имеет права на действие '{action}'"
            )
        return role

    def can(self, actor: str | Role, action: str) -> bool:
        try:
            self.require(actor, action)
            return True
        except ForbiddenError:
            return False

    # -- accounts ------------------------------------------------------------
    def user(self, login: str) -> dict:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT login, role, full_name, created_at FROM users WHERE login=?",
                ((login or "").strip(),),
            ).fetchone()
        if row is None:
            raise NotFoundError(f"Пользователь '{login}' не найден")
        return dict(row)

    def list_users(self) -> list[dict]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT login, role, full_name, created_at FROM users ORDER BY login"
            ).fetchall()
        return [dict(r) for r in rows]

    def register(self, login: str, password: str, role: str = "MANAGER",
                 full_name: str = "") -> dict:
        """Create a staff account; the password is stored as a salted hash."""
        login = (login or "").strip()
        if not LOGIN_RE.match(login):
            raise ValidationError(
                "Логин: 3–32 символа, латинские буквы, цифры, точка, дефис, подчёркивание"
            )
        password = password or ""
        if len(password) < MIN_PASSWORD:
            raise ValidationError(
                f"Пароль должен быть не короче {MIN_PASSWORD} символов"
            )
        try:
            role_value = Role(str(role).upper()).value
        except ValueError as exc:
            raise ValidationError(
                "Роль должна быть одной из: ADMIN, MANAGER, CLEANER, HEAD"
            ) from exc
        with self.db.write_transaction() as conn:
            exists = conn.execute(
                "SELECT 1 FROM users WHERE login=?", (login,)
            ).fetchone()
            if exists is not None:
                raise ConflictError(f"Учётная запись '{login}' уже существует")
            conn.execute(
                "INSERT INTO users(login,password,role,full_name,created_at) "
                "VALUES (?,?,?,?,datetime('now'))",
                (login, hash_password(password), role_value, (full_name or "").strip()),
            )
        return self.user(login)

    def set_role(self, login: str, role: str) -> dict:
        try:
            role_value = Role(str(role).upper()).value
        except ValueError as exc:
            raise ValidationError(
                "Роль должна быть одной из: ADMIN, MANAGER, CLEANER, HEAD"
            ) from exc
        with self.db.write_transaction() as conn:
            cur = conn.execute(
                "UPDATE users SET role=? WHERE login=?", (role_value, login)
            )
            if cur.rowcount == 0:
                raise NotFoundError(f"Пользователь '{login}' не найден")
        return self.user(login)

    # Password rotation is intentionally not exposed: accounts are created and
    # assigned roles by the administrator, passwords are set at creation time.
