import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError, OperationalError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.exceptions.errors import AppError
from app.domain.lifecycle import LifecycleError

logger = logging.getLogger(__name__)

_HTTP_STATUS_CODES: dict[int, str] = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    422: "VALIDATION_ERROR",
    503: "SERVICE_UNAVAILABLE",
}


def _error_response(status_code: int, code: str, message: str, detail: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": code, "message": message, "detail": detail},
    )


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def handle_app_error(_: Request, exc: AppError) -> JSONResponse:
        return _error_response(exc.status_code, exc.code, exc.message, exc.detail)

    @app.exception_handler(LifecycleError)
    async def handle_lifecycle_error(_: Request, exc: LifecycleError) -> JSONResponse:
        return _error_response(409, exc.code, exc.message, exc.detail)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        loc = ".".join(str(p) for p in first.get("loc", ()))
        msg = first.get("msg", "Invalid input.")
        return _error_response(
            422,
            "VALIDATION_ERROR",
            f"Invalid field '{loc}': {msg}" if loc else msg,
            "Correct the highlighted request field and retry.",
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = _HTTP_STATUS_CODES.get(exc.status_code, f"HTTP_{exc.status_code}")
        msg = str(exc.detail) if exc.detail else code.replace("_", " ").title()
        return _error_response(
            exc.status_code,
            code,
            msg,
            "Check the request URL, HTTP method, and parameters.",
        )

    @app.exception_handler(IntegrityError)
    async def handle_integrity_error(_: Request, exc: IntegrityError) -> JSONResponse:
        logger.warning("Database integrity error: %s", exc.orig)
        return _error_response(
            409,
            "DATA_CONFLICT",
            "Request conflicts with existing data or database constraints.",
            "Check for duplicate IDs, missing referenced records, or invalid field values.",
        )

    @app.exception_handler(OperationalError)
    async def handle_db_unavailable(_: Request, exc: OperationalError) -> JSONResponse:
        logger.error("Database operational error: %s", exc)
        return _error_response(
            503,
            "DATABASE_UNAVAILABLE",
            "Database is temporarily unavailable.",
            "Prior state is preserved; retry once the database recovers.",
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled application error: %s", exc)
        return _error_response(
            500,
            "UNEXPECTED_ERROR",
            "An unexpected error occurred while processing the request.",
            "Prior state was not modified; check server logs for diagnostics.",
        )
