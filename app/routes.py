"""HTTP routes for windows and bookings."""

import json
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import HTMLResponse, Response

from app.errors import ApiError
from app.pdf_confirmation import render_confirmation_pdf
from app.schemas import (
    IDEMPOTENCY_KEY_RULE,
    BookingCreate,
    BookingResponse,
    ErrorResponse,
    VerificationResponse,
    WindowCreate,
    WindowResponse,
)
from app.services import cancel_booking, create_booking, create_window, get_booking, get_window
from app.verification import (
    confirmation_access_token,
    generated_stamp,
    prepare_confirmation,
    render_verification_html,
    verify_booking,
)

router = APIRouter()

_ERRORS = {
    404: {"model": ErrorResponse},
    409: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
    500: {"model": ErrorResponse},
    503: {"model": ErrorResponse},
}


def get_database_path(request: Request) -> str:
    return request.app.state.database_path


@router.post(
    "/windows",
    status_code=201,
    response_model=WindowResponse,
    responses=_ERRORS,
)
def post_window(
    body: WindowCreate,
    database_path: str = Depends(get_database_path),
) -> WindowResponse:
    return create_window(database_path, body)


@router.get(
    "/windows/{window_id}",
    response_model=WindowResponse,
    responses=_ERRORS,
)
def read_window(
    window_id: int,
    database_path: str = Depends(get_database_path),
) -> WindowResponse:
    return get_window(database_path, window_id)


def read_idempotency_key(
    idempotency_key: Annotated[
        str | None,
        Header(alias="Idempotency-Key", description=IDEMPOTENCY_KEY_RULE),
    ] = None,
) -> str | None:
    if idempotency_key is None:
        return None
    trimmed = idempotency_key.strip()
    if not trimmed:
        raise ApiError(422, "validation_error", "Idempotency-Key must not be blank.")
    return trimmed


@router.post(
    "/windows/{window_id}/bookings",
    status_code=201,
    response_model=None,
    responses={201: {"model": BookingResponse}, **_ERRORS},
)
def post_booking(
    window_id: int,
    body: BookingCreate,
    request: Request,
    database_path: str = Depends(get_database_path),
    idempotency_key: str | None = Depends(read_idempotency_key),
) -> Response:
    # Sync handler: blocking SQLite work runs in a worker thread.
    # The body is the stored creation snapshot, including on a replay.
    stored = create_booking(
        database_path,
        window_id,
        body,
        idempotency_key,
        request.app.state.clock,
    )
    return Response(
        content=stored.body,
        status_code=stored.status_code,
        media_type="application/json",
        headers=_confirmation_header(stored.body),
    )


@router.get(
    "/bookings/{booking_id}",
    response_model=BookingResponse,
    responses=_ERRORS,
)
def read_booking(
    booking_id: int,
    response: Response,
    database_path: str = Depends(get_database_path),
) -> BookingResponse:
    booking = get_booking(database_path, booking_id)
    token = confirmation_access_token(booking.receipt)
    if token:
        response.headers["X-Confirmation-Token"] = token
    return booking


@router.post(
    "/bookings/{booking_id}/cancel",
    response_model=BookingResponse,
    responses=_ERRORS,
)
def post_cancel(
    booking_id: int,
    request: Request,
    database_path: str = Depends(get_database_path),
) -> BookingResponse:
    """Cancel one booking and release its spaces once.

    A CANCELLED booking is returned unchanged, including after the window
    start. That check comes before the start rule. An ACTIVE booking is
    rejected with 409 window_started when the clock, read after the write
    lock, is at or after the window's Asia/Kolkata date and start time.
    """
    # Sync handler: blocking SQLite work runs in a worker thread.
    return cancel_booking(database_path, booking_id, request.app.state.clock)


def read_confirmation_token(
    confirmation_token: Annotated[
        str | None,
        Header(
            alias="X-Confirmation-Token",
            description=(
                "Required to download the PDF. The booking response returns this "
                "value. It is an access token for the confirmation, not the QR token."
            ),
        ),
    ] = None,
) -> str | None:
    if confirmation_token is None:
        return None
    return confirmation_token.strip()


@router.get(
    "/bookings/{booking_id}/confirmation.pdf",
    responses={
        200: {
            "description": "Printable A4 confirmation.",
            "content": {
                "application/pdf": {
                    "schema": {"type": "string", "format": "binary"},
                }
            },
        },
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        422: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
        503: {"model": ErrorResponse},
    },
)
def read_confirmation(
    booking_id: int,
    request: Request,
    confirmation_token: str | None = Depends(read_confirmation_token),
) -> Response:
    """Download the confirmation. This does not book, cancel, or renumber."""
    view = prepare_confirmation(
        request.app.state.database_path,
        booking_id,
        confirmation_token,
    )
    filename = "parking-confirmation-" + view.receipt.replace("/", "-") + ".pdf"
    pdf = render_confirmation_pdf(view, generated_stamp(request.app.state.clock))
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, no-store",
        },
    )


@router.get(
    "/verify/{token}",
    response_model=None,
    responses={
        200: {"model": VerificationResponse, "description": "Current gate check."},
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
        503: {"model": ErrorResponse},
    },
)
def read_verification(token: str, request: Request) -> Response:
    """Read-only check for a scanned QR code. The booking is not modified."""
    view = verify_booking(
        request.app.state.database_path,
        token,
        request.app.state.clock,
    )
    headers = {"Cache-Control": "no-store"}
    if _wants_html(request):
        return HTMLResponse(render_verification_html(view), headers=headers)
    body = VerificationResponse(
        valid=view.valid,
        receipt=view.receipt,
        ground_code=view.ground_code,
        date=view.service_date,
        start_time=view.start_time,
        spaces=view.spaces,
        status=view.status,
    )
    return Response(
        content=body.model_dump_json(),
        media_type="application/json",
        headers=headers,
    )


def _confirmation_header(body: str) -> dict[str, str]:
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return {}
    receipt = payload.get("receipt") if isinstance(payload, dict) else None
    if not isinstance(receipt, str):
        return {}
    token = confirmation_access_token(receipt)
    if not token:
        return {}
    return {"X-Confirmation-Token": token}


def _wants_html(request: Request) -> bool:
    accept = request.headers.get("accept", "")
    first = accept.split(",")[0].split(";")[0].strip().lower()
    return first in {"text/html", "application/xhtml+xml"}
