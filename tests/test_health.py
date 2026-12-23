"""Smoke test for the application factory and health endpoint."""

import asyncio
from pathlib import Path

import httpx
from fastapi import FastAPI

from app.main import create_app


def test_health(tmp_path: Path) -> None:
    database_path = tmp_path / "parking.db"
    app = create_app(database_path)

    assert app.state.database_path == str(database_path)

    response = asyncio.run(_get_health(app))

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def _get_health(app: FastAPI) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get("/health")
