"""Two app instances share one on-disk database and must not overbook."""

import asyncio
import sqlite3
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from app.main import create_app
from app.receipts import financial_year
from app.services import KOLKATA

REQUESTS = 50
CAPACITY = 10

WINDOW = {
    "ground_code": "nlk",
    "date": "2026-06-01",
    "start_time": "06:00",
    "capacity": CAPACITY,
}


@pytest.mark.parametrize("attempt", [1, 2, 3])
def test_two_instances_accept_exactly_ten_of_fifty(tmp_path: Path, attempt: int) -> None:
    database_path = tmp_path / f"parking-{attempt}.db"
    asyncio.run(_book_from_two_instances(database_path, attempt))


async def _book_from_two_instances(database_path: Path, attempt: int) -> None:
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
            if waiting == REQUESTS:
                arrived.set()
            await release.wait()
            client = client_a if index % 2 == 0 else client_b
            return await client.post(
                f"/windows/{window_id}/bookings",
                json={
                    "name": f"Pilgrim {index}",
                    "phone": "9876543210",
                    "vehicles": [f"KL07P{attempt}{index:04d}"],
                },
            )

        tasks = [asyncio.create_task(book(index)) for index in range(REQUESTS)]
        await arrived.wait()
        release.set()
        responses = list(await asyncio.gather(*tasks))

        created_responses = [response for response in responses if response.status_code == 201]
        rejected_responses = [response for response in responses if response.status_code == 409]
        other = [
            (response.status_code, response.text)
            for response in responses
            if response.status_code not in {201, 409}
        ]
        assert other == []
        assert len(created_responses) == CAPACITY
        assert len(rejected_responses) == REQUESTS - CAPACITY
        assert all(
            response.json()["error"]["code"] == "insufficient_capacity"
            for response in rejected_responses
        )

        fetched = await client_b.get(f"/windows/{window_id}")
        assert fetched.status_code == 200
        assert fetched.json()["sold"] == CAPACITY
        assert fetched.json()["remaining"] == 0
        receipts = [response.json()["receipt"] for response in created_responses]
        assert sorted(receipts) == _expected_receipts()

    _assert_persisted(database_path, window_id)


def _assert_persisted(database_path: Path, window_id: int) -> None:
    connection = sqlite3.connect(database_path)
    try:
        sold = connection.execute(
            "SELECT sold FROM parking_windows WHERE id = ?",
            (window_id,),
        ).fetchone()[0]
        bookings = connection.execute("SELECT COUNT(*) FROM bookings").fetchone()[0]
        spaces = connection.execute("SELECT COALESCE(SUM(spaces), 0) FROM bookings").fetchone()[0]
        vehicles = connection.execute("SELECT COUNT(*) FROM booking_vehicles").fetchone()[0]
        stored_receipts = {
            row[0] for row in connection.execute("SELECT receipt FROM bookings")
        }
    finally:
        connection.close()
    assert sold == CAPACITY
    assert bookings == CAPACITY
    assert spaces == CAPACITY
    assert vehicles == CAPACITY
    assert stored_receipts == set(_expected_receipts())


def _expected_receipts() -> list[str]:
    year = financial_year(datetime.now(KOLKATA))
    return [f"NLK/{year}/{number:06d}" for number in range(1, CAPACITY + 1)]
