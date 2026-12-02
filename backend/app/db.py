from __future__ import annotations

from collections.abc import Iterator
from functools import lru_cache

from fastapi import Request
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    pass


@lru_cache
def get_engine() -> Engine:
    """The app's engine. Its connections run as the row-level-security role (app.tenancy)."""
    from app.tenancy import install_role

    engine = create_engine(get_settings().database_url, pool_pre_ping=True)
    install_role(engine)
    return engine


@lru_cache
def get_sessionmaker() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


def get_db(request: Request) -> Iterator[Session]:
    """FastAPI dependency: a request-scoped session that only sees the caller's workspace.

    The auth middleware puts the signed-in workspace on ``request.state.workspace_id``. A request
    without one (only possible on public routes) gets a session that sees no customer data.
    """
    from app.tenancy import bind_workspace

    session = get_sessionmaker()()
    bind_workspace(session, getattr(request.state, "workspace_id", None))
    try:
        yield session
    finally:
        session.close()
