"""Bounded, temporary playback presence for each browser page."""
from collections import OrderedDict
from dataclasses import dataclass
from threading import Lock
from time import monotonic
from weakref import WeakKeyDictionary

_TTL_SECONDS = 30
_MAX_SIGNALS = 512


@dataclass(frozen=True)
class PlaybackSignal:
    channel_id: int
    sequence: int
    expires_at: float


class ViewerPresence:
    def __init__(self) -> None:
        self._signals: OrderedDict[tuple[int, str, str], PlaybackSignal] = OrderedDict()
        self._revision = 0
        self._lock = Lock()

    def _prune(self, now: float) -> None:
        while self._signals and next(iter(self._signals.values())).expires_at <= now:
            _, signal = self._signals.popitem(last=False)
            if signal.channel_id:
                self._revision += 1

    def report(
        self, session_id: int, public_id: str, page: str, sequence: int, channel_id: int
    ) -> None:
        with self._lock:
            now = monotonic()
            self._prune(now)
            key = (session_id, public_id, page)
            previous = self._signals.get(key)
            if previous and sequence <= previous.sequence:
                return

            # Keep stop signals until expiry so a delayed heartbeat cannot undo a pause.
            self._signals[key] = PlaybackSignal(channel_id, sequence, now + _TTL_SECONDS)
            self._signals.move_to_end(key)
            if channel_id != (previous.channel_id if previous else 0):
                self._revision += 1
            if len(self._signals) > _MAX_SIGNALS:
                _, evicted = self._signals.popitem(last=False)
                if evicted.channel_id:
                    self._revision += 1

    def revision(self) -> int:
        with self._lock:
            self._prune(monotonic())
            return self._revision

    def snapshot(self) -> tuple[int, set[tuple[int, str, int]]]:
        with self._lock:
            self._prune(monotonic())
            return self._revision, {
                (session_id, public_id, signal.channel_id)
                for (session_id, public_id, _), signal in self._signals.items()
                if signal.channel_id
            }


_stores = WeakKeyDictionary()
_stores_lock = Lock()


def viewer_presence(bind) -> ViewerPresence:
    with _stores_lock:
        store = _stores.get(bind)
        if store is None:
            store = _stores[bind] = ViewerPresence()
        return store
