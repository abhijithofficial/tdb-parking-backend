"""Window and booking commands."""

import hashlib
import json
import sqlite3
from datetime import datetime
from typing import NamedTuple
from zoneinfo import ZoneInfo

from app.db import connect
from app.errors import ApiError
from app.schemas import BookingCreate, BookingResponse, WindowCreate, WindowResponse

KOLKATA = ZoneInfo("Asia/Kolkata")


class StoredHttpResponse(NamedTuple):
    status_code: int
    body: str


def request_fingerprint(window_id: int, booking: BookingCreate) -> str:
    """Hash the validated booking request.

    Vehicle order is kept. Object keys are sorted so the hash does not
    depend on field order. A reversed vehicle list is a different request.
    """
    canonical = {
        "name": booking.name,
        "phone": booking.phone,
        "vehicles": list(booking.vehicles),
        "window_id": window_id,
    }
    encoded = _json_text(canonical).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def create_window(database_path: str, window: WindowCreate) -> WindowResponse:
    service_date = window.date.isoformat()
    start_time = window.start_time.strftime("%H:%M:%S")
    connection = connect(database_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        cursor = connection.execute(
            """
            INSERT INTO parking_windows (
                ground_code, service_date, start_time, capacity, sold
            ) VALUES (?, ?, ?, ?, 0)
            """,
            (window.ground_code, service_date, start_time, window.capacity),
        )
        window_id = int(cursor.lastrowid)
        connection.commit()
    except sqlite3.IntegrityError as exc:
        connection.rollback()
        if "UNIQUE" in str(exc):
            raise ApiError(
                409,
                "window_already_exists",
                "A window already exists for this ground, date, and start time.",
            ) from None
        raise
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()

    return WindowResponse(
        id=window_id,
        ground_code=window.ground_code,
        date=window.date,
        start_time=window.start_time.replace(microsecond=0),
        capacity=window.capacity,
        sold=0,
        remaining=window.capacity,
    )


def get_window(database_path: str, window_id: int) -> WindowResponse:
    connection = connect(database_path)
    try:
        row = connection.execute(
            """
            SELECT id, ground_code, service_date, start_time, capacity, sold
            FROM parking_windows
            WHERE id = ?
            """,
            (window_id,),
        ).fetchone()
    finally:
        connection.close()
    if row is None:
        raise ApiError(404, "window_not_found", "Parking window not found.")
    return _window_from_row(row)


def create_booking(
    database_path: str,
    window_id: int,
    booking: BookingCreate,
    idempotency_key: str | None = None,
) -> StoredHttpResponse:
    """Reserve spaces and store the booking in one transaction.

    A replay is decided after BEGIN IMMEDIATE and before sold changes.
    Only a successful booking is stored under the key. sold increases only
    when the row still has room. A later failure rolls the increment back.
    """
    spaces = len(booking.vehicles)
    created_at = datetime.now(KOLKATA).isoformat(timespec="seconds")
    fingerprint = (
        None
        if idempotency_key is None
        else request_fingerprint(window_id, booking)
    )
    connection = connect(database_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        if idempotency_key is not None and fingerprint is not None:
            replay = _replay_or_none(connection, idempotency_key, fingerprint)
            if replay is not None:
                return replay

        updated = connection.execute(
            """
            UPDATE parking_windows
            SET sold = sold + ?
            WHERE id = ? AND sold + ? <= capacity
            """,
            (spaces, window_id, spaces),
        )
        if updated.rowcount != 1:
            exists = connection.execute(
                "SELECT 1 FROM parking_windows WHERE id = ?",
                (window_id,),
            ).fetchone()
            connection.rollback()
            if exists is None:
                raise ApiError(404, "window_not_found", "Parking window not found.")
            raise ApiError(
                409,
                "insufficient_capacity",
                "Not enough parking spaces remain.",
            )

        cursor = connection.execute(
            """
            INSERT INTO bookings (window_id, name, phone, spaces, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (window_id, booking.name, booking.phone, spaces, created_at),
        )
        booking_id = int(cursor.lastrowid)
        connection.executemany(
            """
            INSERT INTO booking_vehicles (booking_id, registration)
            VALUES (?, ?)
            """,
            [(booking_id, registration) for registration in booking.vehicles],
        )
        stored = StoredHttpResponse(
            201,
            _json_text(
                BookingResponse(
                    id=booking_id,
                    window_id=window_id,
                    name=booking.name,
                    phone=booking.phone,
                    vehicles=list(booking.vehicles),
                    spaces=spaces,
                    created_at=created_at,
                ).model_dump(mode="json")
            ),
        )
        if idempotency_key is not None and fingerprint is not None:
            connection.execute(
                """
                INSERT INTO idempotency_keys (
                    idempotency_key,
                    request_fingerprint,
                    response_status,
                    response_body,
                    booking_id
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    idempotency_key,
                    fingerprint,
                    stored.status_code,
                    stored.body,
                    booking_id,
                ),
            )
        connection.commit()
    except ApiError:
        raise
    except sqlite3.IntegrityError as exc:
        _rollback(connection)
        if (
            idempotency_key is not None
            and fingerprint is not None
            and "idempotency_keys" in str(exc)
        ):
            return _completed_attempt(database_path, idempotency_key, fingerprint)
        raise
    except sqlite3.OperationalError as exc:
        _rollback(connection)
        if _is_database_contention(exc):
            raise ApiError(
                503,
                "database_busy",
                "The database is busy. Retry the booking.",
            ) from None
        raise
    except Exception:
        _rollback(connection)
        raise
    finally:
        connection.close()

    return stored


def _json_text(payload: object) -> str:
    return json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _replay_or_none(
    connection: sqlite3.Connection,
    idempotency_key: str,
    fingerprint: str,
) -> StoredHttpResponse | None:
    """Return a stored success, or raise a conflict. Rollback before either."""
    row = connection.execute(
        """
        SELECT request_fingerprint, response_status, response_body
        FROM idempotency_keys
        WHERE idempotency_key = ?
        """,
        (idempotency_key,),
    ).fetchone()
    if row is None:
        return None
    stored_fingerprint = row["request_fingerprint"]
    stored_status = int(row["response_status"])
    stored_body = row["response_body"]
    connection.rollback()
    if stored_fingerprint != fingerprint:
        raise ApiError(
            409,
            "IDEMPOTENCY_CONFLICT",
            "This idempotency key was already used with a different request.",
        )
    return StoredHttpResponse(stored_status, stored_body)


def _completed_attempt(
    database_path: str,
    idempotency_key: str,
    fingerprint: str,
) -> StoredHttpResponse:
    connection = connect(database_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        stored = _replay_or_none(connection, idempotency_key, fingerprint)
        if stored is None:
            connection.rollback()
    finally:
        connection.close()
    if stored is None:
        raise ApiError(500, "internal_error", "An unexpected error occurred.")
    return stored


def get_booking(database_path: str, booking_id: int) -> BookingResponse:
    connection = connect(database_path)
    try:
        row = connection.execute(
            """
            SELECT id, window_id, name, phone, spaces, created_at
            FROM bookings
            WHERE id = ?
            """,
            (booking_id,),
        ).fetchone()
        if row is None:
            raise ApiError(404, "booking_not_found", "Booking not found.")
        vehicles = connection.execute(
            """
            SELECT registration
            FROM booking_vehicles
            WHERE booking_id = ?
            ORDER BY id
            """,
            (booking_id,),
        ).fetchall()
    finally:
        connection.close()

    return BookingResponse(
        id=row["id"],
        window_id=row["window_id"],
        name=row["name"],
        phone=row["phone"],
        vehicles=[vehicle["registration"] for vehicle in vehicles],
        spaces=row["spaces"],
        created_at=row["created_at"],
    )


def _is_database_contention(exc: sqlite3.OperationalError) -> bool:
    text = str(exc).lower()
    return "locked" in text or "busy" in text


def _rollback(connection: sqlite3.Connection) -> None:
    try:
        connection.rollback()
    except sqlite3.OperationalError:
        return


def _window_from_row(row: sqlite3.Row) -> WindowResponse:
    capacity = row["capacity"]
    sold = row["sold"]
    return WindowResponse(
        id=row["id"],
        ground_code=row["ground_code"],
        date=row["service_date"],
        start_time=row["start_time"],
        capacity=capacity,
        sold=sold,
        remaining=capacity - sold,
    )
