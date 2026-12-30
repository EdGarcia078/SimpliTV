import asyncio
import json
import re
from datetime import datetime, timedelta, timezone
from secrets import compare_digest
from time import monotonic_ns
from typing import Optional

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, or_, update
from sqlmodel import Session, select
from starlette.concurrency import run_in_threadpool

from app.services.languages import Message, current_language, exception_detail
from app.api.deps import (
    _find_valid_user_session,
    get_current_user,
    get_current_user_for_streaming,
    get_current_user_unrestricted,
)
from app.core.config import settings
from app.core.request_security import get_client_ip, login_rate_limiter
from app.core.security import (
    SESSION_COOKIE_NAME,
    as_utc,
    generate_session_token,
    get_session_absolute_expiry,
    get_session_expiry,
    hash_password,
    perform_dummy_password_check,
    session_cookie_max_age,
    session_token_key,
    session_token_matches,
    verify_password,
)
from app.db.session import get_session
from app.models.channel import Channel
from app.models.user import AdminSetupCode, LoginRequest, User, UserRead, UserSession
from app.services.account_policy import AccountPolicy, POLICY_ID, validate_account_password
from app.services.admin_setup import MAX_SETUP_ATTEMPTS, pending_admin
from app.services.access_realtime import build_user_access_fingerprint
from app.api.live_checks import commit_access_change, live_check, wait_for_access_change
from app.services.access import (
    channel_is_sensitive,
    get_group_channel_ids_expanded,
    get_or_create_user_preference,
    get_user_blocked_channel_ids,
    replace_user_blocked_channels,
    user_can_access_channel,
)
from app.services.viewer_presence import viewer_presence

router = APIRouter(prefix="/auth", tags=["Authentication"])
_PLAYBACK_CLIENT = re.compile(r"([0-9a-f]{32}):([1-9][0-9]{0,14})")


class ProfileUpdateRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    username: Optional[str] = Field(default=None, max_length=50)
    new_password: Optional[str] = Field(default=None, max_length=128)


class MandatoryPasswordChangeRequest(BaseModel):
    setup_code: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=1, max_length=128)


class PasswordVerificationRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)


class ViewerPreferencesUpdateRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    blocked_channel_ids: Optional[list[int]] = Field(default=None, max_length=10000)
    sensitive_content_enabled: Optional[bool] = None


def _user_read(user: User) -> UserRead:
    return UserRead(
        id=user.id,  # type: ignore[arg-type]
        username=user.username,
        role=user.role,
        is_active=user.is_active,
        must_change_password=user.must_change_password,
        created_at=user.created_at,
        last_login_at=user.last_login_at,
    )



def _request_session_token(
    session_cookie: Optional[str],
    authorization: Optional[str],
) -> Optional[str]:
    if session_cookie:
        return session_cookie
    if authorization and authorization.startswith("Bearer "):
        return authorization[7:].strip() or None
    return None

def _set_session_cookie(response: Response, token: str, expires_at: datetime) -> None:
    """Set a revocable session cookie compatible with HTTP LAN and optional HTTPS."""
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=session_cookie_max_age(expires_at),
        httponly=True,
        samesite="lax",
        secure=settings.SECURE_COOKIES,
        path="/",
    )


def _delete_session_cookie(response: Response) -> None:
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.SECURE_COOKIES,
    )


def _require_current_password(user: User, password: str) -> None:
    if not verify_password(password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=Message("auth.invalid_current_password"),
        )


def _validate_password_or_400(db: Session, password: str, username: str) -> None:
    try:
        validate_account_password(db, password, username)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=exception_detail(exc),
        ) from exc


def _viewer_preferences_payload(session: Session, user: User) -> dict:
    preference = get_or_create_user_preference(session, user)
    granted_ids = get_group_channel_ids_expanded(session, user)
    blocked_ids = get_user_blocked_channel_ids(session, user)

    if not granted_ids:
        channels = []
    else:
        channels = session.exec(
            select(Channel).where(Channel.id.in_(granted_ids)).order_by(Channel.display_order, Channel.id)
        ).all()

    if not preference.sensitive_content_enabled:
        channels = [channel for channel in channels if not channel_is_sensitive(channel)]

    visible_option_ids = {channel.id for channel in channels}
    return {
        "sensitive_content_enabled": bool(preference.sensitive_content_enabled),
        "blocked_channel_ids": sorted(blocked_ids & visible_option_ids),
        "channels": [
            {
                "id": channel.id,
                "name": channel.name,
                "blocked": channel.id in blocked_ids,
            }
            for channel in channels
        ],
    }


