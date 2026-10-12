"""The two exception handlers every deployment answers errors through."""

import logging
from http import HTTPStatus

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from pypsa_app.backend.errors import DomainError, recordstats_status
from pypsa_app.backend.observability.correlation import (
    REQUEST_ID_HEADER,
    request_id_var,
)
from pypsa_app.backend.settings import settings
from recordstats.errors import RecordStatsError

logger = logging.getLogger(__name__)


def install_exception_handlers(app: FastAPI) -> None:
    """Register the DomainError handler and the catch-all, in that order."""

    @app.exception_handler(DomainError)
    async def domain_error_handler(
        request: Request,  # noqa: ARG001 FastAPI exception handler signature
        exc: DomainError,
    ) -> JSONResponse:
        if exc.status_code >= HTTPStatus.INTERNAL_SERVER_ERROR:
            logger.warning("Domain error: %s", exc.detail, exc_info=exc)
        else:
            logger.info("Domain error: %s", exc.detail)
        return JSONResponse(status_code=exc.status_code, content=exc.body())

    @app.exception_handler(RecordStatsError)
    async def recordstats_error_handler(
        request: Request,  # noqa: ARG001 FastAPI exception handler signature
        exc: RecordStatsError,
    ) -> JSONResponse:
        logger.info("Record statistics error: %s", exc.detail)
        return JSONResponse(
            status_code=recordstats_status(exc), content={"detail": exc.detail}
        )

    @app.exception_handler(Exception)
    async def global_exception_handler(
        request: Request, exc: Exception
    ) -> JSONResponse:
        if isinstance(exc, HTTPException):
            raise exc

        logger.error(
            "Unexpected %s handling %s %s",
            exc.__class__.__name__,
            request.method,
            request.url.path,
            exc_info=exc,
        )
        if settings.sentry_dsn:
            import sentry_sdk  # noqa: PLC0415 (only imported when Sentry is configured)

            sentry_sdk.capture_exception(exc)
        # RequestIdMiddleware sits outermost, above Starlette's own
        # ServerErrorMiddleware, which builds this response after that
        # middleware's frame has already unwound. The var survives that
        # unwind, so it is still readable here.
        request_id = request_id_var.get()
        return JSONResponse(
            status_code=500,
            content={
                "detail": "An internal server error occurred",
                "request_id": request_id,
            },
            headers={REQUEST_ID_HEADER: request_id} if request_id else None,
        )
