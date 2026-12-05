"""Workspace isolation: one database, many customers, enforced by Postgres row-level security.

Every row of customer data carries a ``workspace_id``. The database itself refuses to show or change
another workspace's rows, so a query that forgets a filter cannot leak data:

* The app's connections run as the non-superuser role ``creatorshield_app`` (``SET ROLE`` on
  connect).
  Superusers and table owners skip row-level security; this role does not.
* Each transaction states its workspace with ``set_config('app.workspace_id', ..., true)`` (see
  ``_apply_workspace``). Policies only show rows of that workspace, and new rows get it by default.
* With no workspace set, tenant tables look empty and inserts fail: the default is "nothing".
* System work that must see every workspace (retention, the worker looking up a job's workspace,
  billing webhooks, the admin page) opts in explicitly with ``system_session()``.

Non-tenant tables (workspaces, users, sessions, billing records) have no row-level security; only
system code and the auth layer read them.
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Iterator
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

# The workspace that existed before multi-tenancy (the pilot agency's data) and the one used by
# local
# development and tests when login is not required.
DEFAULT_WORKSPACE_ID = uuid.UUID("00000000-0000-4000-8000-000000000001")
APP_ROLE = "creatorshield_app"

TENANT_TABLES = (
    "analyses",
    "findings",
    "platform_connections",
    "rights_records",
    "media_fingerprints",
    "paid_lookups",
    "brand_briefs",
    "workspace_settings",
    "analysis_stats",
    "usage_events",
    "chat_messages",
    "ai_usage",
)
# Server-side default for workspace_id: the transaction's workspace (NULL, so the insert fails, if
# unset).
WORKSPACE_DEFAULT_SQL = "nullif(current_setting('app.workspace_id', true), '')::uuid"
_POLICY_SQL = (
    "workspace_id = nullif(current_setting('app.workspace_id', true), '')::uuid "
    "OR current_setting('app.bypass_rls', true) = 'on'"
)


def tenant_security_ddl() -> list[str]:
    """Statements that create the app role, grant it table access and enable the policies.

    Idempotent; run by the migration and by the test setup (which builds tables with create_all).
    """
    # Only fixed names from this module go into these statements (no user input).
    stmts = [
        f"""DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
                CREATE ROLE {APP_ROLE} NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
            END IF;
        END $$""",  # noqa: S608
        f"GRANT {APP_ROLE} TO CURRENT_USER",
        f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}",
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {APP_ROLE}",
        f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {APP_ROLE}",
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA public "
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {APP_ROLE}",
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO {APP_ROLE}",
    ]
    for table in TENANT_TABLES:
        stmts += [
            f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY",
            f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY",
            f"DROP POLICY IF EXISTS workspace_isolation ON {table}",
            f"CREATE POLICY workspace_isolation ON {table} "
            f"USING ({_POLICY_SQL}) WITH CHECK ({_POLICY_SQL})",
        ]
    return stmts


# --------------------------------------------------------------------------------- sessions


def _set_role(dbapi_conn: Any, _record: Any) -> None:
    cur = dbapi_conn.cursor()
    try:
        cur.execute(f"SET ROLE {APP_ROLE}")
    finally:
        cur.close()
    dbapi_conn.commit()


def install_role(engine: Engine) -> None:
    """Every pooled connection of the app engine runs as the row-level-security role."""
    if engine.dialect.name == "postgresql":
        event.listen(engine, "connect", _set_role)


# Workspace for sessions nobody scoped (neither bind_workspace nor bind_system). None in the app:
# such a
# session sees no customer data. The test suite sets it to DEFAULT_WORKSPACE_ID for its own
# fixtures.
UNBOUND_FALLBACK: uuid.UUID | None = None


@event.listens_for(Session, "after_begin")
def _apply_workspace(session: Session, _transaction: Any, connection: Any) -> None:
    if connection.dialect.name != "postgresql":
        return
    if "workspace_id" in session.info or "system" in session.info:
        ws = session.info.get("workspace_id")
    else:
        ws = UNBOUND_FALLBACK
    bypass = bool(session.info.get("system"))
    connection.execute(
        text(
            "SELECT set_config('app.workspace_id', :ws, true), "
            "set_config('app.bypass_rls', :bypass, true)"
        ),
        {"ws": str(ws) if ws else "", "bypass": "on" if bypass else "off"},
    )


def bind_workspace(session: Session, workspace_id: uuid.UUID | str | None) -> Session:
    """Scope a session to one workspace (takes effect from its next transaction)."""
    session.info["workspace_id"] = uuid.UUID(str(workspace_id)) if workspace_id else None
    session.info["system"] = False
    return session


def bind_system(session: Session) -> Session:
    """Let a session see every workspace (retention, billing, admin, job lookup)."""
    session.info["workspace_id"] = None
    session.info["system"] = True
    return session


@contextlib.contextmanager
def workspace_session(workspace_id: uuid.UUID | str) -> Iterator[Session]:
    from app.db import get_sessionmaker

    with get_sessionmaker()() as db:
        yield bind_workspace(db, workspace_id)


@contextlib.contextmanager
def system_session() -> Iterator[Session]:
    from app.db import get_sessionmaker

    with get_sessionmaker()() as db:
        yield bind_system(db)


def workspace_of_analysis(analysis_id: uuid.UUID | str) -> uuid.UUID | None:
    """The workspace an analysis belongs to (None if it no longer exists)."""
    from sqlalchemy import select

    from app.models import Analysis

    with system_session() as db:
        return db.scalar(
            select(Analysis.workspace_id).where(Analysis.id == uuid.UUID(str(analysis_id)))
        )
