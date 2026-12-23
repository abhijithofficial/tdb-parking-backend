"""SQLite connection and schema.

Each call opens its own connection and closes it in the same thread.
There is no shared connection and no process-wide lock. Transactions are
started explicitly with BEGIN IMMEDIATE, so isolation_level is autocommit.
A writer that finds the file locked waits up to BUSY_TIMEOUT_SECONDS.
"""

import sqlite3

BUSY_TIMEOUT_SECONDS = 10.0
BUSY_TIMEOUT_MILLISECONDS = 10_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS parking_windows (
    id INTEGER PRIMARY KEY,
    ground_code TEXT NOT NULL,
    service_date TEXT NOT NULL,
    start_time TEXT NOT NULL,
    capacity INTEGER NOT NULL CHECK (capacity > 0),
    sold INTEGER NOT NULL DEFAULT 0 CHECK (sold >= 0 AND sold <= capacity),
    UNIQUE (ground_code, service_date, start_time)
);

CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY,
    window_id INTEGER NOT NULL REFERENCES parking_windows (id),
    name TEXT NOT NULL,
    phone TEXT NOT NULL,
    spaces INTEGER NOT NULL CHECK (spaces > 0),
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'CANCELLED'))
);

CREATE TABLE IF NOT EXISTS booking_vehicles (
    id INTEGER PRIMARY KEY,
    booking_id INTEGER NOT NULL REFERENCES bookings (id),
    registration TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    idempotency_key TEXT PRIMARY KEY,
    request_fingerprint TEXT NOT NULL,
    response_status INTEGER NOT NULL,
    response_body TEXT NOT NULL,
    booking_id INTEGER NOT NULL REFERENCES bookings (id)
);
"""


def connect(database_path: str) -> sqlite3.Connection:
    connection = sqlite3.connect(
        database_path,
        timeout=BUSY_TIMEOUT_SECONDS,
        check_same_thread=True,
    )
    connection.row_factory = sqlite3.Row
    connection.isolation_level = None
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MILLISECONDS}")
    connection.execute("PRAGMA journal_mode = WAL")
    return connection


def initialise(database_path: str) -> None:
    connection = sqlite3.connect(database_path)
    try:
        connection.executescript(SCHEMA)
        _ensure_booking_status(connection)
        connection.execute("PRAGMA journal_mode = WAL")
    finally:
        connection.close()


def _ensure_booking_status(connection: sqlite3.Connection) -> None:
    """Add booking status without rebuilding or clearing an existing file.

    Databases created before cancellation have no status column. New rows
    and migrated rows are ACTIVE. The booking row itself is left in place.
    """
    columns = connection.execute("PRAGMA table_info(bookings)").fetchall()
    if not columns:
        return
    names = {column[1] for column in columns}
    if "status" in names:
        return
    connection.execute(
        "ALTER TABLE bookings ADD COLUMN status TEXT NOT NULL DEFAULT 'ACTIVE'"
    )
