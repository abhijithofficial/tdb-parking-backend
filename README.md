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

## Database

A fresh checkout contains no database file. The first process creates
`parking.db`, or the file named by `PARKING_DATABASE_PATH`, and adds the
tables it needs. The application does not delete, rename, or empty an
existing database.

A file created by an earlier version is kept. Missing columns are added.
Bookings that have no receipt, including cancelled bookings, are numbered in
`created_at` order and then `id` order. Each stored creation response is
updated to that same receipt. A counter is never moved backward. Delete the
local file yourself only when you intend to discard that data.

## Assumptions

- Window date and start time are Asia/Kolkata wall-clock values. `06:00` and
  `06:00:00` are the same window.
- A booking stores one space per vehicle registration. `sold` never exceeds
  `capacity`, and `remaining` is `capacity - sold`.
- The financial year comes from the server time when the booking is stored,
  in Asia/Kolkata. It does not come from the parking date. The year runs from
  1 April through 31 March. `31 March 2027 23:59:59` is `2026-27`. `1 April
  2027 00:00:00` is `2027-28`.
- A receipt is `GROUND/YYYY-YY/NNNNNN`. The ground code is the canonical
  uppercase code stored on the window. Each ground and financial year starts
  at `000001`. The same ground shares one sequence across windows.
- Cancellation keeps the receipt. A retry with the same idempotency key
  returns the original receipt and does not take another number.
- One optional `Idempotency-Key` is trimmed and case-sensitive. Without it,
  each call is a new booking. The key is globally unique in this service.
  The saved result is the original creation response. Vehicle order is part
  of the request and is not sorted. A failed attempt is not saved.
- `POST /bookings/{id}/cancel` releases an active booking's recorded spaces
  once, before the window start. A repeated cancel returns that same 200,
  including after the start, and does not release spaces again. That repeat
  check comes before the start rule. An active booking at or after the start
  is 409 `window_started`. The clock is read after the write lock.

## Examples

```bash
curl -s -X POST http://127.0.0.1:8000/windows \
  -H 'content-type: application/json' \
  -d '{"ground_code":"nlk","date":"2026-04-10","start_time":"06:00","capacity":10}'

curl -s -X POST http://127.0.0.1:8000/windows/1/bookings \
  -H 'content-type: application/json' \
  -H 'Idempotency-Key: booking-asha-001' \
  -d '{"name":"Asha Nair","phone":"9876543210","vehicles":["kl01ab1001","kl01ab1002","kl01ab1003"]}'

curl -s http://127.0.0.1:8000/bookings/1

curl -s -X POST http://127.0.0.1:8000/bookings/1/cancel
```

The creation response, the booking GET, and a retry of the same key all
include `receipt`. The first NLK booking stored in financial year 2026-27 is
`NLK/2026-27/000001`. `GET /windows/{id}` shows the current `sold` and
`remaining`. Swagger describes the idempotency header and the receipt.

## Pull requests

- [P1 | Parking booking API](https://github.com/abhijithofficial/tdb-parking-backend/pull/1)
- [P2 | No overbooking](https://github.com/abhijithofficial/tdb-parking-backend/pull/2)
- [P3 | Safe retries](https://github.com/abhijithofficial/tdb-parking-backend/pull/3)
- [P4 | Cancellation](https://github.com/abhijithofficial/tdb-parking-backend/pull/4)

## Test

```bash
pytest
```

## Local files

Virtual environments, environment files, SQLite databases (including WAL
sidecars), Python caches, and private assessment notes stay on the machine.
They are listed in `.gitignore` and are not part of the repository.
