"""Receipt numbers follow the server clock, the ground, and one counter."""

import asyncio
import json
import sqlite3
from datetime import datetime
from pathlib import Path

import httpx

from app.main import create_app
from app.receipts import financial_year
from app.services import KOLKATA

WINDOW = {
    "ground_code": "nlk",
    "date": "2027-12-01",
    "start_time": "06:00",
    "capacity": 5,
}

MARCH = datetime(2027, 3, 31, 23, 59, 59, tzinfo=KOLKATA)
APRIL = datetime(2027, 4, 1, 0, 0, tzinfo=KOLKATA)


def test_a_slash_in_the_ground_code_is_rejected(client) -> None:
    rejected = client.post("/windows", json={**WINDOW, "ground_code": "nl/k"})
    assert rejected.status_code == 422
    assert rejected.json()["error"]["code"] == "validation_error"
    create_app(client.database_path, lambda: MARCH)
    connection = sqlite3.connect(client.database_path)
    try:
        assert connection.execute("SELECT COUNT(*) FROM parking_windows").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 0
    finally:
        connection.close()


def test_financial_year_changes_at_april_in_kolkata() -> None:
    assert financial_year(MARCH) == "2026-27"
    assert financial_year(APRIL) == "2027-28"


def test_same_window_crosses_the_financial_year_with_the_server_clock(client) -> None:
    clock = _Clock(MARCH)
    client.app.state.clock = clock
    window_id = client.post("/windows", json=WINDOW).json()["id"]
    first = _book(client, window_id, "KL01AB1001")
    clock.moment = APRIL
    second = _book(client, window_id, "KL01AB1002")

    assert first["receipt"] == "NLK/2026-27/000001"
    assert second["receipt"] == "NLK/2027-28/000001"
    assert first["created_at"].startswith("2027-03-31T23:59:59")
    assert second["created_at"].startswith("2027-04-01T00:00:00")
    assert client.get(f"/bookings/{first['id']}").json()["receipt"] == first["receipt"]
    assert client.get(f"/bookings/{second['id']}").json()["receipt"] == second["receipt"]


def test_each_ground_has_its_own_sequence(client) -> None:
    client.app.state.clock = lambda: MARCH
    nlk = client.post("/windows", json=WINDOW).json()["id"]
    sbk = client.post("/windows", json={**WINDOW, "ground_code": " sbk "}).json()["id"]
    assert _book(client, nlk, "KL01AB1001")["receipt"] == "NLK/2026-27/000001"
    assert _book(client, sbk, "KL01AB2001")["receipt"] == "SBK/2026-27/000001"
    assert _book(client, nlk, "KL01AB1002")["receipt"] == "NLK/2026-27/000002"


def test_one_ground_shares_a_sequence_across_windows(client) -> None:
    client.app.state.clock = lambda: MARCH
    first_window = client.post("/windows", json=WINDOW).json()["id"]
    second_window = client.post(
        "/windows",
        json={**WINDOW, "date": "2027-12-02"},
    ).json()["id"]
    assert _book(client, first_window, "KL01AB1001")["receipt"] == "NLK/2026-27/000001"
    assert _book(client, second_window, "KL01AB1002")["receipt"] == "NLK/2026-27/000002"


def test_a_retry_keeps_the_original_receipt(client) -> None:
    client.app.state.clock = lambda: MARCH
    window_id = client.post("/windows", json=WINDOW).json()["id"]
    headers = {"Idempotency-Key": "asha-receipt"}
    body = {"name": "Asha Nair", "phone": "9876543210", "vehicles": ["KL01AB1001"]}
    first = client.post(f"/windows/{window_id}/bookings", json=body, headers=headers)
    second = client.post(f"/windows/{window_id}/bookings", json=body, headers=headers)
    assert first.status_code == 201
    assert second.content == first.content
    assert first.json()["receipt"] == "NLK/2026-27/000001"
    assert client.get(f"/windows/{window_id}").json()["sold"] == 1
    connection = sqlite3.connect(client.database_path)
    try:
        assert connection.execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 1
        assert connection.execute(
            "SELECT last_value FROM receipt_counters"
        ).fetchone()[0] == 1
    finally:
        connection.close()


