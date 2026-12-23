"""Request and response models."""

from datetime import date as Date
from datetime import time as WallTime

from pydantic import BaseModel, ConfigDict, Field, field_validator

IDEMPOTENCY_KEY_RULE = (
    "Optional. Reuse one nonblank key to retry the same booking. "
    "The key is trimmed, case-sensitive, and globally unique for this service. "
    "Omit the header to create a new booking. "
    "The fingerprint is the SHA-256 of the validated request as deterministic JSON, "
    "including the window id. Vehicle order is part of that request and is not sorted. "
    "The same key and fingerprint return the original 201 body and do not take more spaces. "
    "The same key with a different request returns 409 IDEMPOTENCY_CONFLICT. "
    "Failed attempts are not saved."
)

PHONE_RULE = (
    "Trimmed string. One optional leading + is allowed. "
    "The remaining characters must be digits, spaces, hyphens, or parentheses. "
    "The value must contain 8 to 15 digits. "
    "It is stored as trimmed and is not reformatted."
)

_PHONE_CHARACTERS = set("0123456789 -()")


class WindowCreate(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "ground_code": "nlk",
                    "date": "2026-04-10",
                    "start_time": "06:00",
                    "capacity": 10,
                }
            ]
        },
    )

    ground_code: str = Field(description="Stored in uppercase with surrounding space removed.")
    date: Date = Field(description="Calendar date in Asia/Kolkata.")
    start_time: WallTime = Field(
        description=(
            "Local wall time in Asia/Kolkata, without an offset. "
            "Stored as HH:MM:SS, so 06:00 and 06:00:00 are the same window."
        )
    )
    capacity: int = Field(gt=0, description="Strictly positive number of spaces.")

    @field_validator("ground_code")
    @classmethod
    def canonical_ground_code(cls, value: str) -> str:
        cleaned = value.strip().upper()
        if not cleaned:
            raise ValueError("must not be blank")
        if "/" in cleaned:
            raise ValueError("must not contain /")
        return cleaned

    @field_validator("start_time")
    @classmethod
    def local_wall_time(cls, value: WallTime) -> WallTime:
        if value.tzinfo is not None:
            raise ValueError("must be an Asia/Kolkata wall time without an offset")
        if value.microsecond:
            raise ValueError("must not include a fraction of a second")
        return value


class WindowResponse(BaseModel):
    id: int
    ground_code: str
    date: Date
    start_time: WallTime
    capacity: int
    sold: int
    remaining: int


class BookingCreate(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "name": "Asha Nair",
                    "phone": "9876543210",
                    "vehicles": ["kl01ab1001", "kl01ab1002", "kl01ab1003"],
                }
            ]
        },
    )

    name: str
    phone: str = Field(description=PHONE_RULE)
    vehicles: list[str] = Field(
        min_length=1,
        description="One registration per space. Spaces are the length of this list.",
    )

    @field_validator("name")
    @classmethod
    def required_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("must not be blank")
        return cleaned

    @field_validator("phone")
    @classmethod
    def validated_phone(cls, value: str) -> str:
        trimmed = value.strip()
        body = trimmed[1:] if trimmed.startswith("+") else trimmed
        if not body or any(character not in _PHONE_CHARACTERS for character in body):
            raise ValueError(
                "must contain 8 to 15 digits and may include +, spaces, hyphens, and parentheses"
            )
        digits = sum(character.isdigit() for character in body)
        if not 8 <= digits <= 15:
            raise ValueError("must contain 8 to 15 digits")
        return trimmed

    @field_validator("vehicles")
    @classmethod
    def normalise_vehicles(cls, vehicles: list[str]) -> list[str]:
        normalised: list[str] = []
        seen: set[str] = set()
        for raw in vehicles:
            registration = raw.strip().upper()
            if not registration:
                raise ValueError("registration must not be blank")
            if registration in seen:
                raise ValueError(f"duplicate registration {registration}")
            seen.add(registration)
            normalised.append(registration)
        return normalised


class BookingResponse(BaseModel):
    id: int
    window_id: int
    name: str
    phone: str
    vehicles: list[str]
    spaces: int
    created_at: str = Field(description="Server time when the booking was stored, with an offset.")
    receipt: str = Field(
        description=(
            "GROUND/YYYY-YY/NNNNNN. The year is the Indian financial year of "
            "the server creation time in Asia/Kolkata, not the parking date. "
            "Each ground and year counts from 000001. Cancellation keeps the "
            "number. A retry returns this same value."
        )
    )
    status: str = Field(
        description=(
            "ACTIVE while this booking holds its spaces. "
            "CANCELLED after the spaces have been released. "
            "A stored creation response keeps the status from that moment. "
            "GET /bookings/{id} returns the status stored now. "
            "POST /bookings/{id}/cancel returns a cancelled booking unchanged, "
            "including after the window start. An ACTIVE booking at or after "
            "the Asia/Kolkata window start is rejected with 409 window_started."
        )
    )


class VerificationResponse(BaseModel):
    """Read-only gate check. It has no pilgrim name, phone, or vehicle list."""

    valid: bool = Field(description="True only while the booking is ACTIVE and the window has not started.")
    receipt: str
    ground_code: str
    date: Date
    start_time: WallTime
    spaces: int
    status: str = Field(
        description=(
            "ACTIVE before the window start. "
            "CANCELLED after a successful cancellation. "
            "EXPIRED when an ACTIVE booking is checked at or after the window start. "
            "EXPIRED is not stored on the booking."
        )
    )


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorDetail
