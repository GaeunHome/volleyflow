"""Records unhandled errors and returns a response with CORS headers."""

import logging
import os
import traceback
from collections.abc import Awaitable, Callable
from contextlib import closing, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from volleyflow.api.dependencies import get_db
from volleyflow.db.models import ErrorEventRow

logger = logging.getLogger("volleyflow.errors")

KEEP_ERRORS = timedelta(days=30)
_PAGES = {
    "developer.html",
    "index.html",
    "ledger.html",
    "member.html",
    "organizer-ledger.html",
    "organizer-members.html",
    "organizer-settings.html",
    "organizer.html",
    "profile.html",
    "report.html",
    "reports.html",
}


def _where(exc: BaseException) -> str:
    """The deepest line of this project's own code the exception passed
    through ("season_roster.py:120 in add_member"); the deepest frame
    overall is always inside a library.
    """
    here = ""
    tb = exc.__traceback__
    while tb is not None:
        frame = tb.tb_frame
        name = frame.f_globals.get("__name__", "")
        if name.startswith("volleyflow.") and not name.endswith("error_reporting"):
            here = f"{Path(frame.f_code.co_filename).name}:{tb.tb_lineno}"
            here += f" in {frame.f_code.co_name}"
        tb = tb.tb_next
    return here or "(unknown location)"


def _route_template(request: Request) -> str:
    path = getattr(request.scope.get("route"), "path", None)
    return path if isinstance(path, str) else ""


def _referring_page(request: Request) -> str | None:
    with suppress(ValueError):
        page = urlsplit(request.headers.get("referer", "")).path.rsplit("/", 1)[-1]
        if page in _PAGES:
            return page
    return None


def report_unhandled_error(path: str, exc: Exception) -> str:
    """Logs the traceback and returns the reference for the stored event."""
    reference = f"error-{uuid4().hex}"
    logger.error(
        "%s %s on %s (%s)",
        reference,
        type(exc).__name__,
        path,
        _where(exc),
        exc_info=exc,
    )
    return reference


def store_error_event(request: Request, exc: Exception, reference: str) -> None:
    """Keeps the crash as a row for the developer's overview and drops
    rows older than KEEP_ERRORS.

    Uses the app's own get_db (honouring a test override), rolled back
    first in case the crash left it mid-transaction. Never raises:
    failing to record an error must not cause a second one.
    """
    provider = request.app.dependency_overrides.get(get_db, get_db)
    try:
        with closing(provider()) as sessions:
            db = next(sessions)
            db.rollback()
            now = datetime.now(UTC).replace(tzinfo=None)
            db.add(
                ErrorEventRow(
                    occurred_at=now,
                    method=request.method,
                    path=_route_template(request),
                    page=_referring_page(request),
                    error_type=type(exc).__name__,
                    message=f"{reference}: {exc}"[:500],
                    location=_where(exc),
                )
            )
            db.query(ErrorEventRow).filter(
                ErrorEventRow.occurred_at < now - KEEP_ERRORS
            ).delete()
            db.commit()
    except Exception as store_error:
        logger.error(
            "Could not store %s (%s)",
            reference,
            type(store_error).__name__,
            exc_info=store_error,
        )


class ErrorReportingMiddleware(BaseHTTPMiddleware):
    """Answers unhandled exceptions without losing CORS headers.

    A handler registered with `@app.exception_handler(Exception)`
    attaches to Starlette's ServerErrorMiddleware, outside
    CORSMiddleware, so its response has no Access-Control-Allow-Origin
    header and the browser reports a CORS error instead of the 500. As
    a middleware added before CORS, the response here passes back out
    through it.
    """

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        try:
            return await call_next(request)
        except Exception as exc:
            reference = report_unhandled_error(_route_template(request), exc)
            # Stored where the app provides a store (main.py). In a worker
            # thread, so a store waiting on a dead database does not stall
            # the event loop.
            store = getattr(request.app.state, "error_store", None)
            if store is not None:
                await run_in_threadpool(store, request, exc, reference)
            # Browser checks in local sign-in mode read the traceback.
            if os.environ.get("VOLLEYFLOW_DEV_LOGIN") == "1":
                return JSONResponse(
                    status_code=500,
                    content={
                        "detail": f"{type(exc).__name__}: {exc}",
                        "traceback": traceback.format_exc().splitlines()[-25:],
                    },
                )
            return JSONResponse(
                status_code=500, content={"detail": "Internal server error"}
            )