@router.post("/login", response_model=UserRead, summary="User Login")
def login(
    credentials: LoginRequest,
    request: Request,
    response: Response,
    session: Session = Depends(get_session),
) -> UserRead:
    """Authenticate with generic failures, brute-force controls and a hashed session."""
    username = credentials.username.strip()
    client_ip = get_client_ip(request)
    allowed, retry_after = login_rate_limiter.check(client_ip, username)
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=Message("auth.too_many_sign_in_attempts_try_again"),
            headers={"Retry-After": str(retry_after)},
        )

    user = session.exec(select(User).where(User.username == username)).first()
    if user is None:
        perform_dummy_password_check(credentials.password)
        login_rate_limiter.record_failure(client_ip, username)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=Message("auth.invalid_credentials"),
        )

    password_ok = verify_password(credentials.password, user.password_hash)
    if not password_ok or not user.is_active or user.must_change_password:
        login_rate_limiter.record_failure(client_ip, username)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=Message("auth.invalid_credentials"),
        )

    login_rate_limiter.record_success(client_ip, username)
    return _start_session(session, user, request, response)


def _start_session(session: Session, user: User, request: Request, response: Response) -> UserRead:
    now = datetime.now(timezone.utc)
    user.last_login_at = now
    session.add(user)

    token = generate_session_token()
    absolute_expiry = get_session_absolute_expiry(now)
    policy = session.get(AccountPolicy, POLICY_ID)
    expiry = absolute_expiry if policy else get_session_expiry(now=now, absolute_expiry=absolute_expiry)
    user_session = UserSession(
        session_token=session_token_key(token),
        user_id=user.id,  # type: ignore[arg-type]
        created_at=now,
        last_activity_at=now,
        user_agent=request.headers.get("user-agent", "")[:256] or None,
        expires_at=expiry,
        absolute_expires_at=absolute_expiry,
    )
    session.add(user_session)
    session.commit()
    session.refresh(user)

    _set_session_cookie(response, token, expiry)
    return _user_read(user)


@router.post("/logout", summary="User Logout")
def logout(
    response: Response,
    session_cookie: Optional[str] = Cookie(None, alias=SESSION_COOKIE_NAME),
    authorization: Optional[str] = Header(None),
    session: Session = Depends(get_session),
):
    """Invalidate the current browser/Bearer session and remove its cookie."""
    token = _request_session_token(session_cookie, authorization)
    if token:
        active_session = _find_valid_user_session(session, token)
        if active_session:
            session.delete(active_session)
            commit_access_change(session)

    _delete_session_cookie(response)
    return {"message": Message("auth.signed_out").render(current_language(session))}


@router.get("/me", response_model=UserRead, summary="Get Current User")
def get_me(
    response: Response,
    session_cookie: Optional[str] = Cookie(None, alias=SESSION_COOKIE_NAME),
    current_user: User = Depends(get_current_user_unrestricted),
    session: Session = Depends(get_session),
) -> UserRead:
    """Return the current user and renew cookie sessions up to their hard limit."""
    if session_cookie:
        active_session = _find_valid_user_session(session, session_cookie)
        if active_session is not None and active_session.user_id == current_user.id:
            absolute_expiry = (
                as_utc(active_session.absolute_expires_at)
                if active_session.absolute_expires_at is not None
                else get_session_absolute_expiry(active_session.created_at)
            )
            if session.get(AccountPolicy, POLICY_ID) is None:
                active_session.expires_at = get_session_expiry(absolute_expiry=absolute_expiry)
                session.add(active_session)
                session.commit()
                _set_session_cookie(response, session_cookie, active_session.expires_at)
            else:
                _set_session_cookie(response, session_cookie, absolute_expiry)

    return _user_read(current_user)


