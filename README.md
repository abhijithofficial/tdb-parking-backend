# tdb-parking-backend

Booking service for pilgrim vehicle parking under the Travancore Devaswom Board.
A parking ground sells a fixed number of spaces for a time window. Online portals
and physical gate counters share that capacity.

## Stack

- Python 3.11 or newer (this environment uses 3.12)
- FastAPI and Pydantic
- SQLite through the standard-library `sqlite3` module
- Pytest and HTTPX
- Uvicorn
- Swagger UI served by FastAPI

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Run

```bash
uvicorn app.main:app --reload
```

The API is served at `http://127.0.0.1:8000`. Interactive docs are at
`/docs`. The default SQLite file is `parking.db` in the working directory.
Set `PARKING_DATABASE_PATH` to use another file.

`GET /health` returns `{"status": "ok"}`.

Window date and start time are Asia/Kolkata wall-clock values. A booking
stores one space per vehicle registration. `sold` never exceeds `capacity`,
and `remaining` is `capacity - sold`.

```bash
curl -s -X POST http://127.0.0.1:8000/windows \
  -H 'content-type: application/json' \
  -d '{"ground_code":"nlk","date":"2026-04-10","start_time":"06:00","capacity":10}'

curl -s -X POST http://127.0.0.1:8000/windows/1/bookings \
  -H 'content-type: application/json' \
  -H 'Idempotency-Key: booking-asha-001' \
  -d '{"name":"Asha Nair","phone":"9876543210","vehicles":["kl01ab1001","kl01ab1002","kl01ab1003"]}'
```

Send the same `Idempotency-Key` and the same request to retry that booking.
The key is optional, trimmed, and case-sensitive. Without it, each call is a
new booking. The saved result is the original creation response. A later
`GET /windows/{id}` shows the current `sold` and `remaining`. Repeating the
creation call does not take more spaces. Vehicle order is part of the
request. A failed attempt is not saved. Swagger describes the header.

`POST /bookings/{id}/cancel` changes an `ACTIVE` booking to `CANCELLED`
before the window start and releases that booking's recorded spaces once.
The booking row and its vehicles stay. A second cancel returns that same
200, including after the window has started, and does not release spaces
again. This repeat check comes before the start rule. An `ACTIVE` booking
is rejected with 409 `window_started` when the clock is at or after the
window start in Asia/Kolkata. The clock is read after the write lock is
taken. `GET /bookings/{id}` shows the status stored now. Replaying the
original creation call still returns the original creation response.

```bash
curl -s -X POST http://127.0.0.1:8000/bookings/1/cancel
```


## Test

```bash
pytest
```

## Local files

Virtual environments, environment files, SQLite databases (including WAL
sidecars), Python caches, and private assessment notes stay on the machine.
They are listed in `.gitignore` and are not part of the repository.
