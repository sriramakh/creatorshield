"""Test configuration.

Tests use the separate ``creatorshield_test`` database, a temporary storage
directory, inline job execution and the mock AI provider. No paid API is called.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

_STORAGE = tempfile.mkdtemp(prefix="creatorshield-test-")
os.environ.update(
    {
        "APP_ENV": "test",
        "DATABASE_URL": os.environ.get(
            "TEST_DATABASE_URL",
            "postgresql+psycopg://creatorshield:creatorshield_dev@localhost:5432/creatorshield_test",
        ),
        "USE_JOB_QUEUE": "false",
        "STORAGE_DIR": _STORAGE,
        "AI_PROVIDER": "mock",
        "ANTHROPIC_API_KEY": "",
        "OPENAI_API_KEY": "",
        "LOG_LEVEL": "WARNING",
        # Tests call app.jobs.run_maintenance directly; no background loop.
        "MAINTENANCE_INTERVAL_SECONDS": "0",
        "REQUIRE_LOGIN": "false",
        "PILOT_USERNAME": "",
        "PILOT_PASSWORD_HASH": "",
        "AGENCY_ID": "",
        # Connected accounts: test credentials; HTTP goes to tests/fake_platforms.py
        "TOKEN_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "INSTAGRAM_APP_ID": "test-ig-app",
        "INSTAGRAM_APP_SECRET": "test-ig-secret",
        "GOOGLE_CLIENT_ID": "test-google-client",
        "GOOGLE_CLIENT_SECRET": "test-google-secret",
        "YOUTUBE_CAPTIONS_SCOPE": "false",
        # Fixed limits so tests do not depend on a developer's backend/.env. The
        # synthetic clips are short; 60 s keeps the "too long" fixture small.
        "MAX_DURATION_SECONDS": "60",
        "MAX_UPLOAD_MB": "200",
        "IMPORT_MAX_SECONDS": "60",
        "MIN_FRAMES": "16",
        "MAX_FRAMES": "16",
    }
)

import app.tenancy  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import Base, get_engine  # noqa: E402

# Test fixtures read and write with plain sessions: they act in the default workspace.
app.tenancy.UNBOUND_FALLBACK = app.tenancy.DEFAULT_WORKSPACE_ID

REPO = Path(__file__).resolve().parents[2]
SAMPLES = REPO / "samples"


def admin_engine():  # type: ignore[no-untyped-def]
    """The database owner (no SET ROLE): builds the schema and cleans up between tests.

    The app's own engine (app.db.get_engine) runs as the row-level-security role, like production.
    """
    from sqlalchemy import create_engine

    return create_engine(get_settings().database_url, pool_pre_ping=True)


@pytest.fixture(scope="session", autouse=True)
def _database() -> Iterator[None]:
    from sqlalchemy import text

    import app.models  # noqa: F401
    from app.tenancy import tenant_security_ddl

    get_settings.cache_clear()
    engine = admin_engine()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        for stmt in tenant_security_ddl():
            conn.execute(text(stmt))
    _ensure_default_workspace(engine)
    yield
    get_engine().dispose()
    Base.metadata.drop_all(engine)
    engine.dispose()
    shutil.rmtree(_STORAGE, ignore_errors=True)


def _ensure_default_workspace(engine) -> None:  # type: ignore[no-untyped-def]
    from sqlalchemy import text

    from app.tenancy import DEFAULT_WORKSPACE_ID

    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO workspaces (id, created_at, updated_at, name, kind, plan, status, "
                "review_limit, usage_alerts, notes) VALUES (:id, now(), now(), 'Pilot workspace', "
                "'agency', 'pilot', 'active', NULL, '[]', '') ON CONFLICT (id) DO NOTHING"
            ),
            {"id": str(DEFAULT_WORKSPACE_ID)},
        )


@pytest.fixture(autouse=True)
def _clean_tables() -> Iterator[None]:
    yield
    engine = admin_engine()
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())
    _ensure_default_workspace(engine)
    engine.dispose()
    from app.accounts import _CACHE

    _CACHE.clear()


@pytest.fixture
def settings_override() -> Iterator[None]:
    """Clears the settings cache after a test that mutates os.environ."""
    yield
    get_settings.cache_clear()


@pytest.fixture(scope="session")
def sample_promo_en() -> Path:
    path = SAMPLES / "sample_promo_en.mp4"
    if not path.exists():
        pytest.skip("run samples/generate_samples.py first")
    return path


@pytest.fixture(scope="session")
def long_video(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A synthetic 62-second clip (exceeds the 60s limit)."""
    out = tmp_path_factory.mktemp("media") / "long.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=160x284:d=62",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=16000:cl=mono",
            "-t",
            "62",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-c:a",
            "aac",
            "-shortest",
            str(out),
        ],
        check=True,
    )
    return out
