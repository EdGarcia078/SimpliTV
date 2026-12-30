import asyncio
import logging
from typing import List, Optional
from time import monotonic
from weakref import WeakValueDictionary
from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, Response, status
from fastapi.responses import StreamingResponse
from sqlmodel import Session, select
from app.api.deps import (
    get_current_user,
    get_current_user_for_streaming,
)
from app.api.live_checks import live_check
from app.core.security import SESSION_COOKIE_NAME
from app.db.session import get_session
from app.models.channel import Channel, ChannelRead, NowPlayingResponse
from app.models.user import User
from app.services.appearance import load_appearance
from app.services.client_assets import appearance_wire
from app.services.languages import Message, current_language, json_bytes
from app.services.channel import channel_engine
from app.services.access import get_player_channel_ids, require_channel_access
from app.services.access_realtime import build_user_access_snapshot, access_snapshot_fingerprint
from app.services.media_config import get_channel_dir, load_channel_config
from app.services.scanner import get_library_revision

router = APIRouter(prefix="/channels", tags=["Channels"])
logger = logging.getLogger(__name__)
CATALOG_POLL_INTERVAL = 0.5
CATALOG_KEEP_ALIVE_INTERVAL = 15.0


def _appearance_event(session: Session) -> str:
    return appearance_wire(*load_appearance(session)).event


def _language_event(session: Session) -> str:
    payload = json_bytes(current_language(session).payload()).decode("utf-8")
    return f"event: language-update\ndata: {payload}\n\n"


class _CatalogRevisionReader:
    """Share the revision lookup within one polling interval and database."""

    def __init__(self, bind):
        self.bind = bind
        self.tick = -1
        self.task: asyncio.Task[tuple[int, str, str] | None] | None = None

    def _read(self) -> tuple[int, str, str] | None:
        try:
            with Session(self.bind) as session:
                return get_library_revision(session), _appearance_event(session), _language_event(session)
        except Exception:
            logger.exception("Could not read the catalog revision")
            return None

    async def read(self, tick: int) -> tuple[int, str, str] | None:
        if self.task is None or (tick > self.tick and self.task.done()):
            self.tick = tick
            self.task = asyncio.create_task(asyncio.to_thread(self._read))
        # Disconnecting a viewer must leave the shared read available to others.
        return await asyncio.shield(self.task)


_catalog_revision_readers = WeakValueDictionary()


def _request_session_token(session_cookie, authorization):
    if session_cookie:
        return session_cookie
    if authorization and authorization.startswith("Bearer "):
        return authorization[7:].strip() or None
    return None


def to_channel_read(channel: Channel) -> ChannelRead:
    channel_dir = get_channel_dir(channel.folder_name, channel.name)
    if channel_dir.exists():
        config = load_channel_config(channel_dir)
        return ChannelRead(
            id=channel.id,  # type: ignore[arg-type]
            name=channel.name,
            folder_name=channel.folder_name,
            batch_size=channel.batch_size,
            start_mode=channel.start_mode,
            loop=channel.loop,
            config_source="channel.yaml",
            schedule_default=list(config.schedule.default),
            schedule_slots=len(config.schedule.slots),
            sensitive_content=config.sensitive_content,
        )
    return ChannelRead.model_validate(channel)


@router.get(
    "",
    response_model=List[ChannelRead],
    summary="List all available channels",
)
def list_channels(
    response: Response,
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> List[ChannelRead]:
    """Returns a list of all broadcasting channels, ordered by display order."""
    stmt = select(Channel).order_by(Channel.display_order, Channel.id)
    response.headers["X-Catalog-Revision"] = str(get_library_revision(session))
    snapshot = build_user_access_snapshot(session, user)
    response.headers["X-Access-Revision"] = access_snapshot_fingerprint(snapshot)[:16]
    allowed = snapshot["visible_channel_ids"]
    if not allowed:
        return []
    stmt = stmt.where(Channel.id.in_(allowed))
    channels = session.exec(stmt).all()
    return [to_channel_read(c) for c in channels]


@router.get("/catalog-events", summary="Subscribe to live library catalog changes")
async def catalog_events(
    request: Request,
    session_cookie: Optional[str] = Cookie(None, alias=SESSION_COOKIE_NAME),
    authorization: Optional[str] = Header(None),
    user: User = Depends(get_current_user_for_streaming),
    session: Session = Depends(get_session, scope="function"),
):
    """Publish a lightweight revision whenever the filesystem catalog changes."""
    bind = session.get_bind()
    user_id = user.id
    token = _request_session_token(session_cookie, authorization)
    last_revision = get_library_revision(session)
    last_appearance = await asyncio.to_thread(_appearance_event, session)
    last_language = await asyncio.to_thread(_language_event, session)

    async def event_stream():
        nonlocal last_revision, last_appearance, last_language
        loop = asyncio.get_running_loop()
        reader_key = (loop, bind)
        reader = _catalog_revision_readers.get(reader_key)
        if reader is None:
            reader = _catalog_revision_readers[reader_key] = _CatalogRevisionReader(bind)

        yield "retry: 1000\n\n"
        yield f"event: catalog-update\ndata: {last_revision}\n\n"
        yield last_appearance
        yield last_language
        last_sent = loop.time()
        while True:
            if await request.is_disconnected():
                break
            now = loop.time()
            tick = int(now / CATALOG_POLL_INTERVAL) + 1
            await asyncio.sleep(tick * CATALOG_POLL_INTERVAL - now)
            valid = await live_check(bind, token, user_id)
            if not valid:
                break
            state = await reader.read(tick)
            if state is None:
                break
            revision, appearance, language = state
            if revision != last_revision:
                last_revision = revision
                last_sent = loop.time()
                yield f"event: catalog-update\ndata: {revision}\n\n"
            if appearance != last_appearance:
                last_appearance = appearance
                last_sent = loop.time()
                yield appearance
            if language != last_language:
                last_language = language
                last_sent = loop.time()
                yield language
            if loop.time() - last_sent >= CATALOG_KEEP_ALIVE_INTERVAL:
                last_sent = loop.time()
                yield ": keep-alive\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-store", "X-Accel-Buffering": "no"},
    )


