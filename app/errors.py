"""OpenAI-compatible error envelope + exception handlers."""
from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger("gateway.errors")


class ErrorDetail(BaseModel):
    message: str = Field(description="Human-readable description of what went wrong.")
    type: str = Field(description="Error category.", examples=["invalid_request_error"])
    code: str | None = Field(None, description="Stable machine-readable error code.", examples=["model_not_found"])
    param: str | None = Field(None, description="Offending request parameter, when applicable.")
    request_id: str | None = Field(None, description="Correlates with `X-Request-ID` and server logs.")
    details: Any | None = Field(None, description="Extra diagnostics (e.g. per-provider failure list).")


class ErrorResponse(BaseModel):
    error: ErrorDetail


_TYPE_BY_STATUS = {
    400: "invalid_request_error",
    401: "authentication_error",
    402: "insufficient_quota",
    403: "permission_error",
    404: "not_found_error",
    409: "conflict_error",
    413: "invalid_request_error",
    422: "invalid_request_error",
    429: "rate_limit_error",
}


class GatewayError(Exception):
    def __init__(
        self,
        status_code: int,
        message: str,
        *,
        type: str | None = None,
        code: str | None = None,
        param: str | None = None,
        headers: dict[str, str] | None = None,
        details: Any | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.type = type or _TYPE_BY_STATUS.get(status_code, "api_error" if status_code >= 500 else "invalid_request_error")
        self.code = code
        self.param = param
        self.headers = headers or {}
        self.details = details


def _response(request: Request, status: int, exc: GatewayError | None = None, **kw: Any) -> JSONResponse:
    rid = getattr(request.state, "request_id", None)
    if exc is not None:
        body = {
            "error": {
                "message": exc.message,
                "type": exc.type,
                "code": exc.code,
                "param": exc.param,
                "request_id": rid,
                "details": exc.details,
            }
        }
        return JSONResponse(body, status_code=status, headers=exc.headers)
    body = {"error": {**kw, "request_id": rid}}
    return JSONResponse(body, status_code=status, headers=kw.pop("headers", None))


def install_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(GatewayError)
    async def _gateway_error(request: Request, exc: GatewayError):
        return _response(request, exc.status_code, exc)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException):
        err = GatewayError(exc.status_code, str(exc.detail), headers=dict(exc.headers or {}))
        return _response(request, exc.status_code, err)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        errors = [
            {"loc": list(e.get("loc", [])), "msg": e.get("msg"), "type": e.get("type")} for e in exc.errors()
        ]
        first = errors[0] if errors else {}
        loc = ".".join(str(p) for p in first.get("loc", []) if p != "body")
        err = GatewayError(
            422,
            f"Invalid request: {loc + ': ' if loc else ''}{first.get('msg', 'validation failed')}",
            code="validation_error",
            param=loc or None,
            details=errors,
        )
        return _response(request, 422, err)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        log.exception("unhandled error")
        err = GatewayError(500, "Internal server error.", type="api_error", code="internal_error")
        return _response(request, 500, err)
