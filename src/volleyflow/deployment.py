"""Public deployment addresses for the API and LINE notices."""

import os

_DEFAULT_ORIGIN = "https://marksu1104.github.io"
_DEFAULT_APP_URL = "https://liff.line.me/2011156233-6CouG6VI"
_DEFAULT_LEDGER_URL = "https://liff.line.me/2011156233-SWicoUre"


def allowed_origins() -> list[str]:
    configured = os.environ.get("VOLLEYFLOW_ALLOWED_ORIGINS") or _DEFAULT_ORIGIN
    return [origin for value in configured.split(",") if (origin := value.strip())]


def app_url() -> str:
    return os.environ.get("VOLLEYFLOW_APP_URL") or _DEFAULT_APP_URL


def ledger_url() -> str:
    return os.environ.get("VOLLEYFLOW_LEDGER_URL") or _DEFAULT_LEDGER_URL
