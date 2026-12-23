"""HTTP routes for windows and bookings."""

from fastapi import APIRouter, Depends, Request

from app.schemas import (
    BookingCreate,
    BookingResponse,
    ErrorResponse,
    WindowCreate,
    WindowResponse,
)
from app.services import create_booking, create_window, get_booking, get_window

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


@router.post(
    "/windows/{window_id}/bookings",
    status_code=201,
    response_model=BookingResponse,
    responses=_ERRORS,
)
def post_booking(
    window_id: int,
    body: BookingCreate,
    database_path: str = Depends(get_database_path),
) -> BookingResponse:
    # Sync handler: blocking SQLite work runs in a worker thread.
    return create_booking(database_path, window_id, body)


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
