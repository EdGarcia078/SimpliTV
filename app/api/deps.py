from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import Cookie, Depends, Header, HTTPException, status
from sqlmodel import Session, select

from app.services.languages import Message
from app.core.security import (
    SESSION_COOKIE_NAME,
    as_utc,
    get_session_absolute_expiry,
    is_session_token_digest,
    session_token_key,
)
from app.db.session import get_session
from app.models.user import User, UserSession
from app.services.account_policy import AccountPolicy, POLICY_ID


def session_is_expired(row: UserSession, now: datetime, policy: AccountPolicy | None) -> bool:
    absolute_expiry = (
        as_utc(row.absolute_expires_at)
        if row.absolute_expires_at is not None
        else get_session_absolute_expiry(row.created_at)
    )
    if as_utc(row.expires_at) <= now or absolute_expiry <= now:
        return True
    return (
        policy is not None
        and policy.idle_minutes is not None
        and as_utc(row.last_activity_at or row.created_at)
        + timedelta(minutes=policy.idle_minutes) <= now
    )


def _find_valid_user_session(db: Session, token: str) -> Optional[UserSession]:
    """Find a session by hashed token, transparently migrating legacy plaintext rows."""
    # Generated SimpliTV tokens are ~64 characters. Refuse absurd cookie/Bearer
    # values before hashing/querying them so attacker-controlled headers cannot
    # become oversized database lookup keys. The wider bound preserves any legacy
    # token formats used by older releases.
    if not token or len(token) > 256 or is_session_token_digest(token):
        return None

    now = datetime.now(timezone.utc)
    hashed = session_token_key(token)

    # The reserved prefix was rejected above, so the exact-match fallback can
    # only select a plaintext session from an older release.
    user_session = db.exec(
        select(UserSession).where(UserSession.session_token == hashed)
    ).first()
    legacy = False
    if user_session is None:
        user_session = db.exec(
            select(UserSession).where(UserSession.session_token == token)
        ).first()
        legacy = user_session is not None

    if user_session is None:
        return None

    absolute_expiry = (
        as_utc(user_session.absolute_expires_at)
        if user_session.absolute_expires_at is not None
        else get_session_absolute_expiry(user_session.created_at)
    )
    if session_is_expired(user_session, now, db.get(AccountPolicy, POLICY_ID)):
        db.delete(user_session)
        db.commit()
        return None

    changed = False
    if user_session.absolute_expires_at is None:
        user_session.absolute_expires_at = absolute_expiry
        changed = True
    if legacy:
        user_session.session_token = hashed
        changed = True
    if changed:
        db.add(user_session)
        db.commit()
        db.refresh(user_session)

    return user_session


def _resolve_current_user(
    session_cookie: Optional[str],
    authorization: Optional[str],
    db: Session,
) -> Optional[User]:
    """Resolve an active user from a cookie/Bearer token using ``db``."""
    token = session_cookie
    if not token and authorization and authorization.startswith("Bearer "):
        token = authorization[7:].strip()

    if not token:
        return None

    user_session = _find_valid_user_session(db, token)
    if not user_session:
        return None

    user = db.get(User, user_session.user_id)
    if not user or not user.is_active or user.must_change_password:
        return None

    return user


def get_current_user_optional(
    session_cookie: Optional[str] = Cookie(None, alias=SESSION_COOKIE_NAME),
    authorization: Optional[str] = Header(None),
    db: Session = Depends(get_session),
) -> Optional[User]:
    """Return the active user for a cookie/Bearer session, or ``None``."""
    return _resolve_current_user(session_cookie, authorization, db)


def get_current_user_optional_for_streaming(
    session_cookie: Optional[str] = Cookie(None, alias=SESSION_COOKIE_NAME),
    authorization: Optional[str] = Header(None),
    db: Session = Depends(get_session, scope="function"),
) -> Optional[User]:
    """Authenticate a long-lived response without pinning a pool connection.

    FastAPI normally keeps ``yield`` dependencies alive until a streaming response
    finishes.  SSE and video responses can live for minutes or hours, so their
    request session must instead be closed immediately after the endpoint builds
    the response.  Periodic live authorization checks open their own short-lived
    sessions when needed.
    """
    return _resolve_current_user(session_cookie, authorization, db)


def _require_authenticated_user(user: Optional[User]) -> User:
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=Message("auth.authentication_required"),
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def _require_password_setup(user: User) -> User:
    if user.must_change_password:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=Message("deps.change_the_default_password_before_continuing"),
            headers={"X-SimpliTV-Password-Change-Required": "1"},
        )
    return user


def get_current_user_unrestricted(
    user: Optional[User] = Depends(get_current_user_optional),
) -> User:
    """Require authentication but allow the mandatory first-password-change flow."""
    return _require_authenticated_user(user)


def get_current_user(
    user: User = Depends(get_current_user_unrestricted),
) -> User:
    """Require an active account that has completed first-run password setup."""
    return _require_password_setup(user)


def get_current_user_unrestricted_for_streaming(
    user: Optional[User] = Depends(get_current_user_optional_for_streaming),
) -> User:
    """Streaming equivalent of :func:`get_current_user_unrestricted`."""
    return _require_authenticated_user(user)


def get_current_user_for_streaming(
    user: User = Depends(get_current_user_unrestricted_for_streaming),
) -> User:
    """Authenticate long-lived responses with a function-scoped DB session."""
    return _require_password_setup(user)


def get_current_admin(
    user: User = Depends(get_current_user),
) -> User:
    """Require authenticated user with the ``admin`` role."""
    if user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=Message("admin_audience.access_restricted_administrator_privileges_are_required"),
        )
    return user
