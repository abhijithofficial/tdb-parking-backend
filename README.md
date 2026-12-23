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
Set `PARKING_DATABASE_PATH` to use another file. `GET /health` returns
`{"status": "ok"}`.

## Test

```bash
pytest
```

## Local files

Virtual environments, environment files, SQLite databases (including WAL
sidecars), Python caches, and private assessment notes stay on the machine.
They are listed in `.gitignore` and are not part of the repository.
