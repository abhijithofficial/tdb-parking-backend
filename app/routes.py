"""HTTP routes for windows and bookings."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import Response

from app.errors import ApiError
from app.schemas import (
    IDEMPOTENCY_KEY_RULE,
    BookingCreate,
    BookingResponse,
    ErrorResponse,
    WindowCreate,
    WindowResponse,
)
from app.services import cancel_booking, create_booking, create_window, get_booking, get_window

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
    )


@router.get(
    "/bookings/{booking_id}",
    response_model=BookingResponse,
    responses=_ERRORS,
)
def read_booking(
    booking_id: int,
    database_path: str = Depends(get_database_path),
) -> BookingResponse:
    return get_booking(database_path, booking_id)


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
