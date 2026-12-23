# TDB Parking Backend

[![CI](https://github.com/abhijithofficial/tdb-parking-backend/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/abhijithofficial/tdb-parking-backend/actions/workflows/ci.yml)
[![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![FastAPI 0.168.4](https://img.shields.io/badge/FastAPI-0.168.4-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Pydantic 2.14.4](https://img.shields.io/badge/Pydantic-2.14.4-E92063?logo=pydantic&logoColor=white)](https://docs.pydantic.dev/)
[![Docker Compose](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)](https://docs.docker.com/compose/)

Booking service for pilgrim vehicle parking under the Travancore Devaswom Board.
A parking ground sells a fixed number of spaces for a time window. Online portals
and physical gate counters share that capacity.

This repository is the assessment prototype for problems P1 through P5, plus
Swagger UI, a local Docker image, and GitHub Actions. It stores synthetic data
only.

## Technology stack

- Python 3.11 or newer. This environment uses Python 3.12.
- FastAPI and Pydantic
- SQLite through the standard-library `sqlite3` module
- Uvicorn
- Pytest and HTTPX
- Swagger UI and ReDoc
- ReportLab and Segno for the confirmation PDF and its QR code
- Docker Compose for a local container. The workflow builds that image and does not deploy it.

## Architecture and design decisions

The API is one FastAPI application. Route functions are synchronous, so blocking
SQLite work runs in FastAPI's worker thread. Each call opens and closes its own
connection. The file uses WAL, foreign keys, and a 10 second busy timeout.
Writers take `BEGIN IMMEDIATE`. There is no shared connection, process lock,
Redis, or Kafka.

Capacity is a conditional update: `sold` increases only when
`sold + spaces <= capacity`. `remaining` is `capacity - sold` and is not stored.
A lock that outlasts the busy timeout is HTTP 503 `database_busy`. A full window
is HTTP 409 `insufficient_capacity`.

The booking write, its vehicle rows, the optional idempotency record, and the
receipt counter commit in that same transaction. A failure rolls them back
together. Cancellation releases the recorded spaces once, in its own immediate
transaction. The clock is read after that write lock.

Errors use one JSON shape: `{"error": {"code": "...", "message": "..."}}`.

## P1–P5

| Problem | Behaviour | Pull request |
| --- | --- | --- |
| P1 | Create a window, book one or more vehicles, and read the window or the booking. | [P1 \| Parking booking API](https://github.com/abhijithofficial/tdb-parking-backend/pull/1) |
| P2 | Two processes sharing one SQLite file cannot sell more spaces than the window holds. | [P2 \| No overbooking](https://github.com/abhijithofficial/tdb-parking-backend/pull/2) |
| P3 | The same `Idempotency-Key` and request return the original success and do not debit again. | [P3 \| Safe retries](https://github.com/abhijithofficial/tdb-parking-backend/pull/3) |
| P4 | Cancel an active booking before the window start. A repeat cancel does not release spaces again. | [P4 \| Cancellation](https://github.com/abhijithofficial/tdb-parking-backend/pull/4) |
| P5 | Allocate `GROUND/YYYY-YY/NNNNNN` from the server creation time, inside the booking transaction. | [P5 \| Audit receipts](https://github.com/abhijithofficial/tdb-parking-backend/pull/5) |

## Business assumptions

- Window date and start time are Asia/Kolkata wall-clock values. `06:00` and `06:00:00` are the same window.
- A booking stores one space per vehicle registration. Registrations are trimmed and uppercased. Duplicates in one request are rejected. Internal spaces in a registration are kept. A registration on an active booking cannot be booked again on the same window or on another window. A different registration can book while spaces remain. Cancellation frees the registration for another booking.
- The pilgrim name is trimmed and must be non-blank. The phone is trimmed, may start with `+`, and must contain 8 to 15 digits. It is stored as trimmed and is not reformatted.
- A ground code is trimmed and uppercased. A slash is rejected because the receipt uses `/` as its separator.
- The financial year comes from the server time when the booking is stored, in Asia/Kolkata. It does not come from the parking date. The year runs from 1 April through 31 March. `31 March 2027 23:59:59` is `2026-27`. `1 April 2027 00:00:00` is `2027-28`.
- A receipt is `GROUND/YYYY-YY/NNNNNN`. Each ground and financial year starts at `000001`. The same ground shares one sequence across windows.
- Cancellation keeps the receipt. A retry with the same idempotency key returns the original receipt and does not take another number.

## Local installation

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Running the application

```bash
uvicorn app.main:app --reload
```

The API listens at `http://127.0.0.1:8000`. `GET /health` returns `{"status": "ok"}`.

A fresh checkout contains no database file. The first process creates `parking.db`,
or the file named by `PARKING_DATABASE_PATH`. The application does not delete or
empty an existing database. An older file keeps its rows. Missing columns are
added. Bookings without a receipt, including cancelled bookings, are numbered in
`created_at` order and then `id` order. Stored creation responses are updated to
that same receipt. A counter is never moved backward.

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

The creation response, the booking GET, and a retry of the same key include
`receipt`. The first NLK booking stored in financial year 2026-27 is
`NLK/2026-27/000001`. `GET /windows/{id}` shows the current `sold` and `remaining`.

## Running automated tests

```bash
python -m pytest -v
```

Tests use temporary SQLite files. `pytest.ini` puts the repository root on
`sys.path`. The concurrency test starts two application instances on one file.

## Docker

Docker Engine with the Compose plugin is required. From the repository root:

```bash
docker compose config
docker compose build
docker compose up -d --wait --wait-timeout 75
```

The published port is loopback `8000`, or `PARKING_PORT` when that variable is
set. The named volume `parking-data` is mounted at `/data`. The process runs as
UID/GID 10001 and stores SQLite at `/data/parking.db`. `docker compose down`
keeps the volume. `docker compose down --volumes` deletes it.

Build, persistence, health, and troubleshooting are in [docs/DEVOPS.md](docs/DEVOPS.md).

## Swagger UI and ReDoc

| Page | URL |
| --- | --- |
| Swagger UI | http://127.0.0.1:8000/docs |
| ReDoc | http://127.0.0.1:8000/redoc |
| OpenAPI JSON | http://127.0.0.1:8000/openapi.json |

The Swagger page groups health, windows, bookings, and cancellations. It
documents the `Idempotency-Key` header, cancellation precedence, and the receipt
format, with request and response examples. Swagger UI and ReDoc load their
page scripts from a CDN. The OpenAPI document is served by this application.
Use synthetic data in Try it out.

## GitHub Actions

`.github/workflows/ci.yml` runs on pull requests into `main`, pushes to `main`,
and manual dispatch. The token can read the repository and write the Actions
cache. It cannot deploy.

1. Python 3.12 installs `requirements.txt` and runs `python -m pytest -v`.
2. After the tests pass, Compose validates the file, builds the image, waits
   until the health check passes, creates a synthetic booking, recreates the
   container, and reads that booking back from the volume.

The workflow does not push an image and does not deploy to a server.

## Concurrency strategy

Two API processes may share one SQLite file. Each request has its own
connection. `BEGIN IMMEDIATE` makes a writer wait for the current writer.
The capacity update is conditional, so a waiter that arrives after the window
is full is rejected instead of overselling. SQLite still allows only one writer
at a time. A wait longer than 10 seconds returns 503, which is distinct from a
full window. Two database files, or two machines, would be two ledgers and could
oversell.

## Idempotency strategy

`Idempotency-Key` is optional. The value is trimmed and compared as written,
including case. It is unique across this service. A blank key is HTTP 422.

The fingerprint is the SHA-256 of the validated name, phone, vehicles, and
window id, encoded as deterministic JSON. Vehicle order is part of the
fingerprint and is not sorted. The stored phone keeps its spaces and hyphens, so
those differences are a different request.

The lookup happens after `BEGIN IMMEDIATE` and before `sold` changes. The same
key and fingerprint return the stored creation body and status, including the
original receipt and the status from that moment. The same key with a different
fingerprint is HTTP 409 `IDEMPOTENCY_CONFLICT`. Failed attempts are not stored.
A call without the header is a new booking. Two concurrent identical requests
result in one debit. The loser of the unique-key insert reads the winner's
stored response.

## Cancellation behaviour

`POST /bookings/{id}/cancel` needs no body. The clock is read after
`BEGIN IMMEDIATE` and interpreted in Asia/Kolkata. A value that already has a
timezone is converted. A value without one is treated as Asia/Kolkata wall time.

If the booking is already `CANCELLED`, the response is HTTP 200 and the row is
unchanged, including after the window start. That check comes before the start
rule. An `ACTIVE` booking at or after the start is HTTP 409 `window_started`
and stays active. The first successful cancel sets `CANCELLED` and subtracts
the recorded space count once. Vehicles, the receipt, and the row remain.
A missing booking is HTTP 404 `booking_not_found`.

`GET /bookings/{id}` returns the status stored now. A replay of the original
`Idempotency-Key` still returns the creation snapshot.

## Financial year receipt generation

`financial_year` is a pure function of the booking's creation time in
Asia/Kolkata. The label is `YYYY-YY`, and the end year is the last two digits
of the following calendar year.

The counter is one row per ground and financial year. Inside the booking
transaction, after the idempotency replay and the capacity update, the service
inserts that row or increments `last_value`, then reads the new value with
`RETURNING`. It does not use `MAX(receipt) + 1`, a global autoincrement, or a
process lock. The receipt is stored on the booking and copied into the
idempotency body.

A failure after the increment rolls the counter back with the booking, so the
next success continues at the next number. Cancellation does not reuse or
replace the receipt. An older database is numbered in `created_at` then `id`
order, including cancellations, and its counters are never lowered.

## Booking confirmation PDF

Set two environment variables before downloading a confirmation. The base URL is whatever public origin serves this API. The secret is private, at least 16 characters, and signs the PDF access token. Neither value is hardcoded.

```bash
export PARKING_PUBLIC_BASE_URL=https://parking.example
export PARKING_CONFIRMATION_SECRET="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
```

Creating a booking, replaying its idempotency key, or reading the booking returns `X-Confirmation-Token`. Keep that header. It is not the QR token and it is not the booking id.

```bash
curl -sD /tmp/booking.headers -o /tmp/booking.json \
  -X POST http://127.0.0.1:8000/windows/1/bookings \
  -H 'content-type: application/json' \
  -H 'Idempotency-Key: booking-asha-001' \
  -d '{"name":"Asha Nair","phone":"9876543210","vehicles":["kl01ab1001"]}'

token=$(awk -F': ' 'tolower($1)=="x-confirmation-token" {print $2}' /tmp/booking.headers | tr -d '\r')

curl -fsS -D - -o parking-confirmation.pdf \
  -H "X-Confirmation-Token: $token" \
  http://127.0.0.1:8000/bookings/1/confirmation.pdf
```

The PDF is A4, marked as an assessment prototype, and includes the receipt, ground, date, start time in IST, spaces, pilgrim name, masked phone, vehicles, status, and a QR code. A repeat download reprints the same QR code. It does not create a booking, take another receipt, or change `sold`.

The QR code contains only `{PARKING_PUBLIC_BASE_URL}/verify/{token}`. The token is random. Its hash is stored on the booking. The raw token is kept so the next PDF can print the same code. The URL does not include the pilgrim's name, phone, or the numeric booking id.

## Entry verification

`GET /verify/{token}` is read-only. A phone that asks for HTML gets a short page. Other clients get JSON:

```bash
curl -s https://parking.example/verify/PASTE_TOKEN
```

The JSON fields are `valid`, `receipt`, `ground_code`, `date`, `start_time`, `spaces`, and `status`. There is no name, phone, or vehicle list.

`valid` is true only when the stored status is `ACTIVE` and the check happens before the window start. A cancelled booking stays `CANCELLED` and is not valid for entry, including after the start. An active booking checked at or after the start is reported as `EXPIRED`. That word is not stored, and the check does not release spaces. Scanning does not cancel the booking.

An unknown token is HTTP 404 `verification_not_found`. A missing or wrong confirmation token on the PDF route is HTTP 403 `confirmation_forbidden`.

## Known limitations

- One SQLite file is the ledger. Run every writer against that same file on one machine.
- The service has no authentication or TLS.
- GitHub Actions verifies tests and the local image. It does not deploy.
- The Swagger and ReDoc pages need the CDN that serves their scripts. `/openapi.json` does not.
- `capacity` uses a normal Pydantic integer. JSON `true` is accepted as `1`.
- The idempotency fingerprint does not fold phone spaces, hyphens, or letter case of the key.
- The receipt sequence can grow past six digits. It does not wrap at `999999`.
- The Docker image installs the single `requirements.txt`, which includes pytest and the QR decoder used by the tests.
- The confirmation PDF needs `PARKING_PUBLIC_BASE_URL` and `PARKING_CONFIRMATION_SECRET`. The QR check is useful only when a phone can open that base URL.
- An `EXPIRED` verification does not free the spaces. Cancellation after the window start is still rejected.

## Local files

Virtual environments, environment files, SQLite databases and their WAL
sidecars, Python caches, and private assessment notes stay on the machine.
They are listed in `.gitignore`.
