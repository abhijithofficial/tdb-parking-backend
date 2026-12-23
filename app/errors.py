"""One JSON error shape for every failed request."""

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


class ApiError(Exception):
    """A known failure with a status code and a stable error code."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message
        super().__init__(message)


def error_body(code: str, message: str) -> dict[str, dict[str, str]]:
    return {"error": {"code": code, "message": message}}


def error_response(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content=error_body(code, message))


def _validation_message(exc: RequestValidationError) -> tuple[str, str, int]:
    errors = exc.errors()
    if any(error.get("type") in {"json_invalid", "json_decode"} for error in errors):
        return "invalid_json", "Request body is not valid JSON.", 400

    parts: list[str] = []
    for error in errors:
        location = [str(item) for item in error.get("loc", ()) if item != "body"]
        place = ".".join(location)
        message = str(error.get("msg", "Invalid value"))
        parts.append(f"{place}: {message}" if place else message)
    summary = "; ".join(parts) if parts else "Invalid request."
    return "validation_error", summary, 422


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    def handle_api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return error_response(exc.status_code, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    def handle_validation(_request: Request, exc: RequestValidationError) -> JSONResponse:
        code, message, status_code = _validation_message(exc)
        return error_response(status_code, code, message)

    @app.exception_handler(StarletteHTTPException)
    def handle_http_exception(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        if exc.status_code == 405:
            return error_response(405, "method_not_allowed", "Method not allowed.")
        if exc.status_code == 404:
            return error_response(404, "not_found", "Resource not found.")
        return error_response(exc.status_code, "http_error", "Request failed.")

    @app.exception_handler(Exception)
    def handle_unexpected(_request: Request, _exc: Exception) -> JSONResponse:
        return error_response(500, "internal_error", "An unexpected error occurred.")
