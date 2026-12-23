"""Acceptance tests for parking windows and bookings."""

import sqlite3
from datetime import datetime, timedelta

from app.services import KOLKATA

WINDOW = {
    "ground_code": " nlk ",
    "date": "2026-04-10",
    "start_time": "06:00",
    "capacity": 10,
}

BOOKING = {
    "name": " Asha Nair ",
    "phone": " 9876543210 ",
    "vehicles": ["kl01ab1001", " kl 01 ab 1002 ", "KL01AB1003"],
}


def assert_error(response, status_code: int, code: str) -> None:
    assert response.status_code == status_code
    body = response.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message"}
    assert body["error"]["code"] == code
    assert isinstance(body["error"]["message"], str)
    assert body["error"]["message"]


def test_three_vehicles_leave_seven_and_eight_more_are_rejected(client) -> None:
    created = client.post("/windows", json=WINDOW)
    assert created.status_code == 201
    window = created.json()
    assert window["ground_code"] == "NLK"
    assert window["date"] == "2026-04-10"
    assert window["start_time"] == "06:00:00"
    assert window["capacity"] == 10
    assert window["sold"] == 0
    assert window["remaining"] == 10
    window_id = window["id"]

    booked = client.post(f"/windows/{window_id}/bookings", json=BOOKING)
    assert booked.status_code == 201
    booking = booked.json()
    assert booking["name"] == "Asha Nair"
    assert booking["phone"] == "9876543210"
    assert booking["vehicles"] == ["KL01AB1001", "KL 01 AB 1002", "KL01AB1003"]
    assert booking["spaces"] == 3
    assert booking["window_id"] == window_id
    created_at = datetime.fromisoformat(booking["created_at"])
    assert created_at.tzinfo is not None
    assert created_at.utcoffset() == timedelta(hours=5, minutes=30)
    assert abs((created_at - datetime.now(KOLKATA)).total_seconds()) < 5

    fetched_window = client.get(f"/windows/{window_id}")
    assert fetched_window.status_code == 200
    assert fetched_window.json()["sold"] == 3
    assert fetched_window.json()["remaining"] == 7

    fetched_booking = client.get(f"/bookings/{booking['id']}")
    assert fetched_booking.status_code == 200
    assert fetched_booking.json() == booking

    rejected = client.post(
        f"/windows/{window_id}/bookings",
        json={
            "name": "Ravi Menon",
            "phone": "+91 98470 11111",
            "vehicles": [f"KL07BB{index:04d}" for index in range(8)],
        },
    )
    assert_error(rejected, 409, "insufficient_capacity")

    unchanged = client.get(f"/windows/{window_id}")
    assert unchanged.json()["sold"] == 3
    assert unchanged.json()["remaining"] == 7
    assert client.get(f"/bookings/{booking['id']}").json() == booking

    connection = sqlite3.connect(client.database_path)
    try:
        assert connection.execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM booking_vehicles").fetchone()[0] == 3
        assert connection.execute("SELECT sold FROM parking_windows").fetchone()[0] == 3
    finally:
        connection.close()


def test_invalid_values_use_the_error_shape(client) -> None:
    invalid_windows = [
        {**WINDOW, "capacity": 0},
        {**WINDOW, "capacity": -5},
        {**WINDOW, "capacity": 1.5},
        {**WINDOW, "ground_code": "   "},
        {**WINDOW, "date": "2026-02-31"},
        {**WINDOW, "start_time": "25:00"},
        {**WINDOW, "start_time": "06:00:00+05:30"},
        {key: value for key, value in WINDOW.items() if key != "capacity"},
    ]
    for payload in invalid_windows:
        assert_error(client.post("/windows", json=payload), 422, "validation_error")

    created = client.post("/windows", json=WINDOW)
    assert created.status_code == 201
    window_id = created.json()["id"]

    invalid_bookings = [
        {**BOOKING, "name": "   "},
        {**BOOKING, "phone": "12345"},
        {**BOOKING, "phone": "98ab543210"},
        {**BOOKING, "vehicles": []},
        {**BOOKING, "vehicles": ["  "]},
        {**BOOKING, "vehicles": ["kl01ab1", "KL01AB1"]},
        {key: value for key, value in BOOKING.items() if key != "phone"},
    ]
    for payload in invalid_bookings:
        assert_error(
            client.post(f"/windows/{window_id}/bookings", json=payload),
            422,
            "validation_error",
        )

    assert client.get(f"/windows/{window_id}").json()["sold"] == 0


