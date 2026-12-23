"""Application entry point.

Uvicorn loads the module-level ``app`` object. Tests call ``create_app``
with a database path of their own.
"""

import os
from collections.abc import Callable, Mapping
from datetime import datetime

from fastapi import FastAPI

from app.db import initialise
from app.errors import install_error_handlers
from app.routes import router
from app.services import kolkata_now

DEFAULT_DATABASE_PATH = "parking.db"


def create_app(
    database_path: str | os.PathLike[str] | None = None,
    clock: Callable[[], datetime] | None = None,
) -> FastAPI:
    """Build the API.

    ``database_path`` selects the SQLite file for this process. When it is
    omitted, ``PARKING_DATABASE_PATH`` is used, then ``parking.db``.
    ``clock`` supplies the cancellation time. The default is the current
    Asia/Kolkata time. Tests pass a fixed clock.
    """
    if database_path is None:
        database_path = os.environ.get("PARKING_DATABASE_PATH", DEFAULT_DATABASE_PATH)

    app = FastAPI(
        title="TDB Parking Booking",
        summary="Shared parking capacity for portals and gate counters.",
        version="0.1.0",
    )
    app.state.database_path = os.fspath(database_path)
    app.state.clock = clock or kolkata_now
    initialise(app.state.database_path)
    install_error_handlers(app)
    app.include_router(router)

    @app.get("/health")
    def health() -> Mapping[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
