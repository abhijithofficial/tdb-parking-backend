"""Exercise the documented workflow against the real handlers and a temporary DB."""

from datetime import datetime

from fastapi.openapi.models import OpenAPI, PathItem

from app.schemas import BookingCreate, WindowCreate


def test_documentation_pages(client):
    swagger = client.get("/docs")
    assert swagger.status_code == 200
    assert "SwaggerUIBundle" in swagger.text and "Parking services" in swagger.text
    assert "/openapi.json" in swagger.text
    redoc = client.get("/redoc")
    assert redoc.status_code == 200
    assert "/openapi.json" in redoc.text


def test_openapi_examples_and_error_contract(client):
    schema = client.get("/openapi.json").json()
    OpenAPI.model_validate(schema)
    for item in schema["paths"].values():
        PathItem.model_validate(item)
        for operation in item.values():
            assert operation["tags"] and operation["summary"]
            for status, response in operation["responses"].items():
                if int(status) >= 400:
                    media = response["content"]["application/json"]
                    assert media["schema"]["$ref"].endswith("/ErrorResponse")
                    for example in media["examples"].values():
                        assert set(example["value"]["error"]) == {"code", "message"}
    for model in (WindowCreate, BookingCreate):
        for example in schema["components"]["schemas"][model.__name__]["examples"]:
            model.model_validate(example)

    reserve = schema["paths"]["/windows/{window_id}/bookings"]["post"]
    header = next(param for param in reserve["parameters"] if param["name"] == "Idempotency-Key")
    assert header["in"] == "header" and header["required"] is False
    assert header["example"] == "nlk-trip-001"
    assert "IDEMPOTENCY_CONFLICT" in header["description"]
    receipt = schema["components"]["schemas"]["BookingResponse"]["properties"]["receipt"]
    assert receipt["description"].startswith("GROUND/YYYY-YY/NNNNNN")
    cancel = schema["paths"]["/bookings/{booking_id}/cancel"]["post"]
    assert cancel["tags"] == ["Cancellations"]
    started = cancel["responses"]["409"]["content"]["application/json"]["examples"]
    assert started["window_started"]["value"]["error"]["code"] == "window_started"


def test_documented_booking_and_cancellation(client):
    schema = client.get("/openapi.json").json()
    paths = schema["paths"]
    create = paths["/windows"]["post"]
    book = paths["/windows/{window_id}/bookings"]["post"]
    cancel = paths["/bookings/{booking_id}/cancel"]["post"]

    def body(operation, name):
        return operation["requestBody"]["content"]["application/json"]["examples"][name]["value"]

    def example(operation, status):
        return operation["responses"][status]["content"]["application/json"]["example"]

    original = example(book, "201")
    client.app.state.clock = lambda: datetime.fromisoformat(original["created_at"])
    assert client.post("/windows", json=body(create, "NLK")).json() == example(create, "201")
    payload = body(book, "Three vehicles")
    headers = {"Idempotency-Key": "docs-reservation"}
    url = "/windows/1/bookings"
    assert client.post(url, json=payload, headers=headers).json() == original
    assert client.get("/windows/1").json() == example(paths["/windows/{window_id}"]["get"], "200")
    cancelled = example(cancel, "200")
    assert client.post("/bookings/1/cancel").json() == cancelled
    assert client.post("/bookings/1/cancel").json() == cancelled
    assert client.post(url, json=payload, headers=headers).json() == original
    assert client.get("/bookings/1").json() == cancelled
    assert client.get("/windows/1").json()["remaining"] == 120