def test_cancellation_keeps_the_receipt_and_the_next_number_continues(client) -> None:
    client.app.state.clock = lambda: MARCH
    window_id = client.post("/windows", json=WINDOW).json()["id"]
    first = _book(client, window_id, "KL01AB1001")
    cancelled = client.post(f"/bookings/{first['id']}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["receipt"] == "NLK/2026-27/000001"
    second = _book(client, window_id, "KL01AB1002")
    assert second["receipt"] == "NLK/2026-27/000002"
    assert client.get(f"/bookings/{first['id']}").json()["receipt"] == "NLK/2026-27/000001"
    assert client.get(f"/bookings/{first['id']}").json()["status"] == "CANCELLED"


def test_a_failure_after_the_counter_increment_leaves_no_gap(client) -> None:
    client.app.state.clock = lambda: MARCH
    window_id = client.post("/windows", json=WINDOW).json()["id"]
    assert _book(client, window_id, "KL01AB1001")["receipt"] == "NLK/2026-27/000001"
    connection = sqlite3.connect(client.database_path)
    try:
        connection.execute(
            """
            CREATE TRIGGER force_receipt_failure BEFORE INSERT ON bookings
            BEGIN
                SELECT RAISE(ABORT, 'forced failure after receipt');
            END
            """
        )
        connection.commit()
    finally:
        connection.close()

    failed = client.post(
        f"/windows/{window_id}/bookings",
        json={"name": "Ravi Menon", "phone": "9847011111", "vehicles": ["KL07BB0001"]},
    )
    assert failed.status_code == 500
    connection = sqlite3.connect(client.database_path)
    try:
        connection.execute("DROP TRIGGER force_receipt_failure")
        connection.commit()
        assert connection.execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 1
        assert connection.execute("SELECT sold FROM parking_windows").fetchone()[0] == 1
        assert connection.execute(
            "SELECT last_value FROM receipt_counters"
        ).fetchone()[0] == 1
    finally:
        connection.close()

    assert _book(client, window_id, "KL01AB1002")["receipt"] == "NLK/2026-27/000002"


def test_existing_bookings_are_numbered_in_creation_order(tmp_path: Path) -> None:
    database_path = tmp_path / "legacy.db"
    _write_legacy_database(database_path)
    app = create_app(database_path, lambda: datetime(2027, 3, 31, 12, 0, tzinfo=KOLKATA))
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)

    async def read(booking_id: int) -> httpx.Response:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get(f"/bookings/{booking_id}")

    march_booking = asyncio.run(read(2))
    april_booking = asyncio.run(read(1))
    other_ground = asyncio.run(read(3))
    assert march_booking.json()["receipt"] == "NLK/2026-27/000001"
    assert march_booking.json()["status"] == "CANCELLED"
    assert april_booking.json()["receipt"] == "NLK/2027-28/000001"
    assert other_ground.json()["receipt"] == "SBK/2026-27/000001"

    connection = sqlite3.connect(database_path)
    try:
        replay = connection.execute(
            "SELECT response_body FROM idempotency_keys WHERE booking_id = 2"
        ).fetchone()[0]
        assert json.loads(replay)["receipt"] == "NLK/2026-27/000001"
        assert json.loads(replay)["status"] == "ACTIVE"
        assert connection.execute("SELECT name FROM bookings WHERE id = 2").fetchone()[0] == "Asha Nair"
        counters = {
            (row[0], row[1]): row[2]
            for row in connection.execute(
                "SELECT ground_code, financial_year, last_value FROM receipt_counters"
            )
        }
    finally:
        connection.close()
    assert counters == {
        ("NLK", "2026-27"): 1,
        ("NLK", "2027-28"): 1,
        ("SBK", "2026-27"): 1,
    }

    create_app(database_path, lambda: MARCH)
    connection = sqlite3.connect(database_path)
    try:
        again = {
            row[0]: row[1]
            for row in connection.execute("SELECT id, receipt FROM bookings")
        }
    finally:
        connection.close()
    assert again == {
        1: "NLK/2027-28/000001",
        2: "NLK/2026-27/000001",
        3: "SBK/2026-27/000001",
    }

    later = create_app(database_path, lambda: MARCH)
    later_transport = httpx.ASGITransport(app=later, raise_app_exceptions=False)

    async def book_later() -> httpx.Response:
        async with httpx.AsyncClient(transport=later_transport, base_url="http://test") as client:
            return await client.post(
                "/windows/1/bookings",
                json={"name": "Ravi Menon", "phone": "9847011111", "vehicles": ["KL07BB0001"]},
            )

    booked = asyncio.run(book_later())
    assert booked.status_code == 201
    assert booked.json()["receipt"] == "NLK/2026-27/000002"


