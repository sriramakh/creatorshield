"""Maintenance commands.

python -m app.cli purge-expired       # delete analyses past retention
python -m app.cli delete-all           # delete every analysis and its media
python -m app.cli check-kb             # validate the policy knowledge base
python -m app.cli accounts             # list workspaces, their plan, access and usage
python -m app.cli login-link EMAIL     # print a single-use sign-in link (24 h) for an account;
                                       # an email in ADMIN_EMAILS gets an admin account if needed
"""

from __future__ import annotations

import sys
from datetime import timedelta

from sqlalchemy import select

from app.config import get_settings
from app.jobs import delete_analysis, purge_expired
from app.models import Analysis
from app.policies.kb import load_kb
from app.tenancy import system_session


def _accounts() -> int:
    from app.billing.usage import usage_summary
    from app.models import User, Workspace

    with system_session() as db:
        users = db.scalars(select(User)).all()
        for ws in db.scalars(select(Workspace).order_by(Workspace.created_at)).all():
            emails = ", ".join(u.email for u in users if u.workspace_id == ws.id) or "-"
            usage = usage_summary(db, ws)
            limit = "no limit" if usage["limit"] is None else f"{usage['used']}/{usage['limit']}"
            until = ws.paid_until.date().isoformat() if ws.paid_until else "no end"
            print(f"{ws.id}  {ws.plan:<20} {ws.status:<10} until {until:<10} {limit:<10} {emails}")
    return 0


def _login_link(email: str) -> int:
    from app.accounts import (
        ensure_default_workspace,
        find_user,
        is_admin_email,
        issue_login_token,
        login_link,
        normalize_email,
    )
    from app.models import User
    from app.tenancy import DEFAULT_WORKSPACE_ID

    address = normalize_email(email)
    if not address:
        print("not a valid email address", file=sys.stderr)
        return 2
    with system_session() as db:
        user = find_user(db, address)
        if user is None and is_admin_email(address):
            ensure_default_workspace(db)
            user = User(
                email=address, workspace_id=DEFAULT_WORKSPACE_ID, role="owner", is_admin=True
            )
            db.add(user)
            db.flush()
        if user is None:
            print(f"no account for {address}", file=sys.stderr)
            return 1
        token = issue_login_token(db, user, timedelta(hours=24))
        db.commit()
    print(login_link(token))
    return 0


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "purge-expired":
        with system_session() as db:
            print(f"purged {purge_expired(db)} analyses")
        return 0
    if cmd == "delete-all":
        with system_session() as db:
            rows = db.scalars(select(Analysis)).all()
            for a in rows:
                delete_analysis(db, a)
            print(f"deleted {len(rows)} analyses")
        return 0
    if cmd == "check-kb":
        kb = load_kb(get_settings().policy_kb_path)
        print(f"policy KB {kb.version}: {len(kb.rules)} rules OK")
        return 0
    if cmd == "accounts":
        return _accounts()
    if cmd == "login-link" and len(argv) > 2:
        return _login_link(argv[2])
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
