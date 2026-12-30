"""Realtime fingerprints for viewer authorization state.

The player uses this as a lightweight, server-authoritative change detector.  The
fingerprint intentionally includes both effective access and the underlying
viewer preferences so a change is observable even when the final visible
channel set happens to stay the same.
"""

from __future__ import annotations

import hashlib
import json

from sqlmodel import Session, select

from app.models.channel import Channel
from app.models.access import UserAccessGroup, GroupChannelAccess
from app.models.user import User
from app.models.preferences import UserBlockedChannel, UserPreference
from app.services.access import channel_is_sensitive


def build_user_access_snapshots(session: Session, users: dict[int, User]) -> dict[int, dict]:
    """Read one batch of users. Never reuse an authorization across checks."""
    groups = {uid: set() for uid in users}
    granted = {uid: set() for uid in users}
    blocked = {uid: set() for uid in users}
    modes = {}
    for uid, group, channel in session.exec(
        select(UserAccessGroup.user_id, UserAccessGroup.group_id, GroupChannelAccess.channel_id)
        .outerjoin(GroupChannelAccess, UserAccessGroup.group_id == GroupChannelAccess.group_id)
        .where(UserAccessGroup.user_id.in_(users.keys()))
    ):
        groups[uid].add(group)
        if channel is not None:
            granted[uid].add(channel)
    for uid, mode, channel in session.exec(
        select(User.id, UserPreference.sensitive_content_enabled, UserBlockedChannel.channel_id)
        .outerjoin(UserPreference, UserPreference.user_id == User.id)
        .outerjoin(UserBlockedChannel, UserBlockedChannel.user_id == User.id)
        .where(User.id.in_(users.keys()))
    ):
        modes[uid] = bool(mode)
        if channel is not None:
            blocked[uid].add(channel)

    stmt = select(Channel).order_by(Channel.display_order, Channel.id)
    if not any(user.role == "admin" for user in users.values()):
        stmt = stmt.where(Channel.id.in_(set().union(*granted.values())))
    channels = session.exec(stmt).all()
    sensitive = {ch.id for ch in channels if channel_is_sensitive(ch)}
    result = {}
    for uid, user in users.items():
        allowed = {ch.id for ch in channels} if user.role == "admin" else granted[uid]
        result[uid] = _snapshot(user, groups[uid], allowed, blocked[uid], modes.get(uid, False),
                                sensitive & allowed, [ch for ch in channels if ch.id in allowed])
    return result


def build_user_access_snapshot(session: Session, user: User) -> dict:
    return build_user_access_snapshots(session, {user.id: user})[user.id]


def _snapshot(user, membership_ids, granted_ids, blocked_ids, sensitive_content_enabled,
              sensitive_ids, relevant_channels):
    visible_ids = granted_ids - blocked_ids
    if not sensitive_content_enabled:
        visible_ids -= sensitive_ids
    channel_catalog = [
        {"id": channel.id, "name": channel.name}
        for channel in relevant_channels
    ]

    return {
        "user_id": user.id,
        "role": user.role,
        "is_active": bool(user.is_active),
        "group_ids": sorted(membership_ids),
        "granted_channel_ids": sorted(granted_ids),
        "blocked_channel_ids": sorted(blocked_ids),
        "sensitive_content_enabled": sensitive_content_enabled,
        "sensitive_channel_ids": sorted(sensitive_ids),
        "channel_catalog": channel_catalog,
        "visible_channel_ids": sorted(visible_ids),
    }


def access_snapshot_fingerprint(snapshot: dict) -> str:
    raw = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def build_user_access_fingerprint(session: Session, user: User) -> str:
    return access_snapshot_fingerprint(build_user_access_snapshot(session, user))
