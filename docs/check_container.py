"""CI smoke test for a fresh, disposable parking-api service only."""

import json
import os
import sys
from datetime import date, timedelta
from pathlib import Path
from urllib.request import Request, urlopen

from fastapi.openapi.models import OpenAPI, PathItem

BASE = "http://127.0.0.1:" + os.environ.get("CHECK_PORT", "8000")


def request(path, body=None):
    req = Request(BASE + path)
    if body is not None:
        req.add_header("Content-Type", "application/json")
        req.data = json.dumps(body).encode()
    with urlopen(req, timeout=10) as response:
        assert response.status == (200 if body is None else 201)
        return response.read()


def verify_service():
    assert os.getuid() != 0
    db = Path(os.environ["PARKING_DATABASE_PATH"])
    assert db.is_file() and os.access(db, os.W_OK) and os.access(db.parent, os.W_OK)
    assert json.loads(request("/health")) == {"status": "ok"}
    docs = request("/docs")
    assert b"SwaggerUIBundle" in docs and b"Parking services" in docs
    assert b"redoc" in request("/redoc").lower()
    schema = OpenAPI.model_validate_json(request("/openapi.json"))
    assert schema.info.version == "1.0.0"
    for path in schema.paths.values():
        PathItem.model_validate(path)
    assert "post" in schema.paths["/bookings/{booking_id}/cancel"]


def write_booking():
    window = json.loads(request("/windows", {
        "ground_code": "NLK", "date": str(date.today() + timedelta(days=7)),
        "start_time": "06:00:00", "capacity": 10,
    }))
    assert window["remaining"] == 10
    booking = json.loads(request(f"/windows/{window['id']}/bookings", {
        "name": "Test Pilgrim", "phone": "9000000001", "vehicles": ["KL11AB1234"],
    }))
    assert booking["status"] == "ACTIVE" and booking["receipt"].endswith("/000001")
    return booking


if __name__ == "__main__":
    verify_service()
    # Compare the complete booking after container replacement.
    expected = Path(os.environ["PARKING_DATABASE_PATH"]).with_suffix(".ci.json")
    if sys.argv[1:] == ["--read-back"]:
        booking = json.loads(expected.read_text())
        assert json.loads(request(f"/bookings/{booking['id']}")) == booking
        window = json.loads(request(f"/windows/{booking['window_id']}"))
        assert window["remaining"] == 9 and window["sold"] == 1
    else:
        expected.write_text(json.dumps(write_booking()))
    print("Parking service checks passed")
