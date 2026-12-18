import runpy
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from volleyflow import deployment
from volleyflow.db.models import SeasonRow

_PACKAGE = Path(__file__).resolve().parents[1] / "src/volleyflow"


@pytest.mark.parametrize("value", [None, ""])
def test_missing_address_settings_use_the_production_defaults(
    monkeypatch: pytest.MonkeyPatch, db_session: Session, value: str | None
) -> None:
    for name in (
        "VOLLEYFLOW_ALLOWED_ORIGINS",
        "VOLLEYFLOW_APP_URL",
        "VOLLEYFLOW_LEDGER_URL",
    ):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)

    api = runpy.run_path(str(_PACKAGE / "api/main.py"))
    notices = runpy.run_path(str(_PACKAGE / "notify/reminders.py"))
    cors = next(
        m for m in api["app"].user_middleware if m.cls.__name__ == "CORSMiddleware"
    )
    due = notices["FeeDue"](1, Decimal(500), Decimal(0), Decimal(500))
    notice = notices["fee_notice_text"](db_session, SeasonRow(id=15, club_id=7), due)

    assert cors.kwargs["allow_origins"] == ["https://marksu1104.github.io"]
    assert notices["APP_URL"] == "https://liff.line.me/2011156233-6CouG6VI"
    assert notice.splitlines()[-1] == "https://liff.line.me/2011156233-SWicoUre?club=7"


def test_address_settings_override_the_deployment_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "VOLLEYFLOW_ALLOWED_ORIGINS", "https://club.example, https://preview.example,"
    )
    monkeypatch.setenv("VOLLEYFLOW_APP_URL", "https://liff.line.me/member-fixture")
    monkeypatch.setenv("VOLLEYFLOW_LEDGER_URL", "https://liff.line.me/ledger-fixture")

    assert deployment.allowed_origins() == [
        "https://club.example",
        "https://preview.example",
    ]
    assert deployment.app_url() == "https://liff.line.me/member-fixture"
    assert deployment.ledger_url() == "https://liff.line.me/ledger-fixture"
