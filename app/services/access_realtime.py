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
from app.models.user import User
from app.services.access import (
    channel_is_sensitive,
    get_group_granted_channel_ids,
    get_user_access_group_ids,
    get_user_blocked_channel_ids,
    get_user_sensitive_mode,
)


def build_user_access_snapshot(session: Session, user: User) -> dict:
    """Return a deterministic snapshot of everything that can affect the player."""
    membership_ids = get_user_access_group_ids(session, user)
    channels = select(Channel).order_by(Channel.display_order, Channel.id)
    if user.role == "admin":
        relevant_channels = session.exec(channels).all()
        granted_ids = {channel.id for channel in relevant_channels}
    else:
        granted_ids = get_group_granted_channel_ids(session, membership_ids)
        relevant_channels = session.exec(channels.where(Channel.id.in_(granted_ids))).all() if granted_ids else []

    blocked_ids = get_user_blocked_channel_ids(session, user)
    sensitive_content_enabled = get_user_sensitive_mode(session, user)

    # Include the portable YAML sensitive flags themselves.  This makes an admin
    # changing channel.yaml immediately observable even when no database row was
    # modified by that operation.
    sensitive_ids = {
        channel.id for channel in relevant_channels if channel_is_sensitive(channel)
    }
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
