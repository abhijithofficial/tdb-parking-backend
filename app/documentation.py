"""Presentation and OpenAPI metadata for the parking service."""

from datetime import datetime, timedelta
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Request
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse

from app.receipts import financial_year, format_receipt

TITLE = "TDB Parking Booking API"
SUMMARY = "Pilgrim Vehicle Parking Management Service for Travancore Devaswom Board."
DESCRIPTION = """
**Assessment prototype** · Use synthetic data only. This service is for evaluation.

Portals and gate counters share a SQLite capacity ledger. Each vehicle takes one space.

1. Create a parking window for a ground, date and local start time.
2. Use its `id` to reserve one or more spaces. Send an `Idempotency-Key` for safe retries.
3. Look up the booking by its own `id` or read the window to check remaining capacity.
4. Cancel before the window starts to release spaces. The receipt stays with the booking.
5. Download `GET /bookings/{id}/confirmation.pdf` with the `X-Confirmation-Token` from the booking response. The QR code opens `GET /verify/{token}`, which reads the current status and does not change the booking.

Receipts use `GROUND/YYYY-YY/NNNNNN`. Each ground and financial year starts at `000001`.
The year follows the server creation time in Asia/Kolkata, from 1 April through 31 March.
Parking dates do not set the financial year.
A replay returns the original creation snapshot. Check the booking for its current status.

Failures include a stable `error.code` and a readable `error.message`.
Correct malformed JSON (400) or invalid fields (422). For conflicts (409), check the code before retrying.
"""
TAGS = [
    "System Health",
    "Parking Windows",
    "Parking Bookings",
    "Cancellations",
    "Confirmation",
    "Entry verification",
]
SWAGGER = {
    "tryItOutEnabled": True,
    "filter": True,
    "displayRequestDuration": True,
    "syntaxHighlight": {"activated": True, "theme": "agate"},
    "docExpansion": "list",
    "defaultModelsExpandDepth": 0,
    "defaultModelExpandDepth": 2,
    "validatorUrl": None,
}


def _errors(operation, status, description, **messages):
    operation["responses"][str(status)] = {
        "description": description,
        "content": {
            "application/json": {
                "schema": {"$ref": "#/components/schemas/ErrorResponse"},
                "examples": {
                    code: {"value": {"error": {"code": code, "message": message}}}
                    for code, message in messages.items()
                },
            }
        },
    }


def _operation(op, tag, summary, description, success, example, requests=None):
    op.update(tags=[tag], summary=summary, description=description)
    response = op["responses"]["201" if requests else "200"]
    response["description"] = success
    response["content"]["application/json"]["example"] = example
    if requests:
        media = op["requestBody"]["content"]["application/json"]
        media["examples"] = {key: {"value": value} for key, value in requests.items()}
        _errors(op, 400, "Malformed JSON", invalid_json="Request body is not valid JSON.")

    for param in op.get("parameters", []):
        if param["in"] == "path":
            resource = param["name"].removesuffix("_id")
            param.update(description=f"ID returned when creating the {resource}.", example=1)

    _errors(op, 500, "Unexpected failure", internal_error="An unexpected error occurred.")


