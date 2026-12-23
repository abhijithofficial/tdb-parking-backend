# Running the parking API with Docker

Use Docker Engine with the Compose plugin or Docker Desktop in Linux container mode.
The commands below use a POSIX shell from the repository root. Use a recent Compose
release supporting `up --wait --wait-timeout`. The initial build needs network access
to pull Python 3.12 slim and install the pinned dependencies.

## Build and run

For a standalone image build, run `docker build -t tdb-parking:local .`.
For a persistent local service, use Compose directly.

```sh
docker compose config
docker compose build
docker compose up -d --wait --wait-timeout 75
docker compose ps
docker compose logs --tail=100 parking-api
```

The host binding defaults to loopback port 8000. To use a different port and an
independent database for a review, set both variables **before** the Compose
commands and keep them set for that session. Choose a fresh project name and a
free port. The project name determines which named volume is used.

```sh
export COMPOSE_PROJECT_NAME=parking-review-$(date +%s)
export PARKING_PORT=18080
```

| Resource | Default URL |
| --- | --- |
| Health | http://127.0.0.1:8000/health |
| Swagger UI | http://127.0.0.1:8000/docs |
| ReDoc | http://127.0.0.1:8000/redoc |
| OpenAPI JSON | http://127.0.0.1:8000/openapi.json |

The image includes the application modules and the custom Swagger stylesheet.
Pass `PARKING_PUBLIC_BASE_URL` and `PARKING_CONFIRMATION_SECRET` in the
environment before downloading a confirmation PDF. Compose forwards those
variables when they are set in the shell. An empty value leaves health and
booking routes working and makes the PDF route report `configuration_error`.
Do not put a real secret in the Compose file.
Use synthetic data when trying requests in Swagger UI. Writes use the same
SQLite database as other API clients.

## Health and service lifecycle

The image and Compose use the same Python standard-library probe: HTTP 200 and
`{"status":"ok"}` on the internal port every five seconds. It checks application
liveness. A successful write is a separate database check. The restart policy
applies when the process exits. An unhealthy status alone does not restart it.
`docker run` uses the image probe. Compose replaces it with the equivalent
service healthcheck.

```sh
curl -fsS "http://127.0.0.1:${PARKING_PORT:-8000}/health"
docker compose logs -f parking-api
# Ctrl+C exits the log viewer.
docker compose stop
docker compose start
docker compose restart parking-api
docker compose up -d --build --wait --wait-timeout 75
docker compose down
```

## SQLite storage and verification

The single Uvicorn process runs as UID/GID 10001. The image prepares a writable
`/data` directory. Compose mounts the project-scoped volume `parking-data` there
and sets `PARKING_DATABASE_PATH=/data/parking.db`. SQLite's WAL and shared-memory
files live beside the database. A fresh volume starts empty of application data.
The host's development database is excluded from the build.

Reusing the same project preserves data across normal `down`, rebuild and recreation.
Avoid `down --volumes` on any stack whose data matters. For a persistence check,
use a fresh review project as described above. Run the following only against that
disposable instance. The first window in a fresh database has ID 1.

```sh
base="http://127.0.0.1:${PARKING_PORT:-8000}"
curl -fsS -H 'Content-Type: application/json' -d \
  '{"ground_code":"NLK","date":"2035-01-15","start_time":"06:00:00","capacity":10}' \
  "$base/windows"
docker compose up -d --force-recreate --wait --wait-timeout 75
curl -fsS "$base/windows/1"
```

Check that both responses show the same window with ten remaining spaces.
CI uses the actual returned ID and cleans up its own disposable volume.

## GitHub Actions

`TDB Parking Backend CI` runs on pull requests into main, pushes to main and
manual dispatch. It uses read-only repository access and needs no user secrets.

1. The test job caches pip downloads, installs requirements on Python 3.12 and
   runs pytest. Tests create per-test databases under pytest temporary paths.
   The module-level application uses a separate runner temporary database.
   The upload step runs even after failures. Download `pytest-results` from
   the run summary within seven days if pytest produced XML.
2. After tests pass, the Docker job validates Compose, builds and waits for
   health. The smoke test checks non-root execution, SQLite permissions, Swagger,
   ReDoc and the OpenAPI document.
   It creates a synthetic window and booking. After container recreation it
   compares the complete booking including the receipt and checks capacity.
   Failures print service logs. Cleanup targets only the run-specific Compose
   project. The workflow neither publishes images nor deploys the application.

## Troubleshooting and production limits

- **Port occupied** — choose another `PARKING_PORT` and run Compose up again.
- **Startup fails** — inspect `docker compose logs parking-api` and
  `docker compose ps -a`. Confirm the Compose version supports the wait flags.
- **Read-only database** — verify the volume is mounted at `/data` and its
  directory and existing files allow UID 10001 to write. Back up existing data
  before correcting ownership. Avoid world-writable permissions.
- **Data appears missing** — check the project name and volume mapping with
  `docker compose config`. Different projects have independent databases.
- **Documentation page is blank** — check browser access to the CDN resources
  used by Swagger UI and ReDoc. The OpenAPI JSON is served locally.
- **Production scope** — this local prototype uses one process and a local
  SQLite volume with serialized writes. Avoid sharing WAL storage across hosts.
  Plan authentication, TLS, monitoring, backups and restore testing before
  exposing real booking data. Use SQLite-aware backups or stop the service
  before copying the entire data directory.
