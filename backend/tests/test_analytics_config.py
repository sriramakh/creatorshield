"""Usage analytics are off unless a Umami website ID is configured."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings, get_settings
from app.main import app

SITE_ID = "0b6f7a1e-4c2d-4e8f-9a3b-5c6d7e8f9a0b"


def test_analytics_are_off_by_default() -> None:
    with TestClient(app) as client:
        assert client.get("/api/config").json()["analytics"] is None


def test_config_exposes_the_umami_site_when_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "analytics_website_id", SITE_ID)
    monkeypatch.setattr(get_settings(), "analytics_domains", "app.caegis.club")
    with TestClient(app) as client:
        analytics = client.get("/api/config").json()["analytics"]
    assert analytics == {"website_id": SITE_ID, "src": "/u/script.js", "domains": "app.caegis.club"}


def test_website_id_must_look_like_a_uuid() -> None:
    with pytest.raises(ValidationError):
        Settings(analytics_website_id="<script>")
