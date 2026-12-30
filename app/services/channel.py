import asyncio
import logging
import time
from collections.abc import Collection
from pathlib import Path
from datetime import datetime, timedelta, timezone
from threading import Lock
from typing import Dict, List, Optional
from sqlalchemy.engine import Connection, Engine
from sqlmodel import Session, select

from app.core.config import settings
from app.models.channel import Channel, ChannelState, NowPlayingResponse
from app.models.media import MediaItem
from app.api.media import to_media_item_read
from app.services.selector import SelectionIndex, is_item_eligible_for_selection, select_next_episode
from app.services.media_config import get_series_relative_dir, schedule_allows_item
from app.services.mp4_inspector import inspect_mp4
from app.services.cache_warmer import cache_warmer
from app.services.viewer_presence import viewer_presence

logger = logging.getLogger(__name__)

NEIGHBOR_CACHE_MAX_SIZE = 8
NEIGHBOR_CACHE_TTL = 20.0
NEIGHBOR_BUFFER_END = 15.0
NEIGHBOR_WARM_COALESCE_SECONDS = 0.25

NeighborCacheKey = tuple[Engine | Connection, int, tuple[int, ...] | None]
NeighborWarmingKey = tuple[asyncio.AbstractEventLoop, Engine | Connection, int, tuple[int, ...]]
NeighborMedia = tuple[NowPlayingResponse, str, str, float]


# Prevent corrupt one-second metadata or a wildly incorrect system clock from
# monopolizing a request forever. Normal films/episodes cover days or months of
# inactivity with only a small fraction of this limit. If reached, the next
# request continues from the safely persisted checkpoint instead of resetting.
MAX_CATCH_UP_TRANSITIONS = 10_000


def _same_series(left: MediaItem, right: MediaItem) -> bool:
    return (
        getattr(left, "media_type", "episode") == "episode"
        and getattr(right, "media_type", "episode") == "episode"
        and (
            get_series_relative_dir(left.relative_path, left.media_type) or left.media_title
        )
        == (
            get_series_relative_dir(right.relative_path, right.media_type) or right.media_title
        )
    )


def _media_label(item: MediaItem) -> str:
    if getattr(item, "media_type", "episode") == "movie":
        return f"movie '{item.media_title}'"
    return f"'{item.media_title}' E{item.episode_number}"


class PlaybackState:
    def __init__(self, channel_id: int):
        self.channel_id = channel_id
        self._lock = asyncio.Lock()
        self._current_episode_id: Optional[int] = None
        self._consecutive_plays: int = 1
        self._started_at: Optional[datetime] = None
        self._duration: float = 0.0
        self._next_episode_id: Optional[int] = None
        self._revision: int = 0