@router.post("/activity", status_code=204)
def record_activity(
    response: Response,
    session_cookie: Optional[str] = Cookie(None, alias=SESSION_COOKIE_NAME),
    authorization: Optional[str] = Header(None),
    playback_channel: Optional[str] = Header(None, alias="X-SimpliTV-Playback-Channel"),
    playback_client: Optional[str] = Header(None, alias="X-SimpliTV-Playback-Client"),
    session: Session = Depends(get_session),
) -> None:
    token = _request_session_token(session_cookie, authorization)
    active = _find_valid_user_session(session, token) if token else None
    user = session.get(User, active.user_id) if active else None
    if user is None or not user.is_active:
        raise HTTPException(status_code=401, detail=Message("auth.authentication_required"))

    playback_stopped = _record_playback_activity(session, active, user, playback_channel, playback_client)
    if playback_stopped:
        return

    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(seconds=10)
    absolute_expiry = as_utc(active.absolute_expires_at)
    if active.last_activity_at is None or as_utc(active.last_activity_at) <= cutoff:
        session.execute(
            update(UserSession)
            .where(
                UserSession.id == active.id,
                UserSession.public_id == active.public_id,
                or_(UserSession.last_activity_at.is_(None), UserSession.last_activity_at <= cutoff),
            )
            .values(last_activity_at=now),
            execution_options={"synchronize_session": False},
        )
        session.commit()
    if session_cookie and session.get(AccountPolicy, POLICY_ID) is not None:
        _set_session_cookie(response, session_cookie, absolute_expiry)


def _record_playback_activity(
    session: Session, active: UserSession, user: User, channel: str | None, client: str | None
) -> bool:
    """Update presence separately from session renewal. Return true for explicit stops."""
    if (
        user.must_change_password or active.id is None or not channel or len(channel) > 19
        or not channel.isascii() or not channel.isdecimal()
    ):
        return False

    channel_id = int(channel)
    if channel_id > 2**63 - 1:
        return False
    if client is None:
        if not channel_id:
            return False
        # Open players from before the deploy have one presence entry per session.
        page, sequence = "", monotonic_ns()
    else:
        match = _PLAYBACK_CLIENT.fullmatch(client)
        if match is None:
            return False
        page, sequence_text = match.groups()
        sequence = int(sequence_text)

    stopping = channel_id == 0
    if not stopping and (
        session.get(Channel, channel_id) is None or not user_can_access_channel(session, user, channel_id)
    ):
        channel_id = 0
    viewer_presence(session.get_bind()).report(active.id, active.public_id, page, sequence, channel_id)
    return stopping


@router.post(
    "/change-default-password",
    response_model=UserRead,
    summary="Complete Required First Password Change",
)
def change_default_password(
    payload: MandatoryPasswordChangeRequest,
    request: Request,
    response: Response,
    session: Session = Depends(get_session),
) -> UserRead:
    """Complete initial setup using the code issued on the server console."""
    user = pending_admin(session)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=Message("auth.initial_setup_has_already_been_completed"),
        )

    invalid_code = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=Message("auth.invalid_setup_code"),
    )
    code = session.get(AdminSetupCode, user.id)
    now = datetime.now(timezone.utc)
    if code is None or as_utc(code.expires_at) <= now or code.failed_attempts >= MAX_SETUP_ATTEMPTS:
        raise invalid_code

    code_matches = (
        AdminSetupCode.user_id == user.id,
        AdminSetupCode.digest == code.digest,
        AdminSetupCode.failed_attempts < MAX_SETUP_ATTEMPTS,
    )
    if not compare_digest(code.digest, session_token_key(payload.setup_code.strip())):
        session.execute(update(AdminSetupCode).where(
            *code_matches, AdminSetupCode.expires_at > now,
        ).values(failed_attempts=AdminSetupCode.failed_attempts + 1).execution_options(
            synchronize_session=False,
        ))
        session.commit()
        raise invalid_code

    _validate_password_or_400(session, payload.new_password, user.username)
    password_hash = hash_password(payload.new_password)
    consumed = session.execute(delete(AdminSetupCode).where(
        *code_matches, AdminSetupCode.expires_at > datetime.now(timezone.utc),
    ).returning(AdminSetupCode.user_id).execution_options(synchronize_session=False)).scalar_one_or_none()
    if consumed is None:
        session.rollback()
        raise invalid_code

    configured = session.execute(update(User).where(
        User.id == user.id,
        User.username == user.username,
        User.role == "admin",
        User.is_active.is_(True),
        User.must_change_password.is_(True),
        User.password_hash == user.password_hash,
    ).values(
        password_hash=password_hash, must_change_password=False,
    ).returning(User.id)).scalar_one_or_none()
    if configured is None:
        session.rollback()
        raise HTTPException(status_code=409, detail=Message("auth.initial_setup_has_already_been_completed"))

    session.execute(delete(UserSession).where(UserSession.user_id == user.id))
    return _start_session(session, user, request, response)


