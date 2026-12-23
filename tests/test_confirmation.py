"""PDF confirmation and the read-only QR check."""

import hashlib
import io
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

import zxingcpp
from PIL import Image
from pypdf import PdfReader

from app.verification import mask_phone

KOLKATA = ZoneInfo("Asia/Kolkata")
CREATED = datetime(2026, 6, 15, 10, 0, tzinfo=KOLKATA)
GENERATED = datetime(2026, 6, 15, 11, 30, tzinfo=KOLKATA)
SECRET = "test-secret-value-012345"
BASE = "https://parking.example"


def test_phone_mask_keeps_only_the_last_four_digits():
    assert mask_phone("9876543210") == "******3210"
    assert mask_phone("+91 90000 00001") == "********0001"


def test_confirmation_pdf_and_qr_round_trip(client, monkeypatch):
    _configure(monkeypatch, client, CREATED)
    created = _book(client)
    token = created.headers["X-Confirmation-Token"]
    replay = client.post(
        "/windows/1/bookings",
        json=_group(),
        headers={"Idempotency-Key": "pdf-asha"},
    )
    assert replay.json() == created.json()
    assert replay.headers["X-Confirmation-Token"] == token
    assert client.get("/bookings/1").headers["X-Confirmation-Token"] == token

    client.app.state.clock = lambda: GENERATED
    first = _download(client, token)
    second = _download(client, token)
    text, urls, _pages = _read_pdf(first.content)
    again, again_urls, _again_pages = _read_pdf(second.content)
    assert again_urls == urls
    assert "NLK/2026-27/000001" in again
    assert first.headers["content-type"] == "application/pdf"
    assert first.content.startswith(b"%PDF")
    assert 'filename="parking-confirmation-NLK-2026-27-000001.pdf"' in first.headers["content-disposition"]
    assert "TDB Parking Booking Service" in text
    assert "Assessment prototype" in text
    assert "Parking Booking Confirmation" in text
    assert "NLK/2026-27/000001" in text
    assert "NLK" in text
    assert "2026-08-01" in text
    assert "06:00:00 IST" in text
    assert "Asha Nair" in text
    assert "******3210" in text
    assert "9876543210" not in text
    assert "KL01AB1001" in text and "KL01AB1003" in text
    assert "ACTIVE" in text
    assert "2026-06-15 10:00:00" in text
    assert "2026-06-15 11:30:00" in text
    assert "Not an official government document" in text
    assert urls == [f"{BASE}/verify/{_stored_token(client)}"]
    assert "Asha" not in urls[0] and "9876543210" not in urls[0]

    verified = client.get(f"/verify/{_stored_token(client)}")
    assert verified.status_code == 200
    assert verified.headers["cache-control"] == "no-store"
    body = verified.json()
    assert set(body) == {
        "valid", "receipt", "ground_code", "date", "start_time", "spaces", "status",
    }
    assert body == {
        "valid": True,
        "receipt": "NLK/2026-27/000001",
        "ground_code": "NLK",
        "date": "2026-08-01",
        "start_time": "06:00:00",
        "spaces": 3,
        "status": "ACTIVE",
    }
    assert client.get("/windows/1").json()["sold"] == 3
    assert client.get("/bookings/1").json()["receipt"] == "NLK/2026-27/000001"
    follow_up = client.post(
        "/windows/1/bookings",
        json={"name": "Arun Menon", "phone": "9000000002", "vehicles": ["KL07EF9012"]},
    )
    assert follow_up.status_code == 201
    assert follow_up.json()["receipt"] == "NLK/2026-27/000002"


def test_cancelled_and_expired_checks_do_not_change_the_booking(client, monkeypatch):
    _configure(monkeypatch, client, CREATED)
    created = _book(client)
    token = created.headers["X-Confirmation-Token"]
    pdf = _download(client, token)
    qr = _read_pdf(pdf.content)[1][0]
    opaque = qr.rsplit("/", 1)[-1]

    client.app.state.clock = lambda: datetime(2026, 8, 1, 5, 0, tzinfo=KOLKATA)
    cancelled = client.post("/bookings/1/cancel")
    assert cancelled.status_code == 200
    assert client.get(f"/verify/{opaque}").json()["status"] == "CANCELLED"
    assert client.get(f"/verify/{opaque}").json()["valid"] is False
    page = client.get(f"/verify/{opaque}", headers={"accept": "text/html"})
    assert page.status_code == 200
    assert "CANCELLED — not valid for entry" in page.text
    assert "Asha Nair" not in page.text
    assert "9876543210" not in page.text
    marked = _download(client, token)
    assert "CANCELLED" in _read_pdf(marked.content)[0]
    assert client.get("/windows/1").json()["sold"] == 0

    client.app.state.clock = lambda: datetime(2026, 8, 1, 6, 0, tzinfo=KOLKATA)
    assert client.get(f"/verify/{opaque}").json()["status"] == "CANCELLED"
    assert client.get("/bookings/1").json()["status"] == "CANCELLED"


