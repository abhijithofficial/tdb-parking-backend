"""SQLite connection and schema.

Each call opens its own connection. Transactions are started explicitly
with BEGIN IMMEDIATE, so isolation_level is autocommit.
"""

import sqlite3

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
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS booking_vehicles (
    id INTEGER PRIMARY KEY,
    booking_id INTEGER NOT NULL REFERENCES bookings (id),
    registration TEXT NOT NULL
);
"""


def connect(database_path: str) -> sqlite3.Connection:
    connection = sqlite3.connect(database_path, timeout=5.0)
    connection.row_factory = sqlite3.Row
    connection.isolation_level = None
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 5000")
    connection.execute("PRAGMA journal_mode = WAL")
    return connection


def initialise(database_path: str) -> None:
    connection = sqlite3.connect(database_path)
    try:
        connection.executescript(SCHEMA)
        connection.execute("PRAGMA journal_mode = WAL")
    finally:
        connection.close()
