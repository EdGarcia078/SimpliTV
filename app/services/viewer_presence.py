"""Short lived playback signals for the administrative dashboard."""
from collections import OrderedDict
from threading import Lock
from time import monotonic

_TTL_SECONDS = 45
_MAX_SIGNALS = 512

# Session ID and public ID distinguish revoked sessions from reused database IDs.
_signals: OrderedDict[tuple[int, str, int], float] = OrderedDict()
_lock = Lock()


def _prune(now: float) -> None:
    while _signals and next(iter(_signals.values())) <= now:
        _signals.popitem(last=False)


def report_playback(session_id: int, public_id: str, channel_id: int) -> None:
    with _lock:
        now = monotonic()
        _prune(now)
        key = (session_id, public_id, channel_id)
        _signals[key] = now + _TTL_SECONDS
        _signals.move_to_end(key)
        if len(_signals) > _MAX_SIGNALS:
            _signals.popitem(last=False)


def recent_sessions(channel_id: int) -> set[tuple[int, str]]:
    with _lock:
        _prune(monotonic())
        return {
            (session_id, public_id)
            for session_id, public_id, watching in _signals
            if watching == channel_id
        }
