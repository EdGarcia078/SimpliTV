"""Batch simultaneous SSE checks without retaining authorization between reads."""
import asyncio
from datetime import datetime, timezone
from threading import Lock

from sqlalchemy.orm import load_only

from sqlmodel import Session, select

from app.api.deps import session_is_expired
from app.core.security import is_session_token_digest, session_token_key
from app.models.channel import Channel
from app.models.user import User, UserSession
from app.services.access import user_can_access_channel
from app.services.access_realtime import access_snapshot_fingerprint, build_user_access_snapshots
from app.services.account_policy import AccountPolicy, POLICY_ID

_pending = {}
_waiters = {}
_lock = Lock()


def _wake(future):
    if not future.done():
        future.set_result(None)


def commit_access_change(session: Session) -> None:
    """Wake SSE readers only after durable writes. No user data travels in the signal."""
    bind = session.get_bind()
    session.commit()
    with _lock:
        waiting = tuple(_waiters.get(bind, ()))
    for future in waiting:
        try:
            future.get_loop().call_soon_threadsafe(_wake, future)
        except RuntimeError:
            # A connection's loop may already be closing.
            continue


async def wait_for_access_change(bind):
    # The aligned half-second check covers expiry, external writes, YAML edits
    # and commits racing a previous read or a reconnect.
    loop = asyncio.get_running_loop()
    future = loop.create_future()
    with _lock:
        _waiters.setdefault(bind, set()).add(future)
    timer = loop.call_at((int(loop.time() * 2) + 1) / 2, _wake, future)
    try:
        await future
    finally:
        timer.cancel()
        with _lock:
            _waiters[bind].discard(future)
            if not _waiters[bind]:
                del _waiters[bind]


def _read(bind, requests):
    results = {}
    with Session(bind) as db:
        # Keys are digests. Raw tokens never enter the shared pending queue.
        keys = list({key for key, *_ in requests})
        active = {}
        for start in range(0, len(keys), 400):
            stmt = (
                select(UserSession, User, AccountPolicy)
                .options(load_only(User.id, User.role, User.is_active, User.must_change_password))
                .join(User, User.id == UserSession.user_id)
                .outerjoin(AccountPolicy, AccountPolicy.id == POLICY_ID)
                .where(UserSession.session_token.in_(keys[start:start + 400]))
            )
            for row, user, policy in db.exec(stmt):
                active[row.session_token] = (row, user, policy)
        valid = {}
        viewers = {}
        for request in requests:
            key, user_id, channel_id, fingerprint = request
            results[request] = None
            if key not in active:
                continue
            row, user, policy = active[key]
            if (user.id != user_id or not user.is_active or user.must_change_password
                    or session_is_expired(row, datetime.now(timezone.utc), policy)):
                continue
            valid[request] = user
            if fingerprint:
                viewers[user_id] = user

        revisions = {}
        if len(viewers) > 1:
            snapshots = build_user_access_snapshots(db, viewers)
            revisions = {uid: access_snapshot_fingerprint(value) for uid, value in snapshots.items()}
        for request, user in valid.items():
            _, user_id, channel_id, fingerprint = request
            if channel_id is not None:
                channel = db.get(Channel, channel_id)
                if channel is None or not user_can_access_channel(db, user, channel_id):
                    continue
            if fingerprint and user_id not in revisions:
                revisions[user_id] = fingerprint(db, user)
            results[request] = revisions[user_id] if fingerprint else True
    return results


async def _flush(batch_key):
    # Collect callers scheduled by the same timer tick. Detach before reading so
    # a check arriving during I/O can never reuse a pre-revocation result.
    requests, _ = _pending.pop(batch_key)
    return await asyncio.to_thread(_read, batch_key[1], tuple(requests))


async def live_check(bind, token, user_id, channel_id=None, fingerprint=None):
    if not token or len(token) > 256 or is_session_token_digest(token):
        return None
    batch_key = (asyncio.get_running_loop(), bind)
    request = (session_token_key(token), user_id, channel_id, fingerprint)
    if batch_key not in _pending:
        _pending[batch_key] = (set(), asyncio.create_task(_flush(batch_key)))
    pending, task = _pending[batch_key]
    pending.add(request)
    return (await asyncio.shield(task))[request]