@router.get("/access-events", summary="Subscribe to realtime account access changes")
async def access_events(
    request: Request,
    session_cookie: Optional[str] = Cookie(None, alias=SESSION_COOKIE_NAME),
    current_user: User = Depends(get_current_user_for_streaming),
    session: Session = Depends(get_session, scope="function"),
):
    """Push an SSE event whenever this account's channel authorization changes."""
    bind = session.get_bind()
    user_id = current_user.id
    # Validate the cookie used for all future ticks, including legacy token migration.
    if session_cookie:
        active = await run_in_threadpool(_find_valid_user_session, session, session_cookie)
        if not active or active.user_id != user_id:
            raise HTTPException(status_code=401, detail=Message("auth.authentication_required"))
    last_fingerprint = await run_in_threadpool(build_user_access_fingerprint, session, current_user)

    async def event_stream():
        nonlocal last_fingerprint
        last_sent = asyncio.get_running_loop().time()
        yield "retry: 1000\n\n"
        initial_payload = json.dumps({"revision": last_fingerprint[:16], "initial": True})
        yield f"event: access-update\ndata: {initial_payload}\n\n"

        while True:
            if await request.is_disconnected():
                break

            await wait_for_access_change(bind)

            fingerprint = await live_check(
                bind, session_cookie, user_id, fingerprint=build_user_access_fingerprint,
            )
            if fingerprint is None:
                yield "event: session-invalid\ndata: {}\n\n"
                break

            if fingerprint != last_fingerprint:
                last_fingerprint = fingerprint
                payload = json.dumps({"revision": fingerprint[:16]})
                yield f"event: access-update\ndata: {payload}\n\n"
                last_sent = asyncio.get_running_loop().time()
            elif asyncio.get_running_loop().time() - last_sent >= 15.0:
                yield ": keep-alive\n\n"
                last_sent = asyncio.get_running_loop().time()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store",
            "X-Accel-Buffering": "no",
        },
    )


@router.patch("/me", response_model=UserRead, summary="Update Current User Profile")
def update_me(
    payload: ProfileUpdateRequest,
    session_cookie: Optional[str] = Cookie(None, alias=SESSION_COOKIE_NAME),
    authorization: Optional[str] = Header(None),
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> UserRead:
    """Change username and/or password after verifying the current password."""
    _require_current_password(current_user, payload.current_password)

    changed = False
    if payload.username is not None:
        username = payload.username.strip()
        if len(username) < 3:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=Message("auth.username_too_short"),
            )
        duplicate = session.exec(
            select(User).where(User.username == username, User.id != current_user.id)
        ).first()
        if duplicate:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=Message("auth.that_username_is_already_in_use"),
            )
        if username != current_user.username:
            current_user.username = username
            changed = True

    if payload.new_password is not None and payload.new_password != "":
        _validate_password_or_400(session, payload.new_password, current_user.username)
        if verify_password(payload.new_password, current_user.password_hash):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=Message("auth.new_password_matches_current"),
            )
        current_user.password_hash = hash_password(payload.new_password)
        changed = True

        current_token = _request_session_token(session_cookie, authorization)
        other_sessions = session.exec(
            select(UserSession).where(UserSession.user_id == current_user.id)
        ).all()
        for active in other_sessions:
            if not current_token or not session_token_matches(active.session_token, current_token):
                session.delete(active)

    if changed:
        session.add(current_user)
        commit_access_change(session)
        session.refresh(current_user)

    return _user_read(current_user)


@router.post("/preferences", summary="Unlock Viewer Preferences")
def read_viewer_preferences(
    payload: PasswordVerificationRequest,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    """Return the password-protected viewer channel preferences section."""
    _require_current_password(current_user, payload.current_password)
    return _viewer_preferences_payload(session, current_user)


@router.put("/preferences", summary="Update Viewer Preferences")
def update_viewer_preferences(
    payload: ViewerPreferencesUpdateRequest,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    """Update personal blocked channels and/or sensitive-content mode."""
    _require_current_password(current_user, payload.current_password)

    preference = get_or_create_user_preference(session, current_user)
    if payload.blocked_channel_ids is not None:
        replace_user_blocked_channels(session, current_user, payload.blocked_channel_ids)
    if payload.sensitive_content_enabled is not None:
        preference.sensitive_content_enabled = payload.sensitive_content_enabled
        session.add(preference)

    commit_access_change(session)
    return _viewer_preferences_payload(session, current_user)
