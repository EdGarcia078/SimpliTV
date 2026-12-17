import asyncio
import json
from datetime import datetime, timezone
from typing import TypedDict
from weakref import WeakValueDictionary

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import load_only
from sqlmodel import Session, select

from app.services.languages import Message
from app.api.auth import _request_session_token
from app.api.deps import _find_valid_user_session, get_current_user_for_streaming, session_is_expired
from app.core.security import SESSION_COOKIE_NAME
from app.db.session import get_session
from app.models.channel import Channel
from app.models.user import User, UserSession
from app.services.account_policy import AccountPolicy, POLICY_ID
from app.services.viewer_presence import viewer_presence

router = APIRouter(prefix="/admin", tags=["Admin"])
_PRESENCE_CHECK_SECONDS = 0.5
_VALIDATION_SECONDS = 3.0
_KEEP_ALIVE_SECONDS = 15.0


class AudienceChannel(TypedDict):
    channel_id: int
    name: str
    viewers: list[str]


def read_audience(session: Session, signals: set[tuple[int, str, int]]) -> list[AudienceChannel]:
    if not signals:
        return []

    session_ids = {session_id for session_id, _, _ in signals}
    rows = session.exec(
        select(UserSession, User.username)
        .options(load_only(
            UserSession.id, UserSession.public_id, UserSession.user_id, UserSession.created_at,
            UserSession.expires_at, UserSession.absolute_expires_at, UserSession.last_activity_at,
        ))
        .join(User, User.id == UserSession.user_id)
        .where(
            UserSession.id.in_(session_ids),
            User.is_active.is_(True),
            User.must_change_password.is_(False),
        )
    ).all()
    policy = session.get(AccountPolicy, POLICY_ID)
    now = datetime.now(timezone.utc)
    valid = {
        (active.id, active.public_id): (active.user_id, username)
        for active, username in rows
        if not session_is_expired(active, now, policy)
    }

    viewers_by_channel: dict[int, dict[int, str]] = {}
    for session_id, public_id, channel_id in signals:
        identity = valid.get((session_id, public_id))
        if identity:
            user_id, username = identity
            viewers_by_channel.setdefault(channel_id, {})[user_id] = username
    if not viewers_by_channel:
        return []

    channels = session.exec(
        select(Channel.id, Channel.name).where(Channel.id.in_(viewers_by_channel))
    ).all()
    audience: list[AudienceChannel] = [
        {
            "channel_id": channel_id,
            "name": name,
            "viewers": sorted(viewers_by_channel[channel_id].values(), key=str.casefold),
        }
        for channel_id, name in channels
    ]
    return sorted(audience, key=lambda row: (-len(row["viewers"]), row["name"].casefold(), row["channel_id"]))


class _AudienceReader:
    """Share validated snapshots across dashboards on the same database and loop."""

    def __init__(self, bind):
        self.bind = bind
        self.presence = viewer_presence(bind)
        self.lock = asyncio.Lock()
        self.revision = -1
        self.valid_until = 0.0
        self.payload = "[]"

    def _read(self, signals):
        with Session(self.bind) as session:
            return json.dumps(read_audience(session, signals), ensure_ascii=True, separators=(",", ":"))

    async def read(self, loop):
        async with self.lock:
            now = loop.time()
            if self.presence.revision() != self.revision or now >= self.valid_until:
                revision, signals = self.presence.snapshot()
                self.payload = await asyncio.to_thread(self._read, signals) if signals else "[]"
                self.revision = revision
                self.valid_until = now + _VALIDATION_SECONDS
            return self.payload


_readers = WeakValueDictionary()


def _admin_session_is_valid(bind, token, user_id) -> bool:
    if not token:
        return False
    with Session(bind) as session:
        active = _find_valid_user_session(session, token)
        if active is None or active.user_id != user_id:
            return False
        user = session.get(User, user_id)
        return bool(user and user.is_active and not user.must_change_password and user.role == "admin")


@router.get("/dashboard/audience-events")
async def audience_events(
    request: Request,
    session_cookie: str | None = Cookie(None, alias=SESSION_COOKIE_NAME),
    authorization: str | None = Header(None),
    user: User = Depends(get_current_user_for_streaming),
    session: Session = Depends(get_session, scope="function"),
):
    if user.role != "admin":
        raise HTTPException(status_code=403, detail=Message("admin_audience.access_restricted_administrator_privileges_are_required"))

    bind = session.get_bind()
    token = _request_session_token(session_cookie, authorization)
    user_id = user.id

    async def event_stream():
        loop = asyncio.get_running_loop()
        key = (loop, bind)
        reader = _readers.get(key)
        if reader is None:
            reader = _readers[key] = _AudienceReader(bind)

        yield "retry: 1000\n\n"
        previous = None
        validate_at = 0.0
        last_sent = loop.time()
        while not await request.is_disconnected():
            payload = await reader.read(loop)
            now = loop.time()
            if payload != previous or now >= validate_at:
                if not await asyncio.to_thread(_admin_session_is_valid, bind, token, user_id):
                    yield "event: session-invalid\ndata: {}\n\n"
                    break
                validate_at = now + _VALIDATION_SECONDS
            if payload != previous:
                previous = payload
                last_sent = now
                yield f"event: audience-update\ndata: {payload}\n\n"
            elif now - last_sent >= _KEEP_ALIVE_SECONDS:
                last_sent = now
                yield ": keep-alive\n\n"
            await asyncio.sleep(_PRESENCE_CHECK_SECONDS)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-store", "X-Accel-Buffering": "no"},
    )
