"""QR tokens and the read-only gate check.

The PDF access token is an HMAC of the receipt. The QR token is random,
stored for reprints, and looked up by its hash. Neither URL contains the
pilgrim's name or phone.
"""

import base64
import hashlib
import hmac
import os
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from html import escape

from app.db import connect
from app.errors import ApiError
from app.services import _in_kolkata, _is_database_contention, _rollback, _window_start

MIN_SECRET_LENGTH = 16
MAX_TOKEN_LENGTH = 128


@dataclass(frozen=True)
class ConfirmationView:
    booking_id: int
    receipt: str
    ground_code: str
    service_date: str
    start_time: str
    spaces: int
    name: str
    masked_phone: str
    vehicles: list[str]
    created_at: str
    status: str
    verification_url: str


@dataclass(frozen=True)
class VerificationView:
    valid: bool
    receipt: str
    ground_code: str
    service_date: str
    start_time: str
    spaces: int
    status: str


def mask_phone(phone: str) -> str:
    """Keep the last four digits. Drop every other character."""
    digits = "".join(character for character in phone if character.isdigit())
    if len(digits) <= 4:
        return "*" * max(len(digits), 4)
    return ("*" * (len(digits) - 4)) + digits[-4:]


def confirmation_access_token(receipt: str) -> str | None:
    """Return the stable PDF token, or None when the server secret is unset."""
    secret = os.environ.get("PARKING_CONFIRMATION_SECRET", "").strip()
    if len(secret) < MIN_SECRET_LENGTH:
        return None
    digest = hmac.new(secret.encode(), receipt.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def public_base_url() -> str:
    value = os.environ.get("PARKING_PUBLIC_BASE_URL", "").strip().rstrip("/")
    if "://" not in value:
        raise ApiError(
            500,
            "configuration_error",
            "PARKING_PUBLIC_BASE_URL is not configured.",
        )
    return value


def require_confirmation_secret() -> None:
    secret = os.environ.get("PARKING_CONFIRMATION_SECRET", "").strip()
    if len(secret) < MIN_SECRET_LENGTH:
        raise ApiError(
            500,
            "configuration_error",
            "PARKING_CONFIRMATION_SECRET is not configured.",
        )


def generated_stamp(clock) -> datetime:
    return _in_kolkata(clock())


def prepare_confirmation(
    database_path: str,
    booking_id: int,
    supplied_token: str | None,
) -> ConfirmationView:
    """Authorise the download and reuse the stored QR token.

    The write, when it happens, sets only the token columns. Capacity,
    receipt, and status stay as they are.
    """
    require_confirmation_secret()
    base_url = public_base_url()
    connection = connect(database_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = _booking_row(connection, booking_id)
        if row is None:
            connection.rollback()
            raise ApiError(404, "booking_not_found", "Booking not found.")
        expected = confirmation_access_token(row["receipt"])
        if expected is None or not _matches(supplied_token or "", expected):
            connection.rollback()
            raise ApiError(
                403,
                "confirmation_forbidden",
                "The confirmation token is missing or not valid for this booking.",
            )
        token = row["verification_token"]
        if not token:
            token = _assign_token(connection, booking_id)
        connection.commit()
    except ApiError:
        raise
    except sqlite3.OperationalError as exc:
        _rollback(connection)
        if _is_database_contention(exc):
            raise ApiError(
                503,
                "database_busy",
                "The database is busy. Retry the download.",
            ) from None
        raise
    except Exception:
        _rollback(connection)
        raise
    finally:
        connection.close()

    vehicles = _vehicles(database_path, booking_id)
    return ConfirmationView(
        booking_id=booking_id,
        receipt=row["receipt"],
        ground_code=row["ground_code"],
        service_date=row["service_date"],
        start_time=row["start_time"],
        spaces=int(row["spaces"]),
        name=row["name"],
        masked_phone=mask_phone(row["phone"]),
        vehicles=vehicles,
        created_at=row["created_at"],
        status=row["status"],
        verification_url=f"{base_url}/verify/{token}",
    )


def verify_booking(
    database_path: str,
    token: str,
    clock,
) -> VerificationView:
    """Read the current booking. This never writes."""
    if not token or len(token) > MAX_TOKEN_LENGTH:
        raise ApiError(404, "verification_not_found", "Verification token not found.")
    digest = hashlib.sha256(token.encode()).hexdigest()
    connection = connect(database_path)
    try:
        row = connection.execute(
            """
            SELECT bookings.verification_token, bookings.spaces, bookings.status,
                   bookings.receipt, bookings.created_at,
                   parking_windows.ground_code, parking_windows.service_date,
                   parking_windows.start_time
            FROM bookings
            JOIN parking_windows ON parking_windows.id = bookings.window_id
            WHERE bookings.verification_token_hash = ?
            """,
            (digest,),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if _is_database_contention(exc):
            raise ApiError(
                503,
                "database_busy",
                "The database is busy. Retry the verification.",
            ) from None
        raise
    finally:
        connection.close()
    if row is None or not _matches(token, row["verification_token"] or ""):
        raise ApiError(404, "verification_not_found", "Verification token not found.")
    status, valid = _presented_status(row, clock())
    return VerificationView(
        valid=valid,
        receipt=row["receipt"],
        ground_code=row["ground_code"],
        service_date=row["service_date"],
        start_time=row["start_time"],
        spaces=int(row["spaces"]),
        status=status,
    )


def render_verification_html(view: VerificationView) -> str:
    """One small page for a phone that opens the QR URL."""
    if view.status == "CANCELLED":
        headline = "CANCELLED — not valid for entry"
    elif view.status == "EXPIRED":
        headline = "EXPIRED — the parking window has started"
    else:
        headline = "ACTIVE — valid for entry"
    rows = [
        ("Receipt", view.receipt),
        ("Ground", view.ground_code),
        ("Date", view.service_date),
        ("Start", f"{view.start_time} IST"),
        ("Spaces", str(view.spaces)),
        ("Valid for entry", "Yes" if view.valid else "No"),
    ]
    body = "".join(
        f"<dt>{escape(label)}</dt><dd>{escape(value)}</dd>" for label, value in rows
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Booking check {escape(view.receipt)}</title>
<style>
  body {{ margin: 0; font-family: system-ui, sans-serif; color: #102c4b; background: white; }}
  header {{ background: #102c4b; color: white; padding: 16px; border-bottom: 4px solid #e1b965; }}
  header p {{ margin: 4px 0 0; color: #d4e0ec; font-size: 13px; }}
  main {{ padding: 16px; }}
  .status {{ display: inline-block; border: 2px solid #102c4b; padding: 8px 12px; font-weight: 700; }}
  dl {{ margin: 16px 0; }}
  dt {{ font-size: 12px; color: #52657a; }}
  dd {{ margin: 0 0 12px; font-size: 18px; }}
  footer {{ padding: 0 16px 24px; font-size: 13px; color: #52657a; }}
</style>
</head>
<body>
<header>
  <strong>TDB Parking Booking Service</strong>
  <p>Assessment prototype. Not an official government document.</p>
</header>
<main>
  <p class="status">{escape(headline)}</p>
  <dl>{body}</dl>
</main>
<footer>This check is read-only. It does not cancel the booking or change the spaces held.</footer>
</body>
</html>
"""


def _presented_status(row: sqlite3.Row, moment: datetime) -> tuple[str, bool]:
    """CANCELLED wins. An active booking becomes EXPIRED at the window start.

    EXPIRED is a view of the clock. The stored status stays ACTIVE, and this
    function does not release spaces.
    """
    if row["status"] == "CANCELLED":
        return "CANCELLED", False
    start = _window_start(row["service_date"], row["start_time"])
    if _in_kolkata(moment) >= start:
        return "EXPIRED", False
    return "ACTIVE", True


def _assign_token(connection: sqlite3.Connection, booking_id: int) -> str:
    token = secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode()).hexdigest()
    updated = connection.execute(
        """
        UPDATE bookings
        SET verification_token = ?, verification_token_hash = ?
        WHERE id = ? AND verification_token IS NULL
        """,
        (token, digest, booking_id),
    )
    if updated.rowcount == 1:
        return token
    stored = connection.execute(
        "SELECT verification_token FROM bookings WHERE id = ?",
        (booking_id,),
    ).fetchone()
    if stored is None or not stored["verification_token"]:
        raise ApiError(500, "internal_error", "An unexpected error occurred.")
    return stored["verification_token"]


def _booking_row(connection: sqlite3.Connection, booking_id: int) -> sqlite3.Row | None:
    return connection.execute(
        """
        SELECT bookings.id, bookings.name, bookings.phone, bookings.spaces,
               bookings.created_at, bookings.status, bookings.receipt,
               bookings.verification_token,
               parking_windows.ground_code, parking_windows.service_date,
               parking_windows.start_time
        FROM bookings
        JOIN parking_windows ON parking_windows.id = bookings.window_id
        WHERE bookings.id = ?
        """,
        (booking_id,),
    ).fetchone()


def _vehicles(database_path: str, booking_id: int) -> list[str]:
    connection = connect(database_path)
    try:
        rows = connection.execute(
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
    return [row["registration"] for row in rows]


def _matches(supplied: str, expected: str) -> bool:
    if not supplied or not expected:
        return False
    return hmac.compare_digest(
        hashlib.sha256(supplied.encode()).digest(),
        hashlib.sha256(expected.encode()).digest(),
    )