class ChannelEngine:
    """
    Centralized, event-driven/lazy Channel Engine managing multiple channels.
    Maintains the single source of truth for all global broadcast channels.
    """

    def __init__(self):
        self._channels: Dict[int, PlaybackState] = {}
        self._initialized: bool = False
        self._global_lock = asyncio.Lock()
        self._subscribers: Dict[int, set[asyncio.Queue[int]]] = {}
        self._neighbor_cache: dict[NeighborCacheKey, tuple[float, List[NowPlayingResponse], float]] = {}
        self._neighbor_cache_lock = Lock()
        self._neighbor_warming_tasks: dict[NeighborWarmingKey, asyncio.Task[None]] = {}

    def reset(self) -> None:
        """Reset in-memory state (useful for test isolation)."""
        self._channels.clear()
        self._subscribers.clear()
        with self._neighbor_cache_lock:
            self._neighbor_cache.clear()
        for task in self._neighbor_warming_tasks.values():
            task.cancel()
        self._neighbor_warming_tasks.clear()
        self._initialized = False


    def _get_playback_state(self, channel_id: int) -> PlaybackState:
        if channel_id not in self._channels:
            self._channels[channel_id] = PlaybackState(channel_id)
        return self._channels[channel_id]

    def revision(self, channel_id: int) -> int:
        state = self._channels.get(channel_id)
        return state._revision if state else 0

    def subscribe(self, channel_id: int) -> asyncio.Queue[int]:
        """Subscribe a client to broadcast changes for one channel."""
        queue: asyncio.Queue[int] = asyncio.Queue(maxsize=1)
        self._subscribers.setdefault(channel_id, set()).add(queue)

        # Emit the current revision immediately. This closes the race between
        # the client's first now-playing request and opening the event stream.
        pb = self._get_playback_state(channel_id)
        queue.put_nowait(pb._revision)
        return queue

    def unsubscribe(self, channel_id: int, queue: asyncio.Queue[int]) -> None:
        """Remove a channel-event subscriber."""
        subscribers = self._subscribers.get(channel_id)
        if not subscribers:
            return
        subscribers.discard(queue)
        if not subscribers:
            self._subscribers.pop(channel_id, None)

    def _publish_channel_changed(self, pb: PlaybackState) -> None:
        """Notify all connected viewers that the live broadcast changed."""
        pb._revision += 1
        with self._neighbor_cache_lock:
            self._neighbor_cache.clear()
        for queue in tuple(self._subscribers.get(pb.channel_id, ())):
            # We only care about the newest state. If a slow client already has
            # a pending notification, replace it instead of growing a backlog.
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(pb._revision)
            except asyncio.QueueFull:
                pass

    async def initialize(self, session: Session) -> None:
        """
        Initialize or restore all channel states from database on server startup.
        """
        async with self._global_lock:
            if self._initialized:
                return
                
            channels = session.exec(select(Channel)).all()
            now = datetime.now(timezone.utc)

            for channel in channels:
                state = session.get(ChannelState, channel.id)
                pb = self._get_playback_state(channel.id) # type: ignore
                
                async with pb._lock:
                    if state:
                        current_ep = session.get(MediaItem, state.current_episode_id)
                        if current_ep:
                            started_at = state.started_at
                            if started_at.tzinfo is None:
                                started_at = started_at.replace(tzinfo=timezone.utc)

                            elapsed = (now - started_at).total_seconds()
                            duration = max(1.0, current_ep.duration or state.duration)

                            pb._current_episode_id = current_ep.id
                            pb._consecutive_plays = state.consecutive_plays
                            pb._started_at = started_at
                            pb._duration = duration
                            # Recalculate the reservation on startup using the
                            # currently installed selector/configuration before
                            # restoring any unattended transitions.
                            next_ep = select_next_episode(
                                session,
                                channel.id,
                                pb._current_episode_id,
                                pb._consecutive_plays,
                                at_time=started_at + timedelta(seconds=duration),
                            )
                            pb._next_episode_id = next_ep.id if next_ep else None
                            state.next_episode_id = pb._next_episode_id
                            state.updated_at = now
                            session.add(state)

                            if elapsed >= duration:
                                transitions = await self._catch_up_locked(session, pb, now)
                                logger.info(
                                    "Restored %s unattended transition(s) on channel '%s'.",
                                    transitions,
                                    channel.name,
                                )
                            else:
                                session.commit()
                                logger.info(
                                    f"Resuming broadcast on channel '{channel.name}': "
                                    f"'{current_ep.media_title}' "
                                    f"(elapsed {elapsed:.1f}s / {duration:.1f}s)"
                                )
                            continue
                                
                    # No usable persisted state -> start a new timeline.
                    await self._start_fresh_broadcast(session, pb, channel, now)

            self._initialized = True

    async def _start_fresh_broadcast(self, session: Session, pb: PlaybackState, channel: Channel, now: datetime) -> None:
        """Pick a new episode and start a fresh broadcast cycle for a channel."""
        first_ep = select_next_episode(session, pb.channel_id)
        if not first_ep:
            logger.warning(f"ChannelEngine: No episodes available in channel '{channel.name}'.")
            pb._current_episode_id = None
            pb._consecutive_plays = 1
            pb._started_at = None
            pb._duration = 0.0
            pb._next_episode_id = None
            return

        pb._current_episode_id = first_ep.id
        pb._consecutive_plays = 1
        pb._started_at = now
        pb._duration = max(1.0, first_ep.duration)

        first_ep.play_count += 1
        first_ep.last_played_at = now
        session.add(first_ep)

        next_ep = select_next_episode(
            session,
            pb.channel_id,
            first_ep.id,
            pb._consecutive_plays,
            at_time=now + timedelta(seconds=pb._duration),
        )
        pb._next_episode_id = next_ep.id if next_ep else None

        state = session.get(ChannelState, pb.channel_id)
        if not state:
            state = ChannelState(
                channel_id=pb.channel_id,
                current_episode_id=first_ep.id, # type: ignore
                consecutive_plays=pb._consecutive_plays,
                next_episode_id=pb._next_episode_id,
                started_at=now,
                duration=pb._duration,
                updated_at=now,
            )
        else:
            state.current_episode_id = first_ep.id # type: ignore
            state.consecutive_plays = pb._consecutive_plays
            state.next_episode_id = pb._next_episode_id
            state.started_at = now
            state.duration = pb._duration
            state.updated_at = now

        session.add(state)
        session.commit()
        self._publish_channel_changed(pb)

        logger.info(
            f"Started fresh broadcast on channel '{channel.name}': "
            f"{_media_label(first_ep)} (Duration: {pb._duration:.1f}s)"
        )

    async def _advance_episode_locked(
        self,
        session: Session,
        pb: PlaybackState,
        transition_at: datetime,
        *,
        index: SelectionIndex | None = None,
        persist: bool = True,
        publish: bool = True,
    ) -> None:
        """
        Internal transition to the next episode for a specific channel, protected by its lock.

        ``transition_at`` is the wall-clock boundary at which the new item began.
        Natural catch-up passes the original scheduled boundary; an explicit
        administrator skip passes the current time.
        """
        channel = session.get(Channel, pb.channel_id)
        if not channel:
            logger.warning(f"ChannelEngine: Cannot advance missing channel ID {pb.channel_id}.")
            return

        index = index or SelectionIndex(pb.channel_id)
        # ``_next_episode_id`` is a reservation, not merely a decorative
        # preview. Re-running the random/weighted selector here used to make the
        # UI advertise one valid item and then transmit a different valid item.
        # Keep the advertised reservation whenever it is still part of the
        # effective candidate set at the real transition boundary. Configuration
        # or library changes normally refresh the reservation proactively; this
        # validation is the final safeguard for deleted files, direct database
        # edits, schedule-boundary drift, and missed filesystem events.
        candidate = (
            session.get(MediaItem, pb._next_episode_id)
            if pb._next_episode_id is not None
            else None
        )
        reservation_valid = (
            candidate is not None
            and is_item_eligible_for_selection(
                session,
                channel,
                candidate,
                at_time=transition_at, index=index,
            )
        )
        if not reservation_valid:
            if pb._next_episode_id is not None:
                logger.info(
                    "Discarding stale next reservation ID %s for channel '%s'.",
                    pb._next_episode_id,
                    channel.name,
                )
            candidate = select_next_episode(
                session,
                pb.channel_id,
                pb._current_episode_id,
                pb._consecutive_plays,
                at_time=transition_at, index=index,
            )

        if not candidate:
            logger.warning(f"ChannelEngine: Cannot advance channel ID {pb.channel_id}, no episodes available.")
            pb._current_episode_id = None
            pb._consecutive_plays = 1
            pb._started_at = None
            pb._duration = 0.0
            pb._next_episode_id = None
            state = session.get(ChannelState, pb.channel_id)
            if state:
                session.delete(state)
            if persist:
                session.commit()
            if publish:
                self._publish_channel_changed(pb)
            return

        # Check consecutive plays
        current_ep = session.get(MediaItem, pb._current_episode_id) if pb._current_episode_id else None
        if current_ep and _same_series(current_ep, candidate):
            pb._consecutive_plays += 1
        else:
            pb._consecutive_plays = 1

        pb._current_episode_id = candidate.id
        pb._started_at = transition_at
        pb._duration = max(1.0, candidate.duration)

        candidate.play_count += 1
        candidate.last_played_at = transition_at
        session.add(candidate)
        index.record_play(candidate)

        future_ep = select_next_episode(
            session,
            pb.channel_id,
            candidate.id,
            pb._consecutive_plays,
            at_time=transition_at + timedelta(seconds=pb._duration), index=index,
        )
        pb._next_episode_id = future_ep.id if future_ep else None

        state = session.get(ChannelState, pb.channel_id)
        if not state:
            state = ChannelState(
                channel_id=pb.channel_id,
                current_episode_id=candidate.id, # type: ignore
                consecutive_plays=pb._consecutive_plays,
                next_episode_id=pb._next_episode_id,
                started_at=transition_at,
                duration=pb._duration,
                updated_at=transition_at,
            )
        else:
            state.current_episode_id = candidate.id # type: ignore
            state.consecutive_plays = pb._consecutive_plays
            state.next_episode_id = pb._next_episode_id
            state.started_at = transition_at
            state.duration = pb._duration
            state.updated_at = transition_at

        session.add(state)
        if persist:
            session.commit()
        if publish:
            self._publish_channel_changed(pb)

        log_transition = logger.info if persist or publish else logger.debug
        log_transition(
            f"Advanced broadcast on channel '{channel.name}' to: "
            f"{_media_label(candidate)} (Duration: {pb._duration:.1f}s)"
        )

    async def _catch_up_locked(
        self,
        session: Session,
        pb: PlaybackState,
        target_time: datetime,
    ) -> int:
        """Advance every elapsed boundary while preserving wall-clock progress.

        ChannelEngine remains event-driven: no background timer is required when
        nobody is watching. On the next relevant event/request, this method
        reconstructs the unattended timeline from persisted start times and
        durations, then commits and publishes only the final visible state.
        """
        transitions = 0
        index = SelectionIndex(pb.channel_id)

        while pb._current_episode_id and pb._started_at:
            started_at = pb._started_at
            if started_at.tzinfo is None:
                started_at = started_at.replace(tzinfo=timezone.utc)
                pb._started_at = started_at

            duration = max(1.0, pb._duration)
            transition_at = started_at + timedelta(seconds=duration)
            if target_time < transition_at:
                break

            await self._advance_episode_locked(
                session,
                pb,
                transition_at,
                index=index,
                persist=False,
                publish=False,
            )
            transitions += 1

            if transitions >= MAX_CATCH_UP_TRANSITIONS:
                logger.error(
                    "Catch-up limit reached for channel ID %s; remaining elapsed "
                    "boundaries will continue on the next request.",
                    pb.channel_id,
                )
                break

            # A missing/invalid next item can end a non-looping channel.
            if not pb._current_episode_id or not pb._started_at:
                break

            advanced_at = pb._started_at
            if advanced_at.tzinfo is None:
                advanced_at = advanced_at.replace(tzinfo=timezone.utc)
            if advanced_at <= started_at:
                logger.error(
                    "Channel ID %s did not advance its timeline; aborting catch-up.",
                    pb.channel_id,
                )
                break

        if transitions:
            session.commit()
            self._publish_channel_changed(pb)
            logger.info(
                "Caught up channel ID %s through %s unattended transition(s).",
                pb.channel_id,
                transitions,
            )

        return transitions

    async def notify_library_changed(self, session: Session) -> None:
        """
        Called when media library files are dynamically added, modified, or removed.
        Checks all channels.
        """
        if not self._initialized:
            await self.initialize(session)
            
        now = datetime.now(timezone.utc)
        channels = session.exec(select(Channel)).all()
        channel_ids = {channel.id for channel in channels}

        # Retire deleted channels before touching active ones. Existing SSE
        # subscribers receive one final revision and the catalog event makes
        # clients choose another authorized channel immediately.
        for channel_id in set(self._channels) - channel_ids:
            pb = self._channels[channel_id]
            async with pb._lock:
                pb._current_episode_id = None
                pb._next_episode_id = None
                pb._started_at = None
                pb._duration = 0.0
                pb._consecutive_plays = 1
                self._publish_channel_changed(pb)
            self._channels.pop(channel_id, None)

        for channel in channels:
            pb = self._get_playback_state(channel.id) # type: ignore
            async with pb._lock:
                current = (
                    session.get(MediaItem, pb._current_episode_id)
                    if pb._current_episode_id
                    else None
                )
                if current is None or current.channel_id != channel.id:
                    persisted = session.get(ChannelState, channel.id)
                    if persisted is not None:
                        session.delete(persisted)
                        session.commit()
                    pb._current_episode_id = None
                    pb._next_episode_id = None
                    pb._started_at = None
                    pb._duration = 0.0
                    pb._consecutive_plays = 1
                    await self._start_fresh_broadcast(session, pb, channel, now)
                    continue

                await self._catch_up_locked(session, pb, now)
                if not pb._current_episode_id:
                    await self._start_fresh_broadcast(session, pb, channel, now)
                    continue

                # Always recalculate the next episode. A newly added series or
                # episode can legitimately change the fairest next candidate even
                # when the previously scheduled episode still exists.
                transition_time = (
                    pb._started_at + timedelta(seconds=pb._duration)
                    if pb._started_at
                    else now
                )
                previous_next_id = pb._next_episode_id
                next_ep = select_next_episode(
                    session,
                    pb.channel_id,
                    pb._current_episode_id,
                    pb._consecutive_plays,
                    at_time=transition_time,
                )
                pb._next_episode_id = next_ep.id if next_ep else None

                state = session.get(ChannelState, pb.channel_id)
                if state:
                    state.next_episode_id = pb._next_episode_id
                    state.updated_at = now
                    session.add(state)
                    session.commit()

                if pb._next_episode_id != previous_next_id:
                    # The broadcast itself did not change, but the viewer-facing
                    # "next" preview did. Publish a lightweight revision so
                    # connected players re-fetch canonical state without showing
                    # the OSD or interrupting playback.
                    self._publish_channel_changed(pb)

                if pb._next_episode_id:
                    logger.info(
                        f"Updated next scheduled episode for channel {channel.name} "
                        f"to ID {pb._next_episode_id}"
                    )

    async def refresh_channel_schedule(self, session: Session, channel_id: int) -> None:
        """
        Recalculate the pre-scheduled next episode for one channel.

        This must be called after changing batch_size, start_mode or loop.
        Otherwise PlaybackState._next_episode_id may still contain a candidate
        calculated using the previous configuration.
        """
        if not self._initialized:
            await self.initialize(session)

        channel = session.get(Channel, channel_id)
        if not channel:
            return

        pb = self._get_playback_state(channel_id)
        now = datetime.now(timezone.utc)

        async with pb._lock:
            await self._catch_up_locked(session, pb, now)
            if not pb._current_episode_id:
                pb._next_episode_id = None
                return

            current_ep = session.get(MediaItem, pb._current_episode_id)
            if not current_ep:
                pb._current_episode_id = None
                pb._next_episode_id = None
                return

            transition_time = (
                pb._started_at + timedelta(seconds=pb._duration)
                if pb._started_at
                else now
            )
            next_ep = select_next_episode(
                session,
                channel_id,
                pb._current_episode_id,
                pb._consecutive_plays,
                at_time=transition_time,
            )
            pb._next_episode_id = next_ep.id if next_ep else None

            state = session.get(ChannelState, channel_id)
            if state:
                state.next_episode_id = pb._next_episode_id
                state.updated_at = now
                session.add(state)
                session.commit()

            # Configuration changes may alter only the cached "next" item while
            # the current broadcast keeps playing. Viewers must still be notified
            # immediately, otherwise their OSD can keep displaying an item that
            # the engine will never actually transmit. syncWithChannel() handles
            # this event silently (showInterface=False), so playback/UI visibility
            # is not disturbed.
            self._publish_channel_changed(pb)

            logger.info(
                f"Refreshed schedule for channel '{channel.name}' after settings change. "
                f"Next episode ID: {pb._next_episode_id}"
            )

    async def get_current_state(self, session: Session, channel_id: int) -> Optional[NowPlayingResponse]:
        """Get the current live channel state lazily."""
        if not self._initialized:
            await self.initialize(session)

        channel = session.get(Channel, channel_id)
        if not channel:
            return None

        pb = self._get_playback_state(channel_id)
        now = datetime.now(timezone.utc)

        if pb._current_episode_id:
            current_ep = session.get(MediaItem, pb._current_episode_id)
            if not current_ep:
                pb._current_episode_id = None

        if not pb._current_episode_id or not pb._started_at:
            async with pb._lock:
                await self._start_fresh_broadcast(session, pb, channel, now)
                if not pb._current_episode_id or not pb._started_at:
                    return None

        started_at = pb._started_at
        if started_at.tzinfo is None:
            started_at = started_at.replace(tzinfo=timezone.utc)

        elapsed = (now - started_at).total_seconds()

        if elapsed >= pb._duration:
            async with pb._lock:
                await self._catch_up_locked(session, pb, now)

        if not pb._current_episode_id:
            return None

        current_ep = session.get(MediaItem, pb._current_episode_id)
        if not current_ep:
            return None

        next_ep = session.get(MediaItem, pb._next_episode_id) if pb._next_episode_id else None

        # Defense in depth for stale reservations (for example after an external
        # channel.yaml edit or an older persisted state). The transition consumes
        # this same reservation when it remains valid, so the API must never keep
        # advertising a movie when the next boundary only allows series, or vice
        # versa. We do not re-roll valid random candidates on every request; only
        # a reservation incompatible with the effective schedule is healed.
        transition_time = (
            (pb._started_at + timedelta(seconds=pb._duration))
            if pb._started_at
            else now
        )
        if next_ep is not None:
            strict_preview_valid = schedule_allows_item(channel, next_ep, transition_time)
            fallback_preview_valid = (
                strict_preview_valid
                or is_item_eligible_for_selection(
                    session, channel, next_ep, at_time=transition_time
                )
            )
            if not fallback_preview_valid:
                async with pb._lock:
                    # Re-read inside the lock in case another request already
                    # repaired or advanced the channel while we were waiting.
                    locked_next = (
                        session.get(MediaItem, pb._next_episode_id)
                        if pb._next_episode_id
                        else None
                    )
                    locked_valid = (
                        locked_next is not None
                        and (
                            schedule_allows_item(channel, locked_next, transition_time)
                            or is_item_eligible_for_selection(
                                session, channel, locked_next, at_time=transition_time
                            )
                        )
                    )
                    if locked_next is not None and not locked_valid:
                        repaired = select_next_episode(
                            session,
                            channel_id,
                            pb._current_episode_id,
                            pb._consecutive_plays,
                            at_time=transition_time,
                        )
                        repaired_id = repaired.id if repaired else None
                        if repaired_id != pb._next_episode_id:
                            pb._next_episode_id = repaired_id
                            persisted = session.get(ChannelState, channel_id)
                            if persisted:
                                persisted.next_episode_id = repaired_id
                                persisted.updated_at = now
                                session.add(persisted)
                                session.commit()
                            self._publish_channel_changed(pb)
                        next_ep = repaired
                    else:
                        next_ep = locked_next

        started_at = pb._started_at
        if started_at and started_at.tzinfo is None:
            started_at = started_at.replace(tzinfo=timezone.utc)

        current_offset = max(0.0, (now - started_at).total_seconds()) if started_at else 0.0
        current_offset = min(current_offset, pb._duration)
        remaining = max(0.0, pb._duration - current_offset)

        return NowPlayingResponse(
            channel_name=channel.name,
            episode=to_media_item_read(current_ep),
            started_at=started_at or now,
            server_time=now,
            current_time=round(current_offset, 2),
            duration=round(pb._duration, 2),
            remaining_time=round(remaining, 2),
            next_episode=to_media_item_read(next_ep) if next_ep else None,
        )

    def get_protected_media_paths(self, session: Session) -> set[Path]:
        """Return current and immediately-next media paths for every channel.

        The optimizer uses this read-only snapshot to avoid touching files that
        ChannelEngine is using or is about to use.
        """
        protected: set[Path] = set()
        for pb in self._channels.values():
            for episode_id in (pb._current_episode_id, pb._next_episode_id):
                if not episode_id:
                    continue
                episode = session.get(MediaItem, episode_id)
                if episode:
                    protected.add((settings.resolved_media_dir / episode.relative_path).resolve())
        return protected

    async def skip_episode(self, session: Session, channel_id: int) -> None:
        """Administratively advance the broadcast to the next episode."""
        if not self._initialized:
            await self.initialize(session)
            
        pb = self._get_playback_state(channel_id)
        now = datetime.now(timezone.utc)
        async with pb._lock:
            await self._catch_up_locked(session, pb, now)
            await self._advance_episode_locked(session, pb, now)

    async def get_neighbor_states_batched(
        self,
        session: Session,
        current_channel_id: int,
        allowed_channel_ids: Collection[int] | None = None,
    ) -> List[NowPlayingResponse]:
        """
        Fetch up to two states before and after the active channel, using the
        existing short-lived neighbor cache.
        """
        if not self._initialized:
            await self.initialize(session)
        return self._get_neighbor_states_batched(session, current_channel_id, allowed_channel_ids)

    def _get_neighbor_states_batched(
        self, session: Session, channel_id: int, allowed_channel_ids: Collection[int] | None,
    ) -> list[NowPlayingResponse]:
        now = datetime.now(timezone.utc)
        allowed_key = tuple(sorted(allowed_channel_ids)) if allowed_channel_ids is not None else None
        cache_key = (session.get_bind(), channel_id, allowed_key)

        with self._neighbor_cache_lock:
            cached = self._neighbor_cache.get(cache_key)
        if cached is not None:
            ts, states, valid_until = cached
            now_ts = time.monotonic()
            if (now_ts - ts) < NEIGHBOR_CACHE_TTL and now_ts < valid_until:
                return states

        stmt = select(Channel).order_by(Channel.display_order, Channel.id)
        if allowed_channel_ids is not None:
            if not allowed_channel_ids:
                return []
            stmt = stmt.where(Channel.id.in_(allowed_channel_ids))

        all_channels = session.exec(stmt).all()
        if not all_channels:
            return []

        channel_ids = [c.id for c in all_channels]
        if channel_id not in channel_ids:
            return []

        idx = channel_ids.index(channel_id)
        n = len(channel_ids)
        if n <= 1:
            return []

        neighbor_indices = []
        for offset in (-2, -1, 1, 2):
            neighbor_idx = (idx + offset) % n
            if neighbor_idx != idx and neighbor_idx not in neighbor_indices:
                neighbor_indices.append(neighbor_idx)

        neighbor_channel_ids = [channel_ids[i] for i in neighbor_indices]
        if not neighbor_channel_ids:
            return []

        states_stmt = (
            select(ChannelState, MediaItem, Channel)
            .where(ChannelState.channel_id.in_(neighbor_channel_ids))
            .where(MediaItem.id == ChannelState.current_episode_id)
            .where(Channel.id == ChannelState.channel_id)
        )
        batch_results = session.exec(states_stmt).all()
        next_ids = {state.next_episode_id for state, _, _ in batch_results if state.next_episode_id}
        previews = {ep.id: ep for ep in session.exec(
            select(MediaItem).where(MediaItem.id.in_(next_ids))
        )} if next_ids else {}

        neighbor_states: List[NowPlayingResponse] = []
        min_remaining = float("inf")

        for state_obj, media_obj, chan_obj in batch_results:
            started_at = state_obj.started_at
            if started_at and started_at.tzinfo is None:
                started_at = started_at.replace(tzinfo=timezone.utc)

            elapsed = max(0.0, (now - started_at).total_seconds()) if started_at else 0.0
            duration = max(1.0, media_obj.duration or state_obj.duration)
            remaining = max(0.0, duration - elapsed)

            if remaining < min_remaining:
                min_remaining = remaining

            next_ep = previews.get(state_obj.next_episode_id)
            npr = NowPlayingResponse(
                channel_name=chan_obj.name,
                episode=to_media_item_read(media_obj),
                started_at=started_at or now,
                server_time=now,
                current_time=round(min(elapsed, duration), 2),
                duration=round(duration, 2),
                remaining_time=round(remaining, 2),
                next_episode=to_media_item_read(next_ep) if next_ep else None,
            )
            neighbor_states.append(npr)

        now_ts = time.monotonic()
        buffer_limit = max(0.0, min_remaining - NEIGHBOR_BUFFER_END)
        valid_until = now_ts + min(NEIGHBOR_CACHE_TTL, buffer_limit)

        with self._neighbor_cache_lock:
            if len(self._neighbor_cache) >= NEIGHBOR_CACHE_MAX_SIZE:
                first_key = next(iter(self._neighbor_cache))
                self._neighbor_cache.pop(first_key)
            self._neighbor_cache[cache_key] = (now_ts, neighbor_states, valid_until)
        return neighbor_states

    def queue_neighbor_warming(
        self, bind: Engine | Connection, channel_id: int, allowed_channel_ids: Collection[int],
    ) -> None:
        if len(allowed_channel_ids) < 2 or channel_id not in allowed_channel_ids:
            return
        allowed = tuple(sorted(allowed_channel_ids))
        key = (asyncio.get_running_loop(), bind, channel_id, allowed)
        if key in self._neighbor_warming_tasks:
            return

        def read_media() -> list[NeighborMedia]:
            # Session checkout and release both happen outside the event loop.
            # A warming job may run while requests still occupy the pool.
            if cache_warmer.should_defer(len(viewer_presence(bind).snapshot()[1])):
                return []
            with Session(bind) as session:
                return self._read_neighbor_media(session, channel_id, allowed)

        async def warm() -> None:
            try:
                media = await asyncio.to_thread(read_media)
                await self._warm_neighbor_media(media)
                await asyncio.sleep(NEIGHBOR_WARM_COALESCE_SECONDS)
            except Exception:
                logger.exception("Could not warm neighbors of channel %s", channel_id)
            finally:
                if self._neighbor_warming_tasks.get(key) is asyncio.current_task():
                    self._neighbor_warming_tasks.pop(key)

        self._neighbor_warming_tasks[key] = asyncio.create_task(warm())

    def _read_neighbor_media(
        self, session: Session, channel_id: int, allowed_channel_ids: Collection[int] | None,
    ) -> list[NeighborMedia]:
        states = self._get_neighbor_states_batched(session, channel_id, allowed_channel_ids)
        if not states:
            return []
        media_ids = [state.episode.id for state in states]
        items = session.exec(select(MediaItem).where(MediaItem.id.in_(media_ids))).all()
        by_media = {item.id: item for item in items}
        return [
            (state, item.file_path, item.relative_path, item.duration)
            for state in states if (item := by_media.get(state.episode.id)) is not None
        ]

    async def warm_best_neighbor_candidate(
        self,
        session: Session,
        current_channel_id: int,
        allowed_channel_ids: Collection[int] | None = None,
    ) -> Optional[str]:
        if not self._initialized:
            await self.initialize(session)
        media = self._read_neighbor_media(session, current_channel_id, allowed_channel_ids)
        return await self._warm_neighbor_media(media)

    async def _warm_neighbor_media(self, media: list[NeighborMedia]) -> Optional[str]:
        """
        Evaluate candidate neighbor files and select exactly ONE to warm:
        1. MP4 with index (moov) at end of file
        2. Largest file size
        3. Longest video duration
        """
        if not media:
            return None
        selected = await asyncio.to_thread(self._pick_neighbor, media)
        if selected is None:
            return None
        file_path, estimated_offset_bytes = selected
        await cache_warmer.warm_file_cache_async(file_path, estimated_offset_bytes)
        return str(file_path)

    @staticmethod
    def _pick_neighbor(media: list[NeighborMedia]) -> tuple[Path, int] | None:
        candidates = []
        for state, path, relative_path, indexed_duration in media:
            file_path = Path(path)
            if not file_path.is_file():
                file_path = settings.resolved_media_dir / relative_path

            if not file_path.is_file():
                continue

            try:
                st = file_path.stat()
                file_size = st.st_size
            except OSError:
                continue

            info = inspect_mp4(file_path)
            duration = state.duration or indexed_duration or 0.0

            candidates.append({
                "file_path": file_path,
                "file_size": file_size,
                "duration": duration,
                "moov_at_end": info.moov_at_end,
                "current_time": state.current_time,
            })


        if not candidates:
            return None

        # Precedence order: moov_at_end -> largest file_size -> longest duration
        selected = max(
            candidates,
            key=lambda c: (
                1 if c["moov_at_end"] else 0,
                c["file_size"],
                c["duration"],
            ),
        )

        file_path = selected["file_path"]
        duration = max(1.0, selected["duration"])
        offset_ratio = min(1.0, max(0.0, selected["current_time"] / duration))
        estimated_offset_bytes = int(selected["file_size"] * offset_ratio)

        return file_path, estimated_offset_bytes


channel_engine = ChannelEngine()