def test_one_window_accepts_a_new_vehicle_and_rejects_a_repeat(client) -> None:
    client.app.state.clock = lambda: datetime(2026, 4, 1, 10, 0, tzinfo=KOLKATA)
    assert client.post("/windows", json=WINDOW).status_code == 201
    other = client.post("/windows", json={**WINDOW, "date": "2026-04-11"})
    assert other.status_code == 201
    first = client.post(
        "/windows/1/bookings",
        json={
            "name": "Asha Nair",
            "phone": "9876543210",
            "vehicles": ["kl01ab1001", "KL01AB1002"],
        },
        headers={"Idempotency-Key": "asha-vehicles"},
    )
    assert first.status_code == 201
    replay = client.post(
        "/windows/1/bookings",
        json={
            "name": "Asha Nair",
            "phone": "9876543210",
            "vehicles": ["kl01ab1001", "KL01AB1002"],
        },
        headers={"Idempotency-Key": "asha-vehicles"},
    )
    assert replay.json() == first.json()

    overlap = client.post(
        "/windows/1/bookings",
        json={
            "name": "Ravi Menon",
            "phone": "9847011111",
            "vehicles": ["KL09ZZ0001", "kl01ab1002", "KL01AB1001"],
        },
        headers={"Idempotency-Key": "ravi-overlap"},
    )
    assert_error(overlap, 409, "vehicle_already_booked")
    assert overlap.json()["error"]["message"] == (
        "Vehicles KL01AB1002, KL01AB1001 are already booked."
    )

    fresh = client.post(
        "/windows/1/bookings",
        json={
            "name": "Ravi Menon",
            "phone": "9847011111",
            "vehicles": ["KL09ZZ0001"],
        },
        headers={"Idempotency-Key": "ravi-fresh"},
    )
    assert fresh.status_code == 201
    other_day = client.post(
        f"/windows/{other.json()['id']}/bookings",
        json={
            "name": "Asha Nair",
            "phone": "9876543210",
            "vehicles": ["KL01AB1001"],
        },
        headers={"Idempotency-Key": "asha-other-day"},
    )
    assert_error(other_day, 409, "vehicle_already_booked")
    assert other_day.json()["error"]["message"] == "Vehicle KL01AB1001 is already booked."
    assert client.get("/windows/1").json()["sold"] == 3
    assert client.get(f"/windows/{other.json()['id']}").json()["sold"] == 0
    connection = sqlite3.connect(client.database_path)
    try:
        assert connection.execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 2
        assert connection.execute(
            "SELECT last_value FROM receipt_counters"
        ).fetchone()[0] == 2
    finally:
        connection.close()

    cancelled = client.post(f"/bookings/{first.json()['id']}/cancel")
    assert cancelled.status_code == 200
    again = client.post(
        "/windows/1/bookings",
        json={
            "name": "Meera Das",
            "phone": "9000000003",
            "vehicles": ["KL01AB1001"],
        },
        headers={"Idempotency-Key": "meera-after-cancel"},
    )
    assert again.status_code == 201
    assert client.get("/windows/1").json()["sold"] == 2


def test_duplicate_window_is_a_conflict(client) -> None:
    assert client.post("/windows", json=WINDOW).status_code == 201
    duplicate = client.post(
        "/windows",
        json={**WINDOW, "ground_code": "nlk", "capacity": 4, "start_time": "06:00:00"},
    )
    assert_error(duplicate, 409, "window_already_exists")


def test_missing_window_and_booking(client) -> None:
    assert_error(client.get("/windows/999"), 404, "window_not_found")
    assert_error(client.get("/bookings/999"), 404, "booking_not_found")
    assert_error(
        client.post(
            "/windows/999/bookings",
            json={
                "name": "Asha Nair",
                "phone": "9876543210",
                "vehicles": ["KL01AB1001"],
            },
        ),
        404,
        "window_not_found",
    )
    assert_error(client.get("/missing"), 404, "not_found")


def test_malformed_json_and_wrong_method_keep_the_error_shape(client) -> None:
    malformed = client.post(
        "/windows",
        content=b"{",
        headers={"content-type": "application/json"},
    )
    assert_error(malformed, 400, "invalid_json")

    rejected = client.request("PUT", "/windows/1")
    assert_error(rejected, 405, "method_not_allowed")


def test_unexpected_failure_does_not_leak_internals(client, monkeypatch) -> None:
    def explode(*_args, **_kwargs):
        raise RuntimeError("secret disk path /tmp/hidden")

    monkeypatch.setattr("app.routes.create_window", explode)
    response = client.post("/windows", json=WINDOW)
    assert_error(response, 500, "internal_error")
    assert response.json()["error"]["message"] == "An unexpected error occurred."
    assert "secret" not in response.text
    assert "Traceback" not in response.text
