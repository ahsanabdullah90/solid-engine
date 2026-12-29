"""The API serves no page that runs another site's script."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.screens import NOT_BUILT


@pytest.mark.parametrize("address", ["/docs", "/redoc", "/docs/oauth2-redirect"])
def test_the_api_documentation_pages_are_not_served(address: str) -> None:
    assert TestClient(app, base_url="http://localhost").get(address).status_code == 404


def test_the_api_is_still_described_and_its_own_page_names_no_other_site() -> None:
    client = TestClient(app, base_url="http://localhost")

    assert client.get("/openapi.json").status_code == 200
    assert "://" not in NOT_BUILT  # the built page is checked by frontend/scripts/check-outside.mjs
