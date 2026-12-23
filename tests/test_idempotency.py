"""Retries of one booking must not take a second set of spaces."""

import asyncio
import sqlite3
from pathlib import Path

import httpx

from app.main import create_app

WINDOW = {
    "ground_code": "nlk",
    "date": "2026-07-01",
    "start_time": "06:00",
    "capacity": 10,
}

BOOKING = {
    "name": "Asha Nair",
    "phone": "9876543210",
    "vehicles": ["kl01ab1001", "kl01ab1002"],
}


def test_retry_returns_the_original_creation_and_debits_once(client) -> None:
    created = client.post("/windows", json={**WINDOW, "capacity": 1})
    assert created.status_code == 201
    window_id = created.json()["id"]
    headers = {"Idempotency-Key": " last-space "}
    payload = {
        "name": " Asha Nair ",
        "phone": " 9876543210 ",
        "vehicles": [" kl01ab1001 "],
    }

    first = client.post(f"/windows/{window_id}/bookings", json=payload, headers=headers)
    second = client.post(
        f"/windows/{window_id}/bookings",
        json={
            "name": "Asha Nair",
            "phone": "9876543210",
            "vehicles": ["KL01AB1001"],
        },
        headers={"Idempotency-Key": "last-space"},
    )

    assert first.status_code == 201
    assert second.status_code == 201
    assert second.content == first.content
    assert first.json()["spaces"] == 1
    assert first.json()["vehicles"] == ["KL01AB1001"]

    window = client.get(f"/windows/{window_id}")
    assert window.json()["sold"] == 1
    assert window.json()["remaining"] == 0
    booking = client.get(f"/bookings/{first.json()['id']}")
    assert booking.json() == first.json()

    blocked = client.post(
        f"/windows/{window_id}/bookings",
        json={"name": "Ravi Menon", "phone": "9847011111", "vehicles": ["KL07BB0001"]},
    )
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "insufficient_capacity"
    again = client.post(f"/windows/{window_id}/bookings", json=payload, headers=headers)
    assert again.content == first.content
    _assert_one_debit(client.database_path, spaces=1)


def test_same_key_with_a_different_request_conflicts(client) -> None:
    window_id = client.post("/windows", json=WINDOW).json()["id"]
    other_window = client.post(
        "/windows",
        json={**WINDOW, "date": "2026-07-02"},
    ).json()["id"]
    headers = {"Idempotency-Key": "asha-order"}
    first = client.post(f"/windows/{window_id}/bookings", json=BOOKING, headers=headers)
    assert first.status_code == 201

    reversed_vehicles = client.post(
        f"/windows/{window_id}/bookings",
        json={**BOOKING, "vehicles": ["kl01ab1002", "kl01ab1001"]},
        headers=headers,
    )
    assert reversed_vehicles.status_code == 409
    assert reversed_vehicles.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

    other_window_response = client.post(
        f"/windows/{other_window}/bookings",
        json=BOOKING,
        headers=headers,
    )
    assert other_window_response.status_code == 409
    assert other_window_response.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

    assert client.get(f"/windows/{window_id}").json()["sold"] == 2
    assert client.get(f"/windows/{other_window}").json()["sold"] == 0
    _assert_one_debit(client.database_path, spaces=2)


def test_a_failed_attempt_is_not_cached(client) -> None:
    window_id = client.post("/windows", json={**WINDOW, "capacity": 1}).json()["id"]
    headers = {"Idempotency-Key": "try-again"}
    rejected = client.post(
        f"/windows/{window_id}/bookings",
        json={**BOOKING, "vehicles": ["kl01ab1001", "kl01ab1002"]},
        headers=headers,
    )
    assert rejected.status_code == 409
    assert rejected.json()["error"]["code"] == "insufficient_capacity"

    created = client.post(
        f"/windows/{window_id}/bookings",
        json={**BOOKING, "vehicles": ["kl01ab1001"]},
        headers=headers,
    )
    assert created.status_code == 201
    assert client.get(f"/windows/{window_id}").json()["sold"] == 1
    _assert_one_debit(client.database_path, spaces=1)


def test_calls_without_a_key_are_new_bookings(client) -> None:
    window_id = client.post("/windows", json=WINDOW).json()["id"]
    first = client.post(f"/windows/{window_id}/bookings", json=BOOKING)
    second = client.post(
        f"/windows/{window_id}/bookings",
        json={**BOOKING, "vehicles": ["kl07bb0001", "kl07bb0002"]},
    )
    repeat = client.post(f"/windows/{window_id}/bookings", json=BOOKING)
    blank = client.post(
        f"/windows/{window_id}/bookings",
        json=BOOKING,
        headers={"Idempotency-Key": "   "},
    )
    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["id"] != second.json()["id"]
    assert repeat.status_code == 409
    assert repeat.json()["error"]["code"] == "vehicle_already_booked"
    assert blank.status_code == 422
    assert blank.json()["error"]["code"] == "validation_error"
    assert client.get(f"/windows/{window_id}").json()["sold"] == 4


def test_concurrent_identical_requests_debit_once(tmp_path: Path) -> None:
    database_path = tmp_path / "parking.db"
    asyncio.run(_retry_together(database_path))


async def _retry_together(database_path: Path) -> None:
    app_a = create_app(database_path)
    app_b = create_app(database_path)
    transport_a = httpx.ASGITransport(app=app_a, raise_app_exceptions=False)
    transport_b = httpx.ASGITransport(app=app_b, raise_app_exceptions=False)
    async with (
        httpx.AsyncClient(transport=transport_a, base_url="http://instance-a") as client_a,
        httpx.AsyncClient(transport=transport_b, base_url="http://instance-b") as client_b,
    ):
        created = await client_a.post("/windows", json=WINDOW)
        assert created.status_code == 201, created.text
        window_id = created.json()["id"]
        release = asyncio.Event()
        arrived = asyncio.Event()
        waiting = 0

        async def book(index: int) -> httpx.Response:
            nonlocal waiting
            waiting += 1
            if waiting == 10:
                arrived.set()
            await release.wait()
            client = client_a if index % 2 == 0 else client_b
            return await client.post(
                f"/windows/{window_id}/bookings",
                json=BOOKING,
                headers={"Idempotency-Key": "shared-retry"},
            )

        tasks = [asyncio.create_task(book(index)) for index in range(10)]
        await arrived.wait()
        release.set()
        responses = list(await asyncio.gather(*tasks))

    assert [response.status_code for response in responses] == [201] * 10
    assert len({response.content for response in responses}) == 1
    _assert_one_debit(str(database_path), spaces=2)


def _assert_one_debit(database_path: str, spaces: int) -> None:
    connection = sqlite3.connect(database_path)
    try:
        bookings = connection.execute("SELECT COUNT(*) FROM bookings").fetchone()[0]
        debited = connection.execute(
            "SELECT COALESCE(SUM(spaces), 0) FROM bookings"
        ).fetchone()[0]
        keys = connection.execute("SELECT COUNT(*) FROM idempotency_keys").fetchone()[0]
        sold = connection.execute("SELECT COALESCE(SUM(sold), 0) FROM parking_windows").fetchone()[0]
    finally:
        connection.close()
    assert bookings == 1
    assert debited == spaces
    assert sold == spaces
    assert keys == 1
