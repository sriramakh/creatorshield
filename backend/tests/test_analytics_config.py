"""Usage analytics are off unless a Umami website ID is configured."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings, get_settings
from app.main import app

SITE_ID = "0b6f7a1e-4c2d-4e8f-9a3b-5c6d7e8f9a0b"
ENV_EXAMPLE = Path(__file__).resolve().parents[2] / ".env.example"


@pytest.fixture
def no_analytics_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """Settings read only what each test passes, not the developer's shell."""
    monkeypatch.delenv("ANALYTICS_WEBSITE_ID", raising=False)
    return monkeypatch


def test_analytics_are_off_by_default() -> None:
    with TestClient(app) as client:
        assert client.get("/api/config").json()["analytics"] is None


def test_config_exposes_the_umami_site_when_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "analytics_website_id", SITE_ID)
    monkeypatch.setattr(get_settings(), "analytics_domains", "app.caegis.club")
    with TestClient(app) as client:
        analytics = client.get("/api/config").json()["analytics"]
    assert analytics == {"website_id": SITE_ID, "src": "/u/script.js", "domains": "app.caegis.club"}


def test_missing_website_id_leaves_analytics_off(no_analytics_env: pytest.MonkeyPatch) -> None:
    assert Settings(_env_file=None).analytics_website_id is None


@pytest.mark.parametrize("blank", ["", " ", "   ", "\t", " \t\n "])
def test_blank_website_id_from_the_environment_leaves_analytics_off(
    no_analytics_env: pytest.MonkeyPatch, blank: str
) -> None:
    no_analytics_env.setenv("ANALYTICS_WEBSITE_ID", blank)
    assert Settings(_env_file=None).analytics_website_id is None


@pytest.mark.parametrize("blank", ["", "   "])
def test_blank_website_id_passed_directly_leaves_analytics_off(blank: str) -> None:
    assert Settings(_env_file=None, analytics_website_id=blank).analytics_website_id is None


def test_valid_website_id_is_kept(no_analytics_env: pytest.MonkeyPatch) -> None:
    no_analytics_env.setenv("ANALYTICS_WEBSITE_ID", SITE_ID)
    assert Settings(_env_file=None).analytics_website_id == SITE_ID


@pytest.mark.parametrize(
    "bad",
    [
        "<script>",
        "not-a-uuid",
        SITE_ID[:-1],
        SITE_ID + "0",
        f" {SITE_ID} ",
        "0b6f7a1e 4c2d 4e8f 9a3b 5c6d7e8f9a0b",
    ],
)
def test_invalid_website_id_still_fails(no_analytics_env: pytest.MonkeyPatch, bad: str) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, analytics_website_id=bad)


def test_env_example_loads_unchanged(no_analytics_env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Copying .env.example to .env must start the app, with analytics off (its ID is blank)."""
    text = ENV_EXAMPLE.read_text(encoding="utf-8")
    assert "\nANALYTICS_WEBSITE_ID=\n" in text, "the example should ship with analytics off"
    env_file = tmp_path / ".env"
    env_file.write_text(text, encoding="utf-8")
    settings = Settings(_env_file=env_file)
    assert settings.analytics_website_id is None
    assert settings.analytics_script_src == "/u/script.js"
    assert settings.analytics_domains == ""
