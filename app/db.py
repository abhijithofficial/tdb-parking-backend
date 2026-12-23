"""SQLite connection and schema.

Each call opens its own connection and closes it in the same thread.
There is no shared connection and no process-wide lock. Transactions are
started explicitly with BEGIN IMMEDIATE, so isolation_level is autocommit.
A writer that finds the file locked waits up to BUSY_TIMEOUT_SECONDS.
"""

import json
import sqlite3
from datetime import datetime

from app.receipts import canonical_json, financial_year, format_receipt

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
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'CANCELLED')),
    receipt TEXT NOT NULL UNIQUE,
    verification_token TEXT,
    verification_token_hash TEXT
);

CREATE TABLE IF NOT EXISTS booking_vehicles (
    id INTEGER PRIMARY KEY,
    booking_id INTEGER NOT NULL REFERENCES bookings (id),
    registration TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS receipt_counters (
    ground_code TEXT NOT NULL,
    financial_year TEXT NOT NULL,
    last_value INTEGER NOT NULL CHECK (last_value >= 0),
    PRIMARY KEY (ground_code, financial_year)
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
        connection.row_factory = sqlite3.Row
        connection.executescript(SCHEMA)
        _ensure_booking_status(connection)
        _ensure_receipts(connection)
        _ensure_verification_tokens(connection)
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


def _ensure_verification_tokens(connection: sqlite3.Connection) -> None:
    """Add the QR token columns without rewriting bookings or receipts.

    Existing rows stay NULL until a confirmation PDF is downloaded. The hash
    is unique so a token maps to one booking. SQLite allows many NULLs.
    """
    columns = connection.execute("PRAGMA table_info(bookings)").fetchall()
    if not columns:
        return
    names = {column[1] for column in columns}
    if "verification_token" not in names:
        connection.execute("ALTER TABLE bookings ADD COLUMN verification_token TEXT")
    if "verification_token_hash" not in names:
        connection.execute(
            "ALTER TABLE bookings ADD COLUMN verification_token_hash TEXT"
        )
    connection.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS bookings_verification_token_hash
        ON bookings (verification_token_hash)
        """
    )
    connection.commit()


def _ensure_receipts(connection: sqlite3.Connection) -> None:
    """Add receipt numbers without deleting or renumbering existing bookings.

    A missing column is added, then bookings with no receipt are numbered in
    ``created_at``, then ``id`` order. Cancelled rows are included. Counters
    are raised to the highest number already stored and are never lowered.
    Stored creation responses gain the same receipt. A fresh file is left empty.
    """
    columns = connection.execute("PRAGMA table_info(bookings)").fetchall()
    if not columns:
        return
    names = {column[1] for column in columns}
    if "receipt" not in names:
        connection.execute("ALTER TABLE bookings ADD COLUMN receipt TEXT")

    connection.execute("BEGIN IMMEDIATE")
    try:
        _raise_counters_to_existing_receipts(connection)
        _assign_missing_receipts(connection)
        _require_every_booking_has_a_receipt(connection)
        _record_receipts_on_replay_bodies(connection)
        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS bookings_receipt_unique
            ON bookings (receipt)
            """
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def _raise_counters_to_existing_receipts(connection: sqlite3.Connection) -> None:
    rows = connection.execute(
        """
        SELECT bookings.receipt, parking_windows.ground_code
        FROM bookings
        JOIN parking_windows ON parking_windows.id = bookings.window_id
        WHERE bookings.receipt IS NOT NULL
        """
    ).fetchall()
    highest: dict[tuple[str, str], int] = {}
    for row in rows:
        ground_code, year, number = _parsed_receipt(row["receipt"], row["ground_code"])
        key = (ground_code, year)
        highest[key] = max(highest.get(key, 0), number)
    for (ground_code, year), number in highest.items():
        connection.execute(
            """
            INSERT INTO receipt_counters (ground_code, financial_year, last_value)
            VALUES (?, ?, ?)
            ON CONFLICT(ground_code, financial_year)
            DO UPDATE SET last_value = MAX(last_value, excluded.last_value)
            """,
            (ground_code, year, number),
        )


def _assign_missing_receipts(connection: sqlite3.Connection) -> None:
    rows = connection.execute(
        """
        SELECT bookings.id, bookings.created_at, parking_windows.ground_code
        FROM bookings
        JOIN parking_windows ON parking_windows.id = bookings.window_id
        WHERE bookings.receipt IS NULL
        """
    ).fetchall()
    pending = sorted(
        rows,
        key=lambda row: (datetime.fromisoformat(row["created_at"]), row["id"]),
    )
    for row in pending:
        moment = datetime.fromisoformat(row["created_at"])
        year = financial_year(moment)
        number = _next_counter(connection, row["ground_code"], year)
        receipt = format_receipt(row["ground_code"], year, number)
        connection.execute(
            "UPDATE bookings SET receipt = ? WHERE id = ? AND receipt IS NULL",
            (receipt, row["id"]),
        )


def _next_counter(connection: sqlite3.Connection, ground_code: str, year: str) -> int:
    if ground_code != ground_code.strip().upper() or not ground_code:
        raise RuntimeError("stored ground code is not canonical")
    row = connection.execute(
        """
        INSERT INTO receipt_counters (ground_code, financial_year, last_value)
        VALUES (?, ?, 1)
        ON CONFLICT(ground_code, financial_year)
        DO UPDATE SET last_value = last_value + 1
        RETURNING last_value
        """,
        (ground_code, year),
    ).fetchone()
    return int(row["last_value"])


def _require_every_booking_has_a_receipt(connection: sqlite3.Connection) -> None:
    missing = connection.execute(
        "SELECT COUNT(*) AS missing FROM bookings WHERE receipt IS NULL"
    ).fetchone()["missing"]
    if missing:
        raise RuntimeError("receipt backfill left bookings without a receipt")


def _record_receipts_on_replay_bodies(connection: sqlite3.Connection) -> None:
    rows = connection.execute(
        """
        SELECT
            idempotency_keys.idempotency_key,
            idempotency_keys.response_body,
            bookings.receipt
        FROM idempotency_keys
        JOIN bookings ON bookings.id = idempotency_keys.booking_id
        """
    ).fetchall()
    for row in rows:
        if not row["receipt"]:
            raise RuntimeError("replay row has no booking receipt")
        try:
            body = json.loads(row["response_body"])
        except json.JSONDecodeError as exc:
            raise RuntimeError("stored creation response is not JSON") from exc
        if not isinstance(body, dict):
            raise RuntimeError("stored creation response is not an object")
        if body.get("receipt") == row["receipt"]:
            continue
        body["receipt"] = row["receipt"]
        connection.execute(
            """
            UPDATE idempotency_keys
            SET response_body = ?
            WHERE idempotency_key = ?
            """,
            (canonical_json(body), row["idempotency_key"]),
        )


def _parsed_receipt(receipt: str, ground_code: str) -> tuple[str, str, int]:
    parts = receipt.split("/")
    if len(parts) != 3 or parts[0] != ground_code:
        raise RuntimeError("stored receipt does not match its ground")
    number_text = parts[2]
    if not number_text.isdigit():
        raise RuntimeError("stored receipt number is not numeric")
    return ground_code, parts[1], int(number_text)
