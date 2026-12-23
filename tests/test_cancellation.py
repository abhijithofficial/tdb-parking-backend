"""Cancellation releases a booking's spaces once and then stays unchanged."""

import asyncio
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest

from app.main import create_app
from app.services import KOLKATA

WINDOW = {
    "ground_code": "nlk",
    "date": "2026-07-01",
    "start_time": "06:00",
    "capacity": 3,
}

THREE_VEHICLES = ["kl01ab1001", "kl01ab1002", "kl01ab1003"]
START = datetime(2026, 7, 1, 6, 0, tzinfo=KOLKATA)


class MovingClock:
    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    def __call__(self) -> datetime:
        return self.moment


def test_cancelling_a_full_booking_releases_its_spaces_once(client) -> None:
    clock = MovingClock(START - timedelta(seconds=1))
    client.app.state.clock = clock
    window_id = client.post("/windows", json=WINDOW).json()["id"]
    headers = {"Idempotency-Key": "asha-three"}
    created = client.post(
        f"/windows/{window_id}/bookings",
        json={
            "name": "Asha Nair",
            "phone": "9876543210",
            "vehicles": THREE_VEHICLES,
        },
        headers=headers,
    )
    assert created.status_code == 201
    booking = created.json()
    assert booking["status"] == "ACTIVE"
    assert booking["spaces"] == 3
    assert client.get(f"/windows/{window_id}").json()["sold"] == 3

    blocked = client.post(
        f"/windows/{window_id}/bookings",
        json={"name": "Ravi Menon", "phone": "9847011111", "vehicles": ["KL07BB0001"]},
    )
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "insufficient_capacity"

    cancelled = client.post(f"/bookings/{booking['id']}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "CANCELLED"
    assert cancelled.json()["spaces"] == 3
    assert cancelled.json()["vehicles"] == ["KL01AB1001", "KL01AB1002", "KL01AB1003"]
    assert client.get(f"/bookings/{booking['id']}").json() == cancelled.json()
    assert client.get(f"/windows/{window_id}").json()["sold"] == 0
    assert client.get(f"/windows/{window_id}").json()["remaining"] == 3

    replacement = client.post(
        f"/windows/{window_id}/bookings",
        json={
            "name": "Ravi Menon",
            "phone": "9847011111",
            "vehicles": ["KL07BB0001", "KL07BB0002", "KL07BB0003"],
        },
    )
    assert replacement.status_code == 201
    assert replacement.json()["status"] == "ACTIVE"
    assert client.get(f"/windows/{window_id}").json()["sold"] == 3

    clock.moment = START
    repeated = client.post(f"/bookings/{booking['id']}/cancel")
    assert repeated.status_code == 200
    assert repeated.content == cancelled.content
    assert client.get(f"/windows/{window_id}").json()["sold"] == 3
    assert client.get(f"/bookings/{replacement.json()['id']}").json()["status"] == "ACTIVE"

    replay = client.post(
        f"/windows/{window_id}/bookings",
        json={
            "name": "Asha Nair",
            "phone": "9876543210",
            "vehicles": THREE_VEHICLES,
        },
        headers=headers,
    )
    assert replay.status_code == 201
    assert replay.content == created.content
    assert replay.json()["status"] == "ACTIVE"
    assert client.get(f"/bookings/{booking['id']}").json()["status"] == "CANCELLED"
    assert client.get(f"/windows/{window_id}").json()["sold"] == 3

    connection = sqlite3.connect(client.database_path)
    try:
        assert connection.execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 2
        assert connection.execute(
            "SELECT COUNT(*) FROM booking_vehicles WHERE booking_id = ?",
            (booking["id"],),
        ).fetchone()[0] == 3
    finally:
        connection.close()


@pytest.mark.parametrize(
    ("offset", "status_code", "code"),
    [
        (timedelta(seconds=-1), 200, None),
        (timedelta(0), 409, "window_started"),
        (timedelta(seconds=1), 409, "window_started"),
    ],
)
def test_active_cancellation_follows_the_window_start(
    client,
    offset: timedelta,
    status_code: int,
    code: str | None,
) -> None:
    client.app.state.clock = lambda: START + offset
    window_id = client.post("/windows", json=WINDOW).json()["id"]
    created = client.post(
        f"/windows/{window_id}/bookings",
        json={"name": "Asha Nair", "phone": "9876543210", "vehicles": ["KL01AB1001"]},
    )
    assert created.status_code == 201
    booking_id = created.json()["id"]

    cancelled = client.post(f"/bookings/{booking_id}/cancel")
    assert cancelled.status_code == status_code
    window = client.get(f"/windows/{window_id}").json()
    current = client.get(f"/bookings/{booking_id}").json()
    if status_code == 200:
        assert cancelled.json()["status"] == "CANCELLED"
        assert current["status"] == "CANCELLED"
        assert window["sold"] == 0
    else:
        assert cancelled.json()["error"]["code"] == code
        assert current["status"] == "ACTIVE"
        assert window["sold"] == 1


def test_missing_booking_cannot_be_cancelled(client) -> None:
    missing = client.post("/bookings/999/cancel")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "booking_not_found"


def test_two_concurrent_cancellations_release_once(tmp_path: Path) -> None:
    database_path = tmp_path / "parking.db"
    asyncio.run(_cancel_together(database_path))


async def _cancel_together(database_path: Path) -> None:
    clock = lambda: START - timedelta(seconds=1)
    app_a = create_app(database_path, clock)
    app_b = create_app(database_path, clock)
    transport_a = httpx.ASGITransport(app=app_a, raise_app_exceptions=False)
    transport_b = httpx.ASGITransport(app=app_b, raise_app_exceptions=False)
    async with (
        httpx.AsyncClient(transport=transport_a, base_url="http://instance-a") as client_a,
        httpx.AsyncClient(transport=transport_b, base_url="http://instance-b") as client_b,
    ):
        created = await client_a.post("/windows", json=WINDOW)
        assert created.status_code == 201, created.text
        window_id = created.json()["id"]
        booked = await client_a.post(
            f"/windows/{window_id}/bookings",
            json={
                "name": "Asha Nair",
                "phone": "9876543210",
                "vehicles": THREE_VEHICLES,
            },
        )
        assert booked.status_code == 201, booked.text
        booking_id = booked.json()["id"]
        release = asyncio.Event()
        arrived = asyncio.Event()
        waiting = 0

        async def cancel(index: int) -> httpx.Response:
            nonlocal waiting
            waiting += 1
            if waiting == 2:
                arrived.set()
            await release.wait()
            client = client_a if index == 0 else client_b
            return await client.post(f"/bookings/{booking_id}/cancel")

        tasks = [asyncio.create_task(cancel(index)) for index in range(2)]
        await arrived.wait()
        release.set()
        responses = list(await asyncio.gather(*tasks))

    assert [response.status_code for response in responses] == [200, 200]
    assert len({response.content for response in responses}) == 1
    assert responses[0].json()["status"] == "CANCELLED"
    assert responses[0].json()["spaces"] == 3

    connection = sqlite3.connect(database_path)
    try:
        assert connection.execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 1
        assert connection.execute("SELECT status FROM bookings").fetchone()[0] == "CANCELLED"
        assert connection.execute("SELECT sold FROM parking_windows").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM booking_vehicles").fetchone()[0] == 3
    finally:
        connection.close()


def test_existing_rows_gain_active_status_without_a_wipe(tmp_path: Path) -> None:
    database_path = tmp_path / "legacy.db"
    connection = sqlite3.connect(database_path)
    try:
        connection.executescript(
            """
            CREATE TABLE parking_windows (
                id INTEGER PRIMARY KEY,
                ground_code TEXT NOT NULL,
                service_date TEXT NOT NULL,
                start_time TEXT NOT NULL,
                capacity INTEGER NOT NULL,
                sold INTEGER NOT NULL
            );
            CREATE TABLE bookings (
                id INTEGER PRIMARY KEY,
                window_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                phone TEXT NOT NULL,
                spaces INTEGER NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE booking_vehicles (
                id INTEGER PRIMARY KEY,
                booking_id INTEGER NOT NULL,
                registration TEXT NOT NULL
            );
            """
        )
        connection.execute(
            """
            INSERT INTO parking_windows (
                ground_code, service_date, start_time, capacity, sold
            ) VALUES ('NLK', '2026-07-01', '06:00:00', 3, 3)
            """
        )
        connection.execute(
            """
            INSERT INTO bookings (window_id, name, phone, spaces, created_at)
            VALUES (1, 'Asha Nair', '9876543210', 3, '2026-07-01T05:00:00+05:30')
            """
        )
        connection.executemany(
            "INSERT INTO booking_vehicles (booking_id, registration) VALUES (1, ?)",
            [("KL01AB1001",), ("KL01AB1002",), ("KL01AB1003",)],
        )
        connection.commit()
    finally:
        connection.close()

    app = create_app(database_path, lambda: START - timedelta(seconds=1))
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)

    async def read() -> httpx.Response:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get("/bookings/1")

    fetched = asyncio.run(read())
    assert fetched.status_code == 200
    assert fetched.json()["status"] == "ACTIVE"
    assert fetched.json()["name"] == "Asha Nair"
    assert fetched.json()["spaces"] == 3
    assert fetched.json()["vehicles"] == ["KL01AB1001", "KL01AB1002", "KL01AB1003"]

    connection = sqlite3.connect(database_path)
    try:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(bookings)")}
        assert "status" in columns
        assert connection.execute("SELECT sold FROM parking_windows").fetchone()[0] == 3
        assert connection.execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 1
    finally:
        connection.close()