class _Clock:
    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    def __call__(self) -> datetime:
        return self.moment


def _book(client, window_id: int, registration: str) -> dict:
    response = client.post(
        f"/windows/{window_id}/bookings",
        json={"name": "Asha Nair", "phone": "9876543210", "vehicles": [registration]},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _write_legacy_database(database_path: Path) -> None:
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
                created_at TEXT NOT NULL,
                status TEXT NOT NULL
            );
            CREATE TABLE booking_vehicles (
                id INTEGER PRIMARY KEY,
                booking_id INTEGER NOT NULL,
                registration TEXT NOT NULL
            );
            CREATE TABLE idempotency_keys (
                idempotency_key TEXT PRIMARY KEY,
                request_fingerprint TEXT NOT NULL,
                response_status INTEGER NOT NULL,
                response_body TEXT NOT NULL,
                booking_id INTEGER NOT NULL
            );
            """
        )
        connection.executemany(
            """
            INSERT INTO parking_windows (
                id, ground_code, service_date, start_time, capacity, sold
            ) VALUES (?, ?, '2027-12-01', '06:00:00', 5, ?)
            """,
            [(1, "NLK", 2), (2, "SBK", 1)],
        )
        connection.executemany(
            """
            INSERT INTO bookings (
                id, window_id, name, phone, spaces, created_at, status
            ) VALUES (?, ?, ?, '9876543210', 1, ?, ?)
            """,
            [
                (1, 1, "Ravi Menon", "2027-04-01T00:00:00+05:30", "ACTIVE"),
                (2, 1, "Asha Nair", "2027-03-31T23:59:59+05:30", "CANCELLED"),
                (3, 2, "Meera Iyer", "2027-03-31T23:59:59+05:30", "ACTIVE"),
            ],
        )
        connection.executemany(
            "INSERT INTO booking_vehicles (booking_id, registration) VALUES (?, ?)",
            [(1, "KL01AB1001"), (2, "KL01AB1002"), (3, "KL02AB1001")],
        )
        connection.execute(
            """
            INSERT INTO idempotency_keys (
                idempotency_key, request_fingerprint, response_status, response_body, booking_id
            ) VALUES ('legacy-asha', 'abc', 201, ?, 2)
            """,
            (
                json.dumps(
                    {
                        "created_at": "2027-03-31T23:59:59+05:30",
                        "id": 2,
                        "name": "Asha Nair",
                        "phone": "9876543210",
                        "spaces": 1,
                        "status": "ACTIVE",
                        "vehicles": ["KL01AB1002"],
                        "window_id": 1,
                    },
                    separators=(",", ":"),
                    sort_keys=True,
                ),
            ),
        )
        connection.commit()
    finally:
        connection.close()