def _document(schema):
    paths = schema["paths"]
    models = schema["components"]["schemas"]
    now = datetime.now(ZoneInfo("Asia/Kolkata"))
    day = now.date() + timedelta(days=30)
    windows = {
        code: dict(ground_code=code, date=day.isoformat(), start_time=time, capacity=size)
        for code, time, size in [
            ("NLK", "06:00:00", 120), ("PAM", "08:30:00", 60), ("EML", "15:00:00", 85)
        ]
    }
    group = dict(name="Asha Nair", phone="+91 90000 00001",
                 vehicles=["KL11AB1234", "KL01CD5678", "KL07EF9012"])
    single = dict(name="Arun Menon", phone="9000000002", vehicles=["KL07EF9012"])
    window = dict(windows["NLK"], id=1, sold=0, remaining=120)
    booking = dict(group, id=1, window_id=1, spaces=3,
                   created_at=now.isoformat(timespec="seconds"), status="ACTIVE",
                   receipt=format_receipt("NLK", financial_year(now), 1))
    models["WindowCreate"]["examples"] = list(windows.values())
    models["BookingCreate"]["examples"] = [group, single]

    _operation(
        paths["/health"]["get"], TAGS[0], "Check service health",
        "Confirms that the application responds. This check does not query SQLite.",
        "Service is reachable", {"status": "ok"},
    )
    create = paths["/windows"]["post"]
    read = paths["/windows/{window_id}"]["get"]
    reserve = paths["/windows/{window_id}/bookings"]["post"]
    lookup = paths["/bookings/{booking_id}"]["get"]

    _operation(
        create, TAGS[1], "Create a parking window",
        "Supply a nonblank ground code and positive capacity. Codes are trimmed and "
        "uppercased. Slashes are rejected because receipts use them as separators. "
        "Use Asia/Kolkata wall time without an offset or fractional seconds. "
        "Each ground, date and start time combination must be unique. Extra fields are rejected.",
        "Window created with all spaces available", window, windows,
    )
    _operation(
        read, TAGS[1], "Check remaining capacity",
        "Remaining spaces equal capacity minus sold spaces. "
        "The example is the NLK window after the three-vehicle reservation.",
        "Current window totals", dict(window, sold=3, remaining=117),
    )
    _operation(
        reserve, TAGS[2], "Reserve parking for one or more vehicles",
        "Provide a nonblank name, a phone with 8–15 digits and at least one registration. "
        "Registrations must be nonblank and distinct after trimming and uppercasing. "
        "A registration already held by any active booking is rejected, including on "
        "another window, so it does not take another space. A different registration "
        "is accepted while capacity remains. Cancelling the booking frees that registration. "
        "Extra fields are rejected.\n\n"
        "**Capacity.** SQLite starts a write transaction with `BEGIN IMMEDIATE`. "
        "A conditional update checks `sold + spaces <= capacity` even under concurrent "
        "requests. The count, booking and vehicle rows commit together. If the group "
        "cannot fit, no spaces are taken.\n\n"
        "**Retries.** Choose a fresh key for each reservation (for example, `nlk-trip-001`). "
        "A matching retry returns the stored response before checking capacity. "
        "Keep the window and vehicle order unchanged. See the header rules below.",
        "Booking created or original success replayed", booking,
        {"Three vehicles": group, "One vehicle": single},
    )
    for param in reserve.get("parameters", []):
        if param.get("name") == "Idempotency-Key":
            param["example"] = "nlk-trip-001"
    _operation(
        lookup, TAGS[2], "Retrieve a booking",
        "Use the booking ID to read the pilgrim contact, window ID, registrations in "
        "submission order, receipt, current status, space count and creation time with UTC offset.",
        "Booking details", booking,
    )

    cancel = paths["/bookings/{booking_id}/cancel"]["post"]
    _operation(
        cancel, TAGS[3], "Cancel a booking",
        "Send the booking ID without a request body. Before the local window start, "
        "cancellation releases all spaces in one transaction and preserves the receipt. "
        "Repeating the request returns the same cancelled booking, even after the start. "
        "An active booking at or after the start returns 409.",
        "Cancelled booking with its original receipt", dict(booking, status="CANCELLED"),
    )
    _errors(cancel, 404, "Unknown booking", booking_not_found="Booking not found.")
    _errors(cancel, 409, "Window has started", window_started=(
        "An active booking cannot be cancelled at or after the window start."
    ))
    _errors(cancel, 422, "Invalid booking ID", validation_error=(
        "path.booking_id: Input should be a valid integer, unable to parse string as an integer"
    ))
    _errors(cancel, 503, "Database busy", database_busy="The database is busy. Retry the cancellation.")

    # The router shares a broad error set. Show only applicable statuses here.
    create["responses"].pop("404", None)
    for op in (create, read, lookup):
        op["responses"].pop("503", None)
    for op, field in ((read, "window_id"), (lookup, "booking_id")):
        op["responses"].pop("409", None)
        _errors(op, 422, "Invalid ID", validation_error=(
            f"path.{field}: Input should be a valid integer, unable to parse string as an integer"
        ))
    for op in (read, reserve):
        _errors(op, 404, "Unknown window", window_not_found="Parking window not found.")
    _errors(lookup, 404, "Unknown booking", booking_not_found="Booking not found.")
    _errors(create, 422, "Invalid window", validation_error="capacity: Input should be greater than 0")
    _errors(create, 409, "Duplicate window", window_already_exists=(
        "A window already exists for this ground, date, and start time."
    ))
    _errors(reserve, 422, "Invalid booking, window ID or blank key",
            validation_error="vehicles: Value error, duplicate registration KL11AB1234")
    _errors(reserve, 409, "Insufficient space, vehicle already booked, or key reused for a different request",
            insufficient_capacity="Not enough parking spaces remain.",
            vehicle_already_booked="Vehicle KL01AB1001 is already booked.",
            IDEMPOTENCY_CONFLICT="This idempotency key was already used with a different request.")
    _errors(reserve, 503, "Database busy. Retry with the same key.",
            database_busy="The database is busy. Retry the booking.")
    _document_confirmation(paths)


