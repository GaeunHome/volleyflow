"""FastAPI application entry point."""

import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DataError

from volleyflow.api import line_webhook
from volleyflow.api.access_logging import AccessLogFilter
from volleyflow.api.error_reporting import ErrorReportingMiddleware, store_error_event
from volleyflow.api.routes import router
from volleyflow.deployment import allowed_origins
from volleyflow.pricing import PricingError

logger = logging.getLogger(__name__)

# Swagger UI and the OpenAPI schema map the whole API, so they are off
# unless VOLLEYFLOW_DOCS=1 (local only).
_DOCS_ENABLED = os.environ.get("VOLLEYFLOW_DOCS") == "1"


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    access_logger = logging.getLogger("uvicorn.access")
    redact_tokens = AccessLogFilter()
    access_logger.addFilter(redact_tokens)
    try:
        yield
    finally:
        access_logger.removeFilter(redact_tokens)


app = FastAPI(
    title="VolleyFlow",
    docs_url="/docs" if _DOCS_ENABLED else None,
    redoc_url="/redoc" if _DOCS_ENABLED else None,
    openapi_url="/openapi.json" if _DOCS_ENABLED else None,
    lifespan=_lifespan,
)

# Local pages on another port, or on a phone on the same network, are
# allowed only when local sign-in is on. Private IPv4 ranges only (RFC
# 1918).
_PRIVATE_LAN_ORIGIN = (
    r"http://(localhost|127\.0\.0\.1|\[::1\]"
    r"|10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
    r"|192\.168\.\d{1,3}\.\d{1,3}"
    r"|172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})(:\d+)?"
)
_dev_login = os.environ.get("VOLLEYFLOW_DEV_LOGIN") == "1"

# Order matters: middleware added later wraps middleware added earlier, so a
# caught error's response still passes out through CORS.
app.add_middleware(ErrorReportingMiddleware)
# Crashes are kept for the developer's overview, not only logged.
app.state.error_store = store_error_event
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins(),
    allow_origin_regex=_PRIVATE_LAN_ORIGIN if _dev_login else None,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router)

# The LINE assistant. Without the switch the address does not exist.
if os.environ.get("VOLLEYFLOW_ASSISTANT") == "1":
    app.include_router(line_webhook.router)


@app.exception_handler(PricingError)
async def pricing_error(_request: Request, exc: PricingError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_400_BAD_REQUEST, content={"detail": str(exc)}
    )


@app.exception_handler(DataError)
async def unstorable_value(_request: Request, exc: DataError) -> JSONResponse:
    """A value the database cannot hold, such as an id past the integer
    range: the request's fault, so it is refused rather than reported as
    a crash, which would push real ones off the developer's page.
    """
    logger.warning("Refused a value the database cannot hold (%s)", type(exc.orig))
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={"detail": "A value in the request is out of range"},
    )


@app.get("/health")
def health() -> dict[str, str]:
    """Liveness check. Touches no database, so pinging it to keep the
    free Render instance awake does not also wake Neon.
    """
    return {"status": "ok"}