_broadcasts = {}


async def _broadcast(session: Session, channel_id: int):
    """Share the DTO only within the same loop turn, after individual authorization."""
    loop = asyncio.get_running_loop()
    key = (loop, session.get_bind(), channel_id, channel_engine.revision(channel_id))
    if key in _broadcasts:
        return _broadcasts[key]
    state = await channel_engine.get_current_state(session, channel_id)
    revision = channel_engine.revision(channel_id)
    if state and state.remaining_time > 1 and revision == key[-1]:
        _broadcasts[key] = (state, revision)
        loop.call_soon(_broadcasts.pop, key, None)
    return state, revision


@router.get(
    "/{channel_id}/now-playing",
    response_model=NowPlayingResponse,
    summary="Get Channel State & Broadcast Position",
)
async def get_now_playing(
    channel_id: int,
    response: Response,
    warm: bool = True,
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> NowPlayingResponse:
    """
    Returns the live broadcast state for a specific channel.
    All authenticated viewers on this channel receive the exact same episode and synchronized playback position.
    """
    started = monotonic()
    await asyncio.to_thread(require_channel_access, session, user, channel_id)
    state, revision = await _broadcast(session, channel_id)
    if not state:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No active broadcast found for this channel.",
        )

    response.headers["X-Channel-Revision"] = str(revision)
    sampled = monotonic()
    # Speculative JSON fetches and routine clock checks must not fan out into disk reads.
    if warm:
        allowed = await asyncio.to_thread(get_player_channel_ids, session, user)
        channel_engine.queue_neighbor_warming(session.get_bind(), channel_id, allowed)

    response.headers["X-State-Timing"] = f"{sampled - started:.6f},{monotonic() - sampled:.6f}"
    return state

@router.get(
    "/{channel_id}/events",
    summary="Subscribe to live channel changes",
)
async def channel_events(
    channel_id: int,
    request: Request,
    session_cookie: Optional[str] = Cookie(None, alias=SESSION_COOKIE_NAME),
    authorization: Optional[str] = Header(None),
    user: User = Depends(get_current_user_for_streaming),
    session: Session = Depends(get_session, scope="function"),
):
    """
    Server-Sent Events stream used to tell viewers that the channel state changed.

    The event intentionally contains only a revision number. Clients then request
    ``now-playing`` so that there remains a single authoritative representation of
    the episode and playback position.
    """
    await asyncio.to_thread(require_channel_access, session, user, channel_id)

    channel = await asyncio.to_thread(session.get, Channel, channel_id)
    if not channel:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=Message("admin.channel_not_found"),
        )

    queue = channel_engine.subscribe(channel_id)
    bind = session.get_bind()
    token = _request_session_token(session_cookie, authorization)
    user_id = user.id

    async def event_stream():
        keep_alive = 0.0
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    revision = await asyncio.wait_for(queue.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    revision = None
                if not await live_check(bind, token, user_id, channel_id):
                    break
                if revision is not None:
                    yield f"event: channel-update\ndata: {revision}\n\n"
                    keep_alive = 0.0
                else:
                    keep_alive += 1.0
                    if keep_alive >= 15.0:
                        yield ": keep-alive\n\n"
                        keep_alive = 0.0
        finally:
            channel_engine.unsubscribe(channel_id, queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )

