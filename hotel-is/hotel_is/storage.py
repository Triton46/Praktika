"""SQLite storage. Schema is created automatically on first run."""

from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS rooms (
    number      TEXT PRIMARY KEY,
    category    TEXT NOT NULL,
    capacity    INTEGER NOT NULL CHECK (capacity > 0),
    rate_cents  INTEGER NOT NULL CHECK (rate_cents >= 0),
    status      TEXT NOT NULL DEFAULT 'FREE'
);
CREATE TABLE IF NOT EXISTS tariffs (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    name             TEXT UNIQUE NOT NULL,
    season_factor    TEXT NOT NULL DEFAULT '1.00',
    discount_percent TEXT NOT NULL DEFAULT '0.00',
    penalty_cents    INTEGER NOT NULL DEFAULT 0 CHECK (penalty_cents >= 0)
);
CREATE TABLE IF NOT EXISTS extra_services (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT UNIQUE NOT NULL,
    kind       TEXT NOT NULL,
    price_cents INTEGER NOT NULL CHECK (price_cents >= 0)
);
CREATE TABLE IF NOT EXISTS guests (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    passport  TEXT UNIQUE NOT NULL,
    full_name TEXT NOT NULL,
    phone     TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS bookings (
    id              TEXT PRIMARY KEY,
    room_number     TEXT NOT NULL REFERENCES rooms(number),
    check_in        TEXT NOT NULL,
    actual_check_in TEXT,
    check_out       TEXT NOT NULL,
    guests_count    INTEGER NOT NULL CHECK (guests_count > 0),
    special_requests TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL,
    tariff_id       INTEGER NOT NULL REFERENCES tariffs(id),
    created_at      TEXT NOT NULL,
    CHECK (check_out > check_in)
);
CREATE INDEX IF NOT EXISTS idx_bookings_room_dates
    ON bookings(room_number, check_in, check_out, status);
CREATE TABLE IF NOT EXISTS booking_guests (
    booking_id TEXT NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
    guest_id   INTEGER NOT NULL REFERENCES guests(id),
    PRIMARY KEY (booking_id, guest_id)
);
CREATE TABLE IF NOT EXISTS booking_services (
    booking_id TEXT NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
    service_id INTEGER NOT NULL REFERENCES extra_services(id),
    quantity   INTEGER NOT NULL CHECK (quantity > 0),
    PRIMARY KEY (booking_id, service_id)
);
CREATE TABLE IF NOT EXISTS stay_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    booking_id TEXT NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
    event      TEXT NOT NULL,
    event_at   TEXT NOT NULL,
    note       TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS housekeeping_tasks (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    room_number   TEXT NOT NULL REFERENCES rooms(number),
    created_at    TEXT NOT NULL,
    scheduled_for TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'PENDING',
    delay_minutes INTEGER NOT NULL DEFAULT 0 CHECK (delay_minutes >= 0)
);
CREATE TABLE IF NOT EXISTS invoices (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    booking_id    TEXT NOT NULL UNIQUE REFERENCES bookings(id) ON DELETE CASCADE,
    nights        INTEGER NOT NULL,
    total_cents   INTEGER NOT NULL,
    paid          INTEGER NOT NULL DEFAULT 0,
    calculated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
    login      TEXT PRIMARY KEY,
    password   TEXT NOT NULL,
    role       TEXT NOT NULL,
    full_name  TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS audit_log (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    at       TEXT NOT NULL,
    actor    TEXT NOT NULL,
    action   TEXT NOT NULL,
    details  TEXT NOT NULL DEFAULT ''
);
"""

DEMO_USERS = (
    ("admin", "admin123", "ADMIN", "Администратор"),
    ("manager", "man123", "MANAGER", "Менеджер"),
    ("cleaner", "clean123", "CLEANER", "Служба уборки"),
    ("head", "head123", "HEAD", "Руководитель"),
)


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(8)
    digest = hashlib.sha256(f"{salt}:{password}".encode("utf-8")).hexdigest()
    return f"{salt}${digest}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt, digest = stored.split("$", 1)
    except ValueError:
        return False
    return secrets.compare_digest(
        hashlib.sha256(f"{salt}:{password}".encode("utf-8")).hexdigest(), digest
    )


class Database:
    """Thin wrapper around sqlite3; one connection per operation."""

    def __init__(self, path: str | os.PathLike[str] = "data/hotel.db"):
        self.uri = str(path).startswith("file:")
        self.path = Path(path)
        if not self.uri and self.path.parent != Path("."):
            self.path.parent.mkdir(parents=True, exist_ok=True)
        # Shared in-memory DB needs one connection kept open for its lifetime.
        self._keeper = None
        if self.uri:
            self._keeper = sqlite3.connect(
                str(path), uri=True, check_same_thread=False
            )
            self._keeper.execute("PRAGMA foreign_keys = ON")
        self.initialize()

    def _connect(self) -> sqlite3.Connection:
        conn = (
            sqlite3.connect(str(self.path), uri=True, timeout=10, check_same_thread=False)
            if self.uri
            else sqlite3.connect(str(self.path), timeout=10)
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def write_transaction(self, timeout: float = 10) -> Iterator[sqlite3.Connection]:
        """Exclusive write transaction (BEGIN IMMEDIATE).

        Read-modify-write rules ("the room is free, therefore insert a booking")
        must run inside this block: the write lock is taken before the check, so
        two simultaneous requests cannot both pass it.
        """
        conn = self._connect()
        conn.isolation_level = None
        conn.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)}")
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    def initialize(self) -> None:
        with self.connection() as conn:
            # WAL lets readers work while another operator books a room.
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)
            # Databases created by v1.0 have no account columns yet.
            columns = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
            if "full_name" not in columns:
                conn.execute("ALTER TABLE users ADD COLUMN full_name TEXT NOT NULL DEFAULT ''")
            if "created_at" not in columns:
                conn.execute("ALTER TABLE users ADD COLUMN created_at TEXT NOT NULL DEFAULT ''")
            # v1.0 databases have no real check-in date: nights were recomputed
            # from the planned date, which overcharged late arrivals.
            bookings_columns = {row[1] for row in conn.execute("PRAGMA table_info(bookings)")}
            if "actual_check_in" not in bookings_columns:
                conn.execute("ALTER TABLE bookings ADD COLUMN actual_check_in TEXT")

    def is_empty(self) -> bool:
        with self.connection() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM rooms").fetchone()
            return row["n"] == 0

    def seed(self) -> None:
        """Idempotent demo data: rooms, tariffs, services, users."""
        with self.connection() as conn:
            rooms = [
                ("101", "Standard", 2, 450000),
                ("102", "Standard", 2, 450000),
                ("201", "Comfort", 3, 700000),
                ("202", "Comfort", 3, 700000),
                ("301", "Suite", 4, 1200000),
            ]
            conn.executemany(
                "INSERT OR IGNORE INTO rooms(number,category,capacity,rate_cents,status) "
                "VALUES (?,?,?,?,'FREE')",
                rooms,
            )
            tariffs = [
                ("Базовый", "1.00", "0.00", 0),
                ("Летний", "1.20", "0.00", 0),
                ("Постоянный клиент", "1.00", "10.00", 0),
                ("Штрафной", "1.00", "0.00", 50000),
            ]
            conn.executemany(
                "INSERT OR IGNORE INTO tariffs(name,season_factor,discount_percent,penalty_cents) "
                "VALUES (?,?,?,?)",
                tariffs,
            )
            services = [
                ("Завтрак", "MEAL", 90000),
                ("Парковка", "PARKING", 50000),
                ("Прачечная", "LAUNDRY", 70000),
            ]
            conn.executemany(
                "INSERT OR IGNORE INTO extra_services(name,kind,price_cents) VALUES (?,?,?)",
                services,
            )
            conn.executemany(
                "INSERT OR IGNORE INTO users(login,password,role,full_name,created_at) "
                "VALUES (?,?,?,?,datetime('now'))",
                [(login, hash_password(pw), role, name)
                 for login, pw, role, name in DEMO_USERS],
            )
            # Databases migrated from 1.0 have accounts without a display name.
            for login, _pw, _role, name in DEMO_USERS:
                conn.execute(
                    "UPDATE users SET full_name=? "
                    "WHERE login=? AND (full_name IS NULL OR full_name='')",
                    (name, login),
                )