def _document_confirmation(paths):
    pdf = paths["/bookings/{booking_id}/confirmation.pdf"]["get"]
    pdf.update(
        tags=["Confirmation"],
        summary="Download a booking confirmation PDF",
        description=(
            "Returns a printable A4 PDF for one booking. Send the "
            "`X-Confirmation-Token` from the booking response. "
            "The download does not create a booking, take a new receipt, or change "
            "capacity. A repeat download reprints the same QR code. "
            "The phone number on the page is masked. "
            "Set `PARKING_PUBLIC_BASE_URL` and `PARKING_CONFIRMATION_SECRET` "
            "before calling this route. The QR code contains only the verification URL."
        ),
    )
    for param in pdf.get("parameters", []):
        if param.get("name") == "booking_id":
            param.update(description="ID returned when creating the booking.", example=1)
        if param.get("name") == "X-Confirmation-Token":
            param["example"] = "access-token-from-the-booking-response"
    _errors(pdf, 403, "Missing or wrong confirmation token", confirmation_forbidden=(
        "The confirmation token is missing or not valid for this booking."
    ))
    _errors(pdf, 404, "Unknown booking", booking_not_found="Booking not found.")
    _errors(pdf, 422, "Invalid booking ID", validation_error=(
        "path.booking_id: Input should be a valid integer, unable to parse string as an integer"
    ))
    _errors(pdf, 500, "Missing configuration or unexpected failure",
            configuration_error="PARKING_PUBLIC_BASE_URL is not configured.",
            internal_error="An unexpected error occurred.")
    _errors(pdf, 503, "Database busy", database_busy="The database is busy. Retry the download.")

    verify = paths["/verify/{token}"]["get"]
    verify.update(
        tags=["Entry verification"],
        summary="Check a booking from its QR code",
        description=(
            "Read-only gate check. The token is the opaque value in the QR code, "
            "not the booking ID and not the confirmation token. "
            "The response omits the pilgrim name, phone, and vehicle numbers. "
            "`CANCELLED` is not valid for entry. An `ACTIVE` booking checked at or "
            "after the window start is reported as `EXPIRED` without changing the "
            "stored row or the spaces held. "
            "A browser that asks for HTML receives a small phone page. "
            "Other clients receive JSON. Responses are not stored by caches."
        ),
    )
    for param in verify.get("parameters", []):
        if param.get("name") == "token":
            param.update(
                description="Opaque token from the confirmation QR code.",
                example="opaque-token",
            )
    verify["responses"].pop("422", None)
    _errors(verify, 404, "Unknown token", verification_not_found="Verification token not found.")
    _errors(verify, 500, "Unexpected failure", internal_error="An unexpected error occurred.")
    _errors(verify, 503, "Database busy", database_busy="The database is busy. Retry the verification.")


def install_documentation(app: FastAPI) -> None:
    """Call after registering routes on a FastAPI instance with docs_url=None."""
    app.title, app.version = TITLE, "1.0.0"
    app.summary, app.description = SUMMARY, DESCRIPTION
    app.openapi_tags = [{"name": tag} for tag in TAGS]
    generate = app.openapi

    def openapi():
        if app.openapi_schema is None:
            _document(generate())
        return app.openapi_schema

    app.openapi = openapi
    css = Path(__file__).with_name("static").joinpath("swagger.css").read_text(encoding="utf-8")

    @app.get("/docs", include_in_schema=False)
    def swagger(request: Request) -> HTMLResponse:
        root = request.scope.get("root_path", "").rstrip("/")
        page = get_swagger_ui_html(
            openapi_url=root + app.openapi_url,
            title=f"{TITLE} | API reference",
            swagger_favicon_url="data:,",
            swagger_ui_parameters=SWAGGER,
        )
        header = f"""
        <header><nav aria-label="Documentation">
          <strong>Parking services</strong>
          <span>Enterprise Digital Transformation Programme</span>
          <a href="{escape(root + app.redoc_url)}">ReDoc</a>
          <a href="{escape(root + app.openapi_url)}">OpenAPI JSON</a>
        </nav></header>"""
        html = page.body.decode().replace("<html>", '<html lang="en">')
        html = html.replace("</head>", f"<style>{css}</style></head>")
        return HTMLResponse(html.replace("<body>", "<body>" + header))
