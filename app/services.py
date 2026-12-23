"""Window and booking commands."""

import hashlib
import sqlite3
from collections.abc import Callable
from datetime import date, datetime, time
from typing import NamedTuple
from zoneinfo import ZoneInfo

from app.db import connect
from app.errors import ApiError
from app.receipts import canonical_json, financial_year, format_receipt
from app.schemas import BookingCreate, BookingResponse, WindowCreate, WindowResponse

KOLKATA = ZoneInfo("Asia/Kolkata")
ACTIVE = "ACTIVE"
CANCELLED = "CANCELLED"


def kolkata_now() -> datetime:
    return datetime.now(KOLKATA)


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
    clock: Callable[[], datetime] | None = None,
) -> StoredHttpResponse:
    """Reserve spaces and store the booking in one transaction.

    A replay is decided after BEGIN IMMEDIATE and before sold changes.
    An active registration already stored on this window is rejected before
    sold changes, so a repeat vehicle does not take a space. A cancelled
    registration can be booked again. The receipt counter changes only after
    that replay, the vehicle check, and the capacity update. The clock is
    read then, in Asia/Kolkata, and supplies both ``created_at`` and the
    financial year. A later failure rolls capacity, the counter, and the
    booking back together. A retry returns the stored receipt and does not
    take another number.
    """
    spaces = len(booking.vehicles)
    now = clock or kolkata_now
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

        taken = _active_registrations(connection, window_id, booking.vehicles)
        if taken:
            connection.rollback()
            raise ApiError(
                409,
                "vehicle_already_booked",
                _vehicle_conflict_message(taken),
            )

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

        window = connection.execute(
            "SELECT ground_code FROM parking_windows WHERE id = ?",
            (window_id,),
        ).fetchone()
        if window is None:
            connection.rollback()
            raise ApiError(500, "internal_error", "An unexpected error occurred.")
        moment = _in_kolkata(now())
        created_at = moment.isoformat(timespec="seconds")
        receipt = _allocate_receipt(connection, window["ground_code"], moment)
        cursor = connection.execute(
            """
            INSERT INTO bookings (
                window_id, name, phone, spaces, created_at, status, receipt
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                window_id,
                booking.name,
                booking.phone,
                spaces,
                created_at,
                ACTIVE,
                receipt,
            ),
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
                    receipt=receipt,
                    status=ACTIVE,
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


def _active_registrations(
    connection: sqlite3.Connection,
    window_id: int,
    registrations: list[str],
) -> list[str]:
    """Return requested registrations that an active booking already holds.

    The caller is inside BEGIN IMMEDIATE, so a concurrent insert of the same
    registration cannot commit between this read and the booking insert.
    """
    placeholders = ", ".join("?" for _ in registrations)
    rows = connection.execute(
        f"""
        SELECT booking_vehicles.registration
        FROM booking_vehicles
        JOIN bookings ON bookings.id = booking_vehicles.booking_id
        WHERE bookings.window_id = ?
          AND bookings.status = ?
          AND booking_vehicles.registration IN ({placeholders})
        """,
        (window_id, ACTIVE, *registrations),
    ).fetchall()
    taken = {row["registration"] for row in rows}
    return [registration for registration in registrations if registration in taken]


def _vehicle_conflict_message(registrations: list[str]) -> str:
    listed = ", ".join(registrations)
    if len(registrations) == 1:
        return f"Vehicle {listed} is already booked on this window."
    return f"Vehicles {listed} are already booked on this window."


def _json_text(payload: object) -> str:
    return canonical_json(payload)


def _allocate_receipt(
    connection: sqlite3.Connection,
    ground_code: str,
    moment: datetime,
) -> str:
    """Insert or increment the ground/year counter and return its receipt.

    ``RETURNING`` reads the value in this transaction, before commit.
    """
    if ground_code != ground_code.strip().upper() or not ground_code:
        raise ApiError(500, "internal_error", "An unexpected error occurred.")
    year = financial_year(moment)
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
    return format_receipt(ground_code, year, int(row["last_value"]))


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


def cancel_booking(
    database_path: str,
    booking_id: int,
    clock: Callable[[], datetime],
) -> BookingResponse:
    """Cancel one active booking before its window starts.

    The clock is read after BEGIN IMMEDIATE. A CANCELLED booking is returned
    unchanged before the start rule is applied, including when the window has
    already started. An ACTIVE booking at or after the Asia/Kolkata start is
    left unchanged and rejected. The first success sets CANCELLED and releases
    the recorded space count once. The booking and its vehicles stay.
    """
    connection = connect(database_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        current = _in_kolkata(clock())
        row = connection.execute(
            """
            SELECT id, window_id, name, phone, spaces, created_at, status, receipt
            FROM bookings
            WHERE id = ?
            """,
            (booking_id,),
        ).fetchone()
        if row is None:
            connection.rollback()
            raise ApiError(404, "booking_not_found", "Booking not found.")
        vehicles = _vehicle_rows(connection, booking_id)
        if row["status"] == CANCELLED:
            cancelled = _booking_from_row(row, vehicles)
            connection.rollback()
            return cancelled

        window = connection.execute(
            """
            SELECT service_date, start_time
            FROM parking_windows
            WHERE id = ?
            """,
            (row["window_id"],),
        ).fetchone()
        if window is None:
            connection.rollback()
            raise ApiError(500, "internal_error", "An unexpected error occurred.")
        start = _window_start(window["service_date"], window["start_time"])
        if current >= start:
            connection.rollback()
            raise ApiError(
                409,
                "window_started",
                "An active booking cannot be cancelled at or after the window start.",
            )

        updated = connection.execute(
            """
            UPDATE bookings
            SET status = ?
            WHERE id = ? AND status = ?
            """,
            (CANCELLED, booking_id, ACTIVE),
        )
        if updated.rowcount != 1:
            connection.rollback()
            raise ApiError(500, "internal_error", "An unexpected error occurred.")
        released = connection.execute(
            """
            UPDATE parking_windows
            SET sold = sold - ?
            WHERE id = ? AND sold >= ?
            """,
            (row["spaces"], row["window_id"], row["spaces"]),
        )
        if released.rowcount != 1:
            connection.rollback()
            raise ApiError(500, "internal_error", "An unexpected error occurred.")
        cancelled = _booking_from_row(row, vehicles, CANCELLED)
        connection.commit()
    except ApiError:
        raise
    except sqlite3.OperationalError as exc:
        _rollback(connection)
        if _is_database_contention(exc):
            raise ApiError(
                503,
                "database_busy",
                "The database is busy. Retry the cancellation.",
            ) from None
        raise
    except Exception:
        _rollback(connection)
        raise
    finally:
        connection.close()

    return cancelled


def get_booking(database_path: str, booking_id: int) -> BookingResponse:
    connection = connect(database_path)
    try:
        row = connection.execute(
            """
            SELECT id, window_id, name, phone, spaces, created_at, status, receipt
            FROM bookings
            WHERE id = ?
            """,
            (booking_id,),
        ).fetchone()
        if row is None:
            raise ApiError(404, "booking_not_found", "Booking not found.")
        vehicles = _vehicle_rows(connection, booking_id)
    finally:
        connection.close()

    return _booking_from_row(row, vehicles)


def _vehicle_rows(
    connection: sqlite3.Connection,
    booking_id: int,
) -> list[sqlite3.Row]:
    return connection.execute(
        """
        SELECT registration
        FROM booking_vehicles
        WHERE booking_id = ?
        ORDER BY id
        """,
        (booking_id,),
    ).fetchall()


def _booking_from_row(
    row: sqlite3.Row,
    vehicles: list[sqlite3.Row],
    status: str | None = None,
) -> BookingResponse:
    return BookingResponse(
        id=row["id"],
        window_id=row["window_id"],
        name=row["name"],
        phone=row["phone"],
        vehicles=[vehicle["registration"] for vehicle in vehicles],
        spaces=row["spaces"],
        created_at=row["created_at"],
        receipt=row["receipt"],
        status=status or row["status"],
    )


def _window_start(service_date: str, start_time: str) -> datetime:
    return datetime.combine(
        date.fromisoformat(service_date),
        time.fromisoformat(start_time),
        tzinfo=KOLKATA,
    )


def _in_kolkata(moment: datetime) -> datetime:
    """Compare cancellation time as an Asia/Kolkata civil time.

    A naive value is the Kolkata wall time the caller already chose.
    An aware value is converted to Kolkata.
    """
    if moment.tzinfo is None:
        return moment.replace(tzinfo=KOLKATA)
    return moment.astimezone(KOLKATA)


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
