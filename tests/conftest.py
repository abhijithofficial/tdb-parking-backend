"""HTTP client bound to a temporary SQLite file."""

import asyncio
from pathlib import Path

import httpx
import pytest

from app.main import create_app


class ApiClient:
    def __init__(self, database_path: Path) -> None:
        self.database_path = str(database_path)
        self.app = create_app(database_path)
        self.transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)

    def request(self, method: str, url: str, **kwargs) -> httpx.Response:
        async def send() -> httpx.Response:
            async with httpx.AsyncClient(
                transport=self.transport,
                base_url="http://test",
            ) as client:
                return await client.request(method, url, **kwargs)

        return asyncio.run(send())

    def get(self, url: str, **kwargs) -> httpx.Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs) -> httpx.Response:
        return self.request("POST", url, **kwargs)


@pytest.fixture
def client(tmp_path: Path) -> ApiClient:
    return ApiClient(tmp_path / "parking.db")
