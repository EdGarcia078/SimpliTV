import sys
from datetime import datetime, timedelta, timezone
from secrets import token_urlsafe

from sqlalchemy import delete
from sqlalchemy.dialects.sqlite import insert
from sqlmodel import Session, select

from app.core.security import session_token_key
from app.db.session import DEFAULT_ADMIN_USERNAME
from app.models.user import AdminSetupCode, User, UserSession

SETUP_CODE_MINUTES = 15
MAX_SETUP_ATTEMPTS = 8


def pending_admin(session: Session) -> User | None:
    return session.exec(select(User).where(
        User.username == DEFAULT_ADMIN_USERNAME,
        User.role == "admin",
        User.is_active.is_(True),
        User.must_change_password.is_(True),
    )).first()


def issue_admin_setup_code(session: Session) -> None:
    """Rotate the console code after migrations and before accepting requests."""
    user = pending_admin(session)
    if user is None:
        return

    code = token_urlsafe(24)
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=SETUP_CODE_MINUTES)
    statement = insert(AdminSetupCode).values(
        user_id=user.id, digest=session_token_key(code), expires_at=expires_at, failed_attempts=0,
    )
    session.execute(statement.on_conflict_do_update(
        index_elements=[AdminSetupCode.user_id],
        set_={
            "digest": statement.excluded.digest,
            "expires_at": statement.excluded.expires_at,
            "failed_attempts": 0,
        },
    ))
    session.execute(delete(UserSession).where(UserSession.user_id == user.id))
    session.commit()
    print(
        f"SimpliTV · Código de configuración inicial (válido por {SETUP_CODE_MINUTES} min): {code}",
        file=sys.stderr,
        flush=True,
    )