def test_an_active_booking_is_expired_at_the_window_start(client, monkeypatch):
    _configure(monkeypatch, client, CREATED)
    created = _book(client, vehicles=["KL11AB1234"])
    qr = _read_pdf(_download(client, created.headers["X-Confirmation-Token"]).content)[1][0]
    opaque = qr.rsplit("/", 1)[-1]
    client.app.state.clock = lambda: datetime(2026, 8, 1, 6, 0, tzinfo=KOLKATA)
    checked = client.get(f"/verify/{opaque}").json()
    assert checked["valid"] is False and checked["status"] == "EXPIRED"
    assert "name" not in checked and "phone" not in checked
    assert client.get("/bookings/1").json()["status"] == "ACTIVE"
    assert client.get("/windows/1").json()["sold"] == 1


def test_invalid_tokens_use_the_json_error_shape(client, monkeypatch):
    _configure(monkeypatch, client, CREATED)
    created = _book(client)
    missing = client.get("/bookings/1/confirmation.pdf")
    wrong = client.get(
        "/bookings/1/confirmation.pdf",
        headers={"X-Confirmation-Token": "not-the-token"},
    )
    unknown = client.get("/verify/this-token-is-not-real")
    for response, code in (
        (missing, "confirmation_forbidden"),
        (wrong, "confirmation_forbidden"),
        (unknown, "verification_not_found"),
    ):
        assert set(response.json()["error"]) == {"code", "message"}
        assert response.json()["error"]["code"] == code
    assert missing.status_code == 403
    assert unknown.status_code == 404
    assert client.get("/windows/1").json()["sold"] == 3
    assert created.json()["receipt"] == "NLK/2026-27/000001"


def test_a_long_vehicle_list_continues_on_the_next_page(client, monkeypatch):
    _configure(monkeypatch, client, CREATED)
    vehicles = [f"KL{number:02d}AB{number:04d}" for number in range(1, 41)]
    created = _book(client, vehicles=vehicles, idempotency_key="pdf-fleet")
    pdf = _download(client, created.headers["X-Confirmation-Token"])
    text, urls, pages = _read_pdf(pdf.content)
    assert pages >= 2
    assert "KL01AB0001" in text and "KL40AB0040" in text
    assert len(urls) == 1


def _configure(monkeypatch, client, moment):
    monkeypatch.setenv("PARKING_CONFIRMATION_SECRET", SECRET)
    monkeypatch.setenv("PARKING_PUBLIC_BASE_URL", BASE)
    client.app.state.clock = lambda: moment


def _group(vehicles=None):
    return {
        "name": "Asha Nair",
        "phone": "9876543210",
        "vehicles": vehicles or ["KL01AB1001", "KL01AB1002", "KL01AB1003"],
    }


def _book(client, vehicles=None, idempotency_key="pdf-asha"):
    window = client.post(
        "/windows",
        json={
            "ground_code": "nlk",
            "date": "2026-08-01",
            "start_time": "06:00:00",
            "capacity": max(10, len(vehicles or _group()["vehicles"])),
        },
    )
    assert window.status_code == 201, window.text
    created = client.post(
        f"/windows/{window.json()['id']}/bookings",
        json=_group(vehicles),
        headers={"Idempotency-Key": idempotency_key},
    )
    assert created.status_code == 201, created.text
    return created


def _download(client, token):
    response = client.get(
        "/bookings/1/confirmation.pdf",
        headers={"X-Confirmation-Token": token},
    )
    assert response.status_code == 200, response.text
    return response


def _read_pdf(content):
    reader = PdfReader(io.BytesIO(content))
    text = "\n".join((page.extract_text() or "") for page in reader.pages)
    urls = []
    for page in reader.pages:
        for image in page.images:
            picture = Image.open(io.BytesIO(image.data))
            for result in zxingcpp.read_barcodes(picture):
                if result.text:
                    urls.append(result.text)
    return text, urls, len(reader.pages)


def _stored_token(client):
    row = sqlite3.connect(client.database_path).execute(
        "SELECT verification_token, verification_token_hash FROM bookings WHERE id = 1"
    ).fetchone()
    assert row[1] == hashlib.sha256(row[0].encode()).hexdigest()
    assert row[0] != "1"
    return row[0]
