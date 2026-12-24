"""Runs the demo seed against the app itself.

Docker's smoke test runs it against a real server; this finds a rule the
seed no longer follows before anything is pushed.
"""

from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from scripts import seed_dev
from tests.api.conftest import client as client


@pytest.fixture(autouse=True)
def _local_server(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def request(method: str, url: str, **kwargs: Any) -> Any:
        kwargs.pop("timeout")
        return client.request(method, url.removeprefix(seed_dev.API), **kwargs)

    monkeypatch.setattr(httpx, "request", request)
    monkeypatch.setattr(
        httpx, "post", lambda url, **kwargs: request("POST", url, **kwargs)
    )


def test_the_seed_still_follows_every_rule_of_the_app() -> None:
    assert seed_dev.main() == 0

    [club] = seed_dev.call("GET", "/clubs", seed_dev.ORGANIZER)
    assert club["name"] == seed_dev.CLUB_NAME
    members = seed_dev.call("GET", f"/clubs/{club['id']}/members", seed_dev.ORGANIZER)
    linked = {m["name"] for m in members if m["linked"]}
    assert linked == {seed_dev.ORGANIZER, "阿凱", "林書妤", "詠晴"}


def test_a_second_run_says_how_to_remove_the_first() -> None:
    seed_dev.main()

    with pytest.raises(SystemExit, match=r"payments recorded(.|\n)*--drop-club"):
        seed_dev.main()
