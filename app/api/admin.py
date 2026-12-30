import asyncio
from shutil import disk_usage
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import case, delete
from starlette.concurrency import run_in_threadpool
from sqlmodel import Session, func, select

from app.services.languages import Message, current_language, exception_detail, translate
from app.api.admin_audience import read_audience
from app.api.live_checks import commit_access_change
from app.api.deps import get_current_admin, session_is_expired
from app.api.media import to_media_item_read
from app.core.config import settings
from app.core.security import (
    SESSION_COOKIE_NAME, as_utc, get_session_absolute_expiry, hash_password, session_token_matches,
)
from app.db.session import get_session
from app.models.channel import Channel, ChannelRead
from app.models.access import (AccessGroup, AccessGroupCreate, AccessGroupRead, AccessGroupUpdate, GroupChannelAccess, UserAccessGroup)
from app.models.media import MediaItem, MediaItemRead
from app.models.preferences import UserBlockedChannel, UserPreference
from app.models.user import (
    PasswordResetRequest,
    User,
    UserCreate,
    UserRead,
    UserSession,
    UserUpdate,
)
from app.services.account_policy import AccountPolicy, DAY_MINUTES, POLICY_ID, validate_account_password
from app.services.appearance import (
    MAX_APPEARANCE_BODY, Appearance, AppearanceUpdate, load_appearance, logo_url, save_appearance,
)
from app.services.channel import channel_engine
from app.services.access import (
    ensure_group_membership_removal_is_safe,
    group_to_read,
    replace_group_channels,
    replace_group_memberships,
)
from app.services.optimization import OptimizationProfile, optimization_manager
from app.services.normalization import normalization_manager
from app.services.media_processing import media_processing_priority_manager
from app.services.system_update import SystemUpdateError, system_update_manager
from app.services.media_config import (
    CHANNEL_CONFIG_FILENAME,
    CONFIG_VERSION,
    ChannelConfig,
    FranchiseConfig,
    SeriesConfig,
    get_channel_dir,
    get_franchise_dir_from_relative_path,
    get_loose_movie_relative_path,
    get_series_dir_from_relative_path,
    load_channel_config,
    load_franchise_config,
    load_series_config,
    save_channel_config,
    save_franchise_config,
    save_series_config,
)
from app.services.media_defaults import MediaConfigKind, media_defaults_for_admin, save_media_defaults
from app.services.client_assets import appearance_assets, with_asset_version
from app.services.scanner import bump_library_revision, get_library_revision
from app.services.library_browser import library_items, library_totals
from app.services.viewer_presence import viewer_presence


router = APIRouter(
    prefix="/admin",
    tags=["Admin"],
    dependencies=[Depends(get_current_admin)],
)


def appearance_for_admin(session: Session) -> dict:
    return {
        **appearance_assets(*load_appearance(session)),
        "defaults": Appearance(),
        "default_logo_url": with_asset_version(logo_url(None)),
    }


@router.get("/appearance")
def get_appearance(session: Session = Depends(get_session)):
    return appearance_for_admin(session)


@router.post("/appearance/preview")
def preview_appearance(draft: Appearance):
    """Project draft colors without changing the published appearance."""
    return {"css": draft.css_values()}


def apply_appearance_update(session: Session, body: bytearray):
    try:
        update = AppearanceUpdate.model_validate_json(body)
        save_appearance(session, update)
    except ValidationError as exc:
        error = exc.errors(include_input=False)[0]
        detail = error["msg"].removeprefix("Value error, ")
        if error["type"] != "value_error":
            detail = Message("admin.check_the_name_and_selected_colors")
        elif isinstance(error.get("ctx", {}).get("error"), ValueError):
            detail = exception_detail(error["ctx"]["error"])
        raise HTTPException(status_code=422, detail=detail) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=exception_detail(exc)) from exc
    return appearance_for_admin(session)


@router.put("/appearance")
async def update_appearance(request: Request, session: Session = Depends(get_session)):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(status_code=415, detail=Message("admin.send_settings_as_json"))
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_APPEARANCE_BODY:
            raise HTTPException(status_code=413, detail=Message("admin.the_logo_must_be_512_kb_or"))
        body.extend(chunk)
    return await run_in_threadpool(apply_appearance_update, session, body)


@router.get("/media-defaults/{kind}")
def get_media_defaults(kind: MediaConfigKind, session: Session = Depends(get_session)):
    return media_defaults_for_admin(session, kind)


@router.put("/media-defaults/{kind}")
def update_media_defaults(
    kind: MediaConfigKind, payload: dict, session: Session = Depends(get_session),
):
    try:
        save_media_defaults(session, kind, payload)
    except ValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail=exc.errors(include_url=False, include_context=False, include_input=False),
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=exception_detail(exc)) from exc
    return media_defaults_for_admin(session, kind)


# ==========================================================
# SYSTEM UPDATE
# ==========================================================

@router.get("/system/update", summary="Check System Update")
async def get_system_update_status(session: Session = Depends(get_session)):
    """Fetch origin/main and report available updates."""
    try:
        return translate(await asyncio.to_thread(system_update_manager.get_status, fetch=True), current_language(session))
    except SystemUpdateError as exc:
        raise HTTPException(status_code=exc.http_status, detail=exception_detail(exc)) from exc


class SystemRollbackConfirmation(BaseModel):
    rollback_from: str
    rollback_to: str


@router.post(
    "/system/update",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Update and Restart System",
)
async def update_and_restart_system(confirmation: SystemRollbackConfirmation | None = None, session: Session = Depends(get_session)):
    """Apply the update, then restart after returning the response."""
    try:
        result = await asyncio.to_thread(
            system_update_manager.apply_update,
            **(confirmation.model_dump() if confirmation else {}),
        )
        system_update_manager.schedule_restart()
        return translate(result, current_language(session))
    except SystemUpdateError as exc:
        raise HTTPException(status_code=exc.http_status, detail=exception_detail(exc)) from exc


# ==========================================================
# ADMIN CHANNEL SCHEMAS
# ==========================================================

class ChannelOrderUpdate(BaseModel):
    channel_ids: list[int] = Field(min_length=1)


class ChannelSettingsUpdate(BaseModel):
    batch_size: int = Field(ge=1, le=100)
    start_mode: Literal["any", "even", "odd"]
    loop: bool


class SeriesPortableConfigUpdate(BaseModel):
    relative_dir: str = Field(min_length=1, max_length=500)
    config: SeriesConfig


class FranchisePortableConfigUpdate(BaseModel):
    relative_dir: str = Field(min_length=1, max_length=500)
    config: FranchiseConfig


def _get_admin_channel_or_404(session: Session, channel_id: int) -> Channel:
    channel = session.get(Channel, channel_id)
    if not channel:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=Message("admin.channel_not_found"),
        )
    return channel


def _channel_config_dir_or_404(channel: Channel):
    channel_dir = get_channel_dir(channel.folder_name, channel.name)
    if not channel_dir.exists() or not channel_dir.is_dir():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=Message("admin.the_channel_folder_does_not_exist"),
        )
    return channel_dir


def _relative_config_target(channel_dir, relative_dir: str, kind: str):
    """Resolve only UI-discovered series/franchise directories inside a channel."""
    clean = relative_dir.strip().replace("\\", "/")
    relative = Path(clean)
    if not clean or relative.is_absolute() or ".." in relative.parts:
        raise HTTPException(status_code=400, detail=Message("admin.invalid_configuration_path"))

    parts = relative.parts
    if kind == "series":
        valid = len(parts) == 2 and parts[0].casefold() == "series"
    else:
        valid = len(parts) == 2 and parts[0].casefold() == "movies"

    if not valid:
        raise HTTPException(status_code=400, detail=Message("admin.invalid_configuration_path"))

    root = channel_dir.resolve()
    target = (channel_dir / relative).resolve()
    if target == root or root not in target.parents or not target.is_dir():
        raise HTTPException(status_code=404, detail=Message("admin.the_requested_content_no_longer_exists"))
    return target


def _portable_channel_configuration(session: Session, channel: Channel) -> dict:
    channel_dir = _channel_config_dir_or_404(channel)
    channel_config = load_channel_config(channel_dir)

    indexed_items = list(
        session.exec(select(MediaItem).where(MediaItem.channel_id == channel.id)).all()
    )
    series_counts: dict[str, int] = {}
    franchise_counts: dict[str, int] = {}
    loose_movie_items: list[dict] = []

    for item in indexed_items:
        if item.media_type == "movie":
            franchise_dir = get_franchise_dir_from_relative_path(
                item.relative_path, item.media_type
            )
            if franchise_dir is not None and franchise_dir.exists():
                try:
                    rel = franchise_dir.relative_to(channel_dir).as_posix()
                except ValueError:
                    continue
                franchise_counts[rel] = franchise_counts.get(rel, 0) + 1
            else:
                loose_rel = get_loose_movie_relative_path(item.relative_path, item.media_type)
                if loose_rel is not None:
                    loose_movie_items.append({
                        "relative_path": loose_rel,
                        "name": item.media_title,
                        "weight": int(channel_config.loose_movie_weights.get(loose_rel, 1)),
                    })
            continue

        series_dir = get_series_dir_from_relative_path(
            item.relative_path, item.media_type
        )
        if series_dir is not None and series_dir.exists():
            try:
                rel = series_dir.relative_to(channel_dir).as_posix()
            except ValueError:
                continue
            series_counts[rel] = series_counts.get(rel, 0) + 1

    children = [p for p in channel_dir.iterdir() if p.is_dir()]
    canonical_series_root = next(
        (p for p in children if p.name.casefold() == "series"), None
    )
    canonical_movies_root = next(
        (p for p in children if p.name.casefold() == "movies"), None
    )

    series_dirs = []
    if canonical_series_root is not None:
        series_dirs.extend(p for p in canonical_series_root.iterdir() if p.is_dir())

    franchise_dirs = []
    if canonical_movies_root is not None:
        franchise_dirs.extend(p for p in canonical_movies_root.iterdir() if p.is_dir())

    series_payload = []
    seen = set()
    for series_dir in sorted(series_dirs, key=lambda path: path.name.casefold()):
        resolved = series_dir.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        rel = series_dir.relative_to(channel_dir).as_posix()
        if series_counts.get(rel, 0) <= 0:
            continue
        cfg = load_series_config(series_dir)
        series_payload.append({
            "relative_dir": rel,
            "name": cfg.name.strip() or series_dir.name,
            "episode_count": series_counts.get(rel, 0),
            "config": cfg.model_dump(mode="json"),
        })

    franchise_payload = []
    for franchise_dir in sorted(franchise_dirs, key=lambda path: path.name.casefold()):
        rel = franchise_dir.relative_to(channel_dir).as_posix()
        if franchise_counts.get(rel, 0) <= 0:
            continue
        cfg = load_franchise_config(franchise_dir)
        franchise_payload.append({
            "relative_dir": rel,
            "folder_name": franchise_dir.name,
            "name": cfg.name.strip() or franchise_dir.name,
            "movie_count": franchise_counts.get(rel, 0),
            "config": cfg.model_dump(mode="json"),
        })

    loose_movie_items.sort(key=lambda item: item["name"].casefold())
    return {
        "channel_id": channel.id,
        "folder_name": channel.folder_name or channel.name,
        "channel": channel_config.model_dump(mode="json"),
        "series": series_payload,
        "franchises": franchise_payload,
        # Kept for backwards-compatible clients while the new payload exposes
        # each standalone movie so the admin can configure weights and filters.
        "loose_movies": len(loose_movie_items),
        "loose_movie_items": loose_movie_items,
    }


# ==========================================================
# 1. USER MANAGEMENT
# ==========================================================

@router.get("/users", response_model=List[UserRead], summary="List Users")
def list_users(session: Session = Depends(get_session)) -> List[UserRead]:
    """List all registered users."""
    users = session.exec(select(User).order_by(User.created_at.desc())).all()
    return [
        UserRead(
            id=u.id,  # type: ignore[arg-type]
            username=u.username,
            role=u.role,
            is_active=u.is_active,
            must_change_password=u.must_change_password,
            created_at=u.created_at,
            last_login_at=u.last_login_at,
        )
        for u in users
    ]


@router.post(
    "/users",
    response_model=UserRead,
    status_code=status.HTTP_201_CREATED,
    summary="Create User",
)
def create_user(
    user_in: UserCreate,
    session: Session = Depends(get_session),
) -> UserRead:
    """Create a new user account."""
    username = user_in.username.strip()

    if len(username) < 3:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=Message("auth.username_too_short"),
        )

    try:
        validate_account_password(session, user_in.password, username)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=exception_detail(exc),
        ) from exc

    existing = session.exec(select(User).where(User.username == username)).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=Message("admin.the_username_username_is_already_in_use", username=username),
        )

    role = "admin" if user_in.role == "admin" else "user"

    access_group = None
    if role == "user":
        if user_in.group_id is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=Message("admin.every_viewer_must_belong_to_an_access"),
            )
        access_group = session.get(AccessGroup, user_in.group_id)
        if access_group is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=Message("admin.the_selected_access_group_does_not_exist"),
            )

    new_user = User(
        username=username,
        password_hash=hash_password(user_in.password),
        role=role,
        is_active=True,
        created_at=datetime.now(timezone.utc),
    )
    session.add(new_user)
    session.flush()
    if access_group is not None:
        session.add(UserAccessGroup(user_id=new_user.id, group_id=access_group.id))
    session.commit()
    session.refresh(new_user)

    return UserRead(
        id=new_user.id,  # type: ignore[arg-type]
        username=new_user.username,
        role=new_user.role,
        is_active=new_user.is_active,
        must_change_password=new_user.must_change_password,
        created_at=new_user.created_at,
        last_login_at=new_user.last_login_at,
    )


@router.patch(
    "/users/{user_id}",
    response_model=UserRead,
    summary="Update User Status or Role",
)
def update_user(
    user_id: int,
    user_update: UserUpdate,
    admin: User = Depends(get_current_admin),
    session: Session = Depends(get_session),
) -> UserRead:
    """Update role or active status of a user."""
    target_user = session.get(User, user_id)
    if not target_user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=Message("admin.user_not_found"),
        )

    if target_user.id == admin.id:
        if user_update.is_active is False:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=Message("admin.you_cannot_disable_your_own_administrator_account"),
            )
        if user_update.role and user_update.role != "admin":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=Message("admin.you_cannot_remove_your_own_administrator_role"),
            )

    if user_update.role in ["user", "admin"]:
        if user_update.role == "user" and target_user.role != "user":
            membership = session.exec(
                select(UserAccessGroup).where(UserAccessGroup.user_id == target_user.id)
            ).first()
            if membership is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        Message("admin.assign_this_account_to_at_least_one")
                    ),
                )
        target_user.role = user_update.role

    if user_update.is_active is not None:
        target_user.is_active = user_update.is_active

        if not user_update.is_active:
            active_sessions = session.exec(
                select(UserSession).where(UserSession.user_id == target_user.id)
            ).all()
            for active_session in active_sessions:
                session.delete(active_session)

    session.add(target_user)
    commit_access_change(session)
    session.refresh(target_user)

    return UserRead(
        id=target_user.id,  # type: ignore[arg-type]
        username=target_user.username,
        role=target_user.role,
        is_active=target_user.is_active,
        must_change_password=target_user.must_change_password,
        created_at=target_user.created_at,
        last_login_at=target_user.last_login_at,
    )


class AccountPolicyUpdate(BaseModel):
    idle_minutes: int | None = Field(ge=1, le=365 * DAY_MINUTES, strict=True)
    min_password_length: int = Field(ge=8, le=64, strict=True)


@router.get("/account-policy")
def read_account_policy(session: Session = Depends(get_session)):
    policy = session.get(AccountPolicy, POLICY_ID)
    return {
        "idle_minutes": policy.idle_minutes if policy else settings.SESSION_EXPIRE_DAYS * DAY_MINUTES,
        "min_password_length": policy.min_password_length if policy else AccountPolicy().min_password_length,
        "absolute_days": settings.SESSION_ABSOLUTE_MAX_DAYS,
    }


@router.put("/account-policy")
def save_account_policy(payload: AccountPolicyUpdate, session: Session = Depends(get_session)):
    policy = session.get(AccountPolicy, POLICY_ID)
    now = datetime.now(timezone.utc)
    # Preserve valid legacy sessions and retire expired rows before relaxing any limit.
    for active in session.exec(select(UserSession)):
        if session_is_expired(active, now, policy):
            session.delete(active)
        elif policy is None:
            absolute = active.absolute_expires_at or get_session_absolute_expiry(active.created_at)
            active.absolute_expires_at = absolute
            active.expires_at = absolute
            active.last_activity_at = active.last_activity_at or now

    if policy is None:
        policy = AccountPolicy()
    policy.idle_minutes = payload.idle_minutes
    policy.min_password_length = payload.min_password_length
    session.add(policy)
    commit_access_change(session)
    return read_account_policy(session)


def _request_token(request: Request) -> str:
    cookie = request.cookies.get(SESSION_COOKIE_NAME)
    if cookie:
        return cookie
    authorization = request.headers.get("authorization", "")
    return authorization[7:].strip() if authorization.startswith("Bearer ") else ""


@router.get("/users/{user_id}/sessions")
def list_user_sessions(user_id: int, request: Request, session: Session = Depends(get_session)):
    if session.get(User, user_id) is None:
        raise HTTPException(status_code=404, detail=Message("admin.user_not_found"))
    token = _request_token(request)
    now = datetime.now(timezone.utc)
    policy = session.get(AccountPolicy, POLICY_ID)
    rows = session.exec(
        select(UserSession).where(UserSession.user_id == user_id).order_by(UserSession.created_at.desc())
    )
    return [
        {
            "id": row.public_id,
            "user_agent": row.user_agent,
            "created_at": as_utc(row.created_at),
            "last_activity_at": as_utc(row.last_activity_at) if row.last_activity_at else None,
            "current": bool(token and session_token_matches(row.session_token, token)),
        }
        for row in rows
        if not session_is_expired(row, now, policy)
    ]


@router.delete("/users/{user_id}/sessions", status_code=204)
def revoke_all_user_sessions(user_id: int, session: Session = Depends(get_session)):
    session.execute(delete(UserSession).where(UserSession.user_id == user_id))
    commit_access_change(session)


@router.delete("/users/{user_id}/sessions/{session_id}", status_code=204)
def revoke_user_session(user_id: int, session_id: str, session: Session = Depends(get_session)):
    session.execute(delete(UserSession).where(
        UserSession.user_id == user_id, UserSession.public_id == session_id
    ))
    commit_access_change(session)


@router.post("/users/{user_id}/reset-password", summary="Reset User Password")
def reset_password(
    user_id: int,
    req: PasswordResetRequest,
    session: Session = Depends(get_session),
):
    """Reset password for a user."""
    target_user = session.get(User, user_id)
    if not target_user:
        raise HTTPException(status_code=404, detail=Message("admin.user_not_found"))
    try:
        validate_account_password(session, req.new_password, target_user.username)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=exception_detail(exc)) from exc

    target_user.password_hash = hash_password(req.new_password)
    target_user.must_change_password = False
    session.add(target_user)

    active_sessions = session.exec(
        select(UserSession).where(UserSession.user_id == target_user.id)
    ).all()
    for active_session in active_sessions:
        session.delete(active_session)

    commit_access_change(session)
    return translate({
        "message": Message("admin.password_reset_for_username", username=target_user.username)
    }, current_language(session))


@router.delete("/users/{user_id}", summary="Delete User")
def delete_user(
    user_id: int,
    admin: User = Depends(get_current_admin),
    session: Session = Depends(get_session),
):
    """Delete a user account."""
    if user_id == admin.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=Message("admin.you_cannot_delete_your_own_administrator_account"),
        )

    target_user = session.get(User, user_id)
    if not target_user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=Message("admin.user_not_found"),
        )

    active_sessions = session.exec(
        select(UserSession).where(UserSession.user_id == target_user.id)
    ).all()
    for active_session in active_sessions:
        session.delete(active_session)

    memberships = session.exec(
        select(UserAccessGroup).where(UserAccessGroup.user_id == target_user.id)
    ).all()
    for membership in memberships:
        session.delete(membership)

    blocked_channels = session.exec(
        select(UserBlockedChannel).where(UserBlockedChannel.user_id == target_user.id)
    ).all()
    for blocked in blocked_channels:
        session.delete(blocked)
    preference = session.get(UserPreference, target_user.id)
    if preference:
        session.delete(preference)

    session.delete(target_user)
    commit_access_change(session)

    return translate({
        "message": Message("admin.user_username_deleted", username=target_user.username)
    }, current_language(session))


# ==========================================================
# 1.5 ACCESS GROUP MANAGEMENT
# ==========================================================

@router.get("/groups", response_model=List[AccessGroupRead], summary="List Access Groups")
def list_access_groups(session: Session = Depends(get_session)) -> List[AccessGroupRead]:
    groups = session.exec(select(AccessGroup).order_by(AccessGroup.name)).all()
    members = {group.id: [] for group in groups}
    grants = {group.id: [] for group in groups}
    for group_id, user_id in session.exec(select(UserAccessGroup.group_id, UserAccessGroup.user_id)):
        if group_id in members:
            members[group_id].append(user_id)
    for group_id, channel_id in session.exec(select(GroupChannelAccess.group_id, GroupChannelAccess.channel_id)):
        if group_id in grants:
            grants[group_id].append(channel_id)
    return [
        AccessGroupRead(id=group.id, name=group.name, created_at=group.created_at,
                        user_ids=sorted(members[group.id]), channel_ids=sorted(grants[group.id]))
        for group in groups
    ]


@router.post("/groups", response_model=AccessGroupRead, status_code=status.HTTP_201_CREATED, summary="Create Access Group")
def create_access_group(
    group_in: AccessGroupCreate,
    session: Session = Depends(get_session),
) -> AccessGroupRead:
    name = group_in.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail=Message("admin.group_name_is_required"))
    existing = session.exec(select(AccessGroup).where(AccessGroup.name == name)).first()
    if existing:
        raise HTTPException(status_code=400, detail=Message("admin.a_group_named_name_already_exists", name=name))

    group = AccessGroup(name=name)
    session.add(group)
    session.flush()
    replace_group_memberships(session, group.id, group_in.user_ids)
    replace_group_channels(session, group.id, group_in.channel_ids)
    commit_access_change(session)
    session.refresh(group)
    return group_to_read(session, group)


@router.patch("/groups/{group_id}", response_model=AccessGroupRead, summary="Update Access Group")
def update_access_group(
    group_id: int,
    group_in: AccessGroupUpdate,
    session: Session = Depends(get_session),
) -> AccessGroupRead:
    group = session.get(AccessGroup, group_id)
    if not group:
        raise HTTPException(status_code=404, detail=Message("admin.group_not_found"))

    if group_in.name is not None:
        name = group_in.name.strip()
        if not name:
            raise HTTPException(status_code=400, detail=Message("admin.group_name_is_required"))
        duplicate = session.exec(
            select(AccessGroup).where(AccessGroup.name == name, AccessGroup.id != group_id)
        ).first()
        if duplicate:
            raise HTTPException(status_code=400, detail=Message("admin.a_group_named_name_already_exists", name=name))
        group.name = name
        session.add(group)

    if group_in.user_ids is not None:
        replace_group_memberships(session, group_id, group_in.user_ids)
    if group_in.channel_ids is not None:
        replace_group_channels(session, group_id, group_in.channel_ids)

    commit_access_change(session)
    session.refresh(group)
    return group_to_read(session, group)


@router.delete("/groups/{group_id}", summary="Delete Access Group")
def delete_access_group(group_id: int, session: Session = Depends(get_session)):
    group = session.get(AccessGroup, group_id)
    if not group:
        raise HTTPException(status_code=404, detail=Message("admin.group_not_found"))

    memberships = session.exec(
        select(UserAccessGroup).where(UserAccessGroup.group_id == group_id)
    ).all()
    ensure_group_membership_removal_is_safe(
        session, group_id, {membership.user_id for membership in memberships}
    )
    for membership in memberships:
        session.delete(membership)
    for grant in session.exec(select(GroupChannelAccess).where(GroupChannelAccess.group_id == group_id)).all():
        session.delete(grant)
    session.delete(group)
    commit_access_change(session)
    return translate({"message": Message("admin.group_name_deleted", name=group.name)}, current_language(session))


# ==========================================================
# 2. STATS & LIBRARY DASHBOARD
# ==========================================================

@router.get("/stats", summary="Admin Dashboard Statistics")
def get_admin_stats(session: Session = Depends(get_session)):
    """System statistics.

    Fetch each channel’s current broadcast separately with:
    GET /api/channels/{channel_id}/now-playing"""
    total_items, series_episodes, total_movies, total_duration = session.exec(select(
        func.count(MediaItem.id),
        func.count(case((MediaItem.media_type == "episode", 1))),
        func.count(case((MediaItem.media_type == "movie", 1))),
        func.coalesce(func.sum(MediaItem.duration), 0.0),
    )).one()
    series = (
        select(MediaItem.channel_id, MediaItem.media_title)
        .where(MediaItem.media_type == "episode")
        .distinct()
        .subquery()
    )
    unique_series = session.exec(select(func.count()).select_from(series)).one()

    total_users, active_users = session.exec(select(
        func.count(User.id),
        func.count(case((User.is_active.is_(True), 1))),
    )).one()

    try:
        media_free_bytes = disk_usage(settings.MEDIA_DIR).free
    except OSError:
        media_free_bytes = None

    return {
        "media": {
            "free_bytes": media_free_bytes,
            "total_episodes": total_items,
            "series_episodes": series_episodes,
            "total_movies": total_movies,
            "unique_series": unique_series,
            "total_duration_seconds": round(total_duration, 2),
            "total_duration_hours": round(total_duration / 3600, 2),
        },
        "users": {
            "total_users": total_users,
            "active_users": active_users,
        },
    }


@router.get("/dashboard/processing")
def dashboard_processing(session: Session = Depends(get_session)):
    job = normalization_manager.get_active_job()
    operation = "normalization"
    if job is None:
        job = optimization_manager.get_active_job()
        operation = "optimization"
    if job is None:
        return {"job": None}
    return translate({"job": {
        "id": job.id, "operation": operation,
        "kind": Message(f"admin.{operation}"), "progress": job.progress,
    }}, current_language(session))


@router.get(
    "/library",
    response_model=List[MediaItemRead],
    summary="Browse Media Library",
)
def browse_library(
    q: Optional[str] = Query(None, description="Search term for series, movie, franchise or episode title"),
    session: Session = Depends(get_session),
) -> List[MediaItemRead]:
    """Inspect all indexed media in the library with search capability."""
    return [to_media_item_read(ep) for ep in session.exec(library_items(session, q or ""))]


@router.get("/library/browse")
def library_page(
    view: Literal["tree", "files"] = "tree",
    q: str = "",
    page: int = Query(1, ge=1),
    session: Session = Depends(get_session),
):
    # SQLite SAVEPOINT keeps the revision and results consistent and releases
    # the read lock before streaming the HTTP response.
    with session.begin_nested():
        revision = get_library_revision(session)
        totals, channels = library_totals(session, q)
        size = 50
        page = min(page, max(1, (totals["files"] + size - 1) // size))
        items = []
        if view == "files":
            stmt = library_items(session, q).offset((page - 1) * size).limit(size)
            items = [to_media_item_read(ep) for ep in session.exec(stmt)]
        return {
            "revision": revision, "summary": totals, "page": page, "page_size": size,
            "channels": channels if view == "tree" else [], "items": items,
        }


@router.get("/library/folder")
def library_folder(
    channel_id: Optional[int] = None,
    q: str = "",
    session: Session = Depends(get_session),
):
    # SQLite SAVEPOINT keeps the revision and results consistent and releases
    # the read lock before streaming the HTTP response.
    with session.begin_nested():
        revision = get_library_revision(session)
        stmt = library_items(session, q).where(MediaItem.channel_id == channel_id)
        return {"revision": revision, "items": [to_media_item_read(ep) for ep in session.exec(stmt)]}


# ==========================================================
# 2.5 LIBRARY OPTIMIZATION
# ==========================================================


class OptimizationProfileUpdate(BaseModel):
    resolution: Literal["1080p", "720p", "480p"]
    crf: int = Field(ge=18, le=30)
    bitrate_1080_mbps: float = Field(gt=0.0, le=20.0)
    bitrate_720_mbps: float = Field(gt=0.0, le=12.0)
    bitrate_sd_mbps: float = Field(gt=0.0, le=8.0)
    confirm_resolution_loss: bool = False


class ProcessingPriorityUpdate(BaseModel):
    priority: Literal["low", "normal", "high"]


@router.get("/library/processing/priority", summary="Get Media Processing Priority")
def get_media_processing_priority(session: Session = Depends(get_session)):
    return translate(media_processing_priority_manager.api_data(), current_language(session))


@router.put("/library/processing/priority", summary="Update Media Processing Priority")
def update_media_processing_priority(req: ProcessingPriorityUpdate, session: Session = Depends(get_session)):
    profile = media_processing_priority_manager.update_priority(req.priority)
    data = media_processing_priority_manager.api_data(profile)
    data["active_job"] = (
        normalization_manager.get_active_job() is not None
        or optimization_manager.get_active_job() is not None
    )
    return translate(data, current_language(session))


def _profile_api_data(profile: OptimizationProfile) -> dict:
    resolution = "1080p"
    if profile.max_height <= 480:
        resolution = "480p"
    elif profile.max_height <= 720:
        resolution = "720p"
    return {
        "resolution": resolution,
        "max_width": profile.max_width,
        "max_height": profile.max_height,
        "crf": profile.crf,
        "preset": profile.preset,
        "bitrate_1080_mbps": round(profile.target_video_bitrates["1080p"] / 1_000_000, 2),
        "bitrate_720_mbps": round(profile.target_video_bitrates["720p"] / 1_000_000, 2),
        "bitrate_sd_mbps": round(profile.target_video_bitrates["sd"] / 1_000_000, 2),
        "min_savings_percent": round(profile.min_savings_ratio * 100, 1),
    }


@router.get("/library/optimization/profile", summary="Get Optimization Profile")
def get_library_optimization_profile():
    return _profile_api_data(optimization_manager.profile)


@router.put("/library/optimization/profile", summary="Update Optimization Profile")
def update_library_optimization_profile(req: OptimizationProfileUpdate):
    dimensions = {
        "1080p": (1920, 1080),
        "720p": (1280, 720),
        "480p": (854, 480),
    }
    max_width, max_height = dimensions[req.resolution]
    current = optimization_manager.profile

    if max_height < current.max_height and not req.confirm_resolution_loss:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                Message("admin.lowering_the_maximum_resolution_can_replace_higher")
            ),
        )

    profile = OptimizationProfile(
        video_codec="hevc",
        max_width=max_width,
        max_height=max_height,
        crf=req.crf,
        preset=current.preset,
        min_savings_ratio=current.min_savings_ratio,
        target_video_bitrates={
            "1080p": int(req.bitrate_1080_mbps * 1_000_000),
            "720p": int(req.bitrate_720_mbps * 1_000_000),
            "sd": int(req.bitrate_sd_mbps * 1_000_000),
        },
        assumed_audio_bitrate=current.assumed_audio_bitrate,
    )
    try:
        updated = optimization_manager.update_profile(profile)
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exception_detail(exc)) from exc
    return _profile_api_data(updated)

@router.post("/library/normalization/analyze", summary="Analyze MP4 Normalization")
async def analyze_library_normalization(session: Session = Depends(get_session)):
    """Analyze which media files need conversion to the canonical MP4 format."""
    analysis = await normalization_manager.analyze()
    return translate(analysis.to_dict(), current_language(session))


@router.get("/library/normalization/analysis", summary="Get Latest MP4 Normalization Analysis")
def get_latest_library_normalization_analysis(session: Session = Depends(get_session)):
    analysis = normalization_manager.latest_analysis
    if analysis is None:
        raise HTTPException(status_code=404, detail=Message("admin.mp4_conversion_has_not_been_analyzed_yet"))
    return translate(analysis.to_dict(), current_language(session))


@router.post("/library/normalization", status_code=status.HTTP_202_ACCEPTED, summary="Normalize Library to MP4")
async def start_library_normalization(session: Session = Depends(get_session)):
    if optimization_manager.get_active_job() is not None:
        raise HTTPException(status_code=409, detail=Message("admin.wait_for_the_running_optimization_to_finish"))
    try:
        job = await normalization_manager.create_job()
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=exception_detail(exc)) from exc
    return translate(job.to_dict(), current_language(session))


@router.get("/library/normalization/active", summary="Get Active MP4 Normalization Job")
def get_active_library_normalization_job(session: Session = Depends(get_session)):
    job = normalization_manager.get_active_job()
    return translate(job.to_dict() if job is not None else None, current_language(session))


@router.get("/library/normalization/{job_id}", summary="MP4 Normalization Job Progress")
def get_library_normalization_job(job_id: int, session: Session = Depends(get_session)):
    job = normalization_manager.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=Message("admin.conversion_job_not_found"))
    return translate(job.to_dict(), current_language(session))


@router.get("/library/normalization/{job_id}/details", summary="MP4 Normalization Job File Details")
def get_library_normalization_job_details(job_id: int, session: Session = Depends(get_session)):
    job = normalization_manager.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=Message("admin.conversion_job_not_found"))
    return translate(job.details_dict(), current_language(session))


@router.post("/library/normalization/{job_id}/stop", summary="Stop MP4 Normalization Job")
async def stop_library_normalization_job(job_id: int, session: Session = Depends(get_session)):
    try:
        job = await normalization_manager.cancel_job(job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=Message("admin.conversion_job_not_found")) from exc
    return translate(job.to_dict(), current_language(session))


@router.post("/library/optimization/analyze", summary="Analyze Library Optimization")
async def analyze_library_optimization(session: Session = Depends(get_session)):
    """Read-only FFprobe scan. No optimization state is written to SQLite."""
    analysis = await optimization_manager.analyze()
    return translate(analysis.to_dict(), current_language(session))


@router.get("/library/optimization/analysis", summary="Get Latest Optimization Analysis")
def get_latest_library_optimization_analysis(session: Session = Depends(get_session)):
    analysis = optimization_manager.latest_analysis
    if analysis is None:
        raise HTTPException(status_code=404, detail=Message("admin.the_library_has_not_been_analyzed_yet"))
    return translate(analysis.to_dict(), current_language(session))


@router.post("/library/optimization", status_code=status.HTTP_202_ACCEPTED, summary="Optimize Library")
async def start_library_optimization(session: Session = Depends(get_session)):
    """Start a single in-memory background optimization job."""
    if normalization_manager.get_active_job() is not None:
        raise HTTPException(status_code=409, detail=Message("admin.wait_for_the_running_mp4_conversion_to"))
    try:
        job = await optimization_manager.create_job()
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=exception_detail(exc)) from exc
    return translate(job.to_dict(), current_language(session))


@router.get("/library/optimization/active", summary="Get Active Optimization Job")
def get_active_library_optimization_job(session: Session = Depends(get_session)):
    """Return the queued/running optimization job so the admin UI can reconnect to it."""
    job = optimization_manager.get_active_job()
    return translate(job.to_dict() if job is not None else None, current_language(session))


@router.get("/library/optimization/{job_id}", summary="Optimization Job Progress")
def get_library_optimization_job(job_id: int, session: Session = Depends(get_session)):
    job = optimization_manager.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=Message("admin.optimization_job_not_found"))
    return translate(job.to_dict(), current_language(session))


@router.get("/library/optimization/{job_id}/details", summary="Optimization Job File Details")
def get_library_optimization_job_details(job_id: int, session: Session = Depends(get_session)):
    job = optimization_manager.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=Message("admin.optimization_job_not_found"))
    return translate(job.details_dict(), current_language(session))


@router.post("/library/optimization/{job_id}/stop", summary="Stop Optimization Job")
async def stop_library_optimization_job(job_id: int, session: Session = Depends(get_session)):
    try:
        job = await optimization_manager.cancel_job(job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=Message("admin.optimization_job_not_found")) from exc
    return translate(job.to_dict(), current_language(session))


# ==========================================================
# 3. CHANNEL ADMINISTRATION
# ==========================================================

@router.get("/channels", response_model=List[ChannelRead], summary="List All Channels for Admin")
def list_admin_channels(response: Response, session: Session = Depends(get_session)) -> List[ChannelRead]:
    """Return every channel for administration, independent of viewer filters."""
    response.headers["X-Catalog-Revision"] = str(get_library_revision(session))
    channels = session.exec(select(Channel).order_by(Channel.display_order, Channel.id)).all()
    result: list[ChannelRead] = []
    for channel in channels:
        channel_dir = get_channel_dir(channel.folder_name, channel.name)
        if channel_dir.exists():
            config = load_channel_config(channel_dir)
            result.append(ChannelRead(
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
            ))
        else:
            result.append(ChannelRead.model_validate(channel))
    return result

@router.put("/channels/order", response_model=List[ChannelRead], summary="Reorder Channels")
def reorder_channels(payload: ChannelOrderUpdate, session: Session = Depends(get_session)) -> List[ChannelRead]:
    """Persist one complete channel ordering atomically and publish a catalog revision."""
    channels = session.exec(select(Channel).order_by(Channel.display_order, Channel.id)).all()
    existing_ids = [channel.id for channel in channels]
    requested_ids = payload.channel_ids
    if len(requested_ids) != len(set(requested_ids)):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=Message("admin.the_list_contains_duplicate_channels"))
    if set(requested_ids) != set(existing_ids):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=Message("admin.the_list_must_include_each_registered_channel"))
    by_id = {channel.id: channel for channel in channels}
    for position, channel_id in enumerate(requested_ids, start=1):
        channel = by_id[channel_id]
        channel.display_order = position
        session.add(channel)
    bump_library_revision(session)
    session.commit()
    ordered = [by_id[channel_id] for channel_id in requested_ids]
    return [ChannelRead.model_validate(channel) for channel in ordered]


@router.get(
    "/channels/{channel_id}/now-playing",
    summary="Read Any Channel State for Admin",
)
async def admin_channel_now_playing(
    channel_id: int,
    include_viewers: bool = True,
    session: Session = Depends(get_session),
):
    channel = _get_admin_channel_or_404(session, channel_id)
    state = await channel_engine.get_current_state(session, channel_id)
    if not state:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=Message("admin.channel_name_has_no_active_broadcast", name=channel.name),
        )
    data = state.model_dump()
    if include_viewers:
        _, signals = viewer_presence(session.get_bind()).snapshot()
        audience = read_audience(session, {signal for signal in signals if signal[2] == channel_id})
        data["recent_viewers"] = audience[0]["viewers"] if audience else []
    return data


@router.post(
    "/channels/{channel_id}/skip",
    summary="Administrative Skip MediaItem",
)
async def admin_skip_episode(
    channel_id: int,
    session: Session = Depends(get_session),
):
    """Immediately advance this channel to its next episode."""
    channel = session.get(Channel, channel_id)
    if not channel:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=Message("admin.channel_not_found"),
        )

    current_state = await channel_engine.get_current_state(session, channel_id)
    if not current_state:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=Message("admin.channel_name_has_no_active_broadcast_to", name=channel.name),
        )

    await channel_engine.skip_episode(session, channel_id)
    new_state = await channel_engine.get_current_state(session, channel_id)

    if not new_state:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=Message("admin.could_not_start_the_next_episode_on", name=channel.name),
        )

    return {
        "message": "Episodio avanzado exitosamente.",
        "state": new_state,
    }


@router.get(
    "/channels/{channel_id}/configuration",
    summary="Read Portable Channel Configuration",
)
def get_portable_channel_configuration(
    channel_id: int,
    session: Session = Depends(get_session),
):
    """Return the YAML-backed channel, series and franchise configuration."""
    channel = _get_admin_channel_or_404(session, channel_id)
    return _portable_channel_configuration(session, channel)


@router.put(
    "/channels/{channel_id}/configuration",
    summary="Save Portable Channel Configuration",
)
async def save_portable_channel_configuration(
    channel_id: int,
    config: ChannelConfig,
    session: Session = Depends(get_session),
):
    channel = _get_admin_channel_or_404(session, channel_id)
    channel_dir = _channel_config_dir_or_404(channel)

    if config.version != CONFIG_VERSION:
        raise HTTPException(status_code=400, detail=Message("admin.unsupported_configuration_version"))

    new_name = config.name.strip()
    if not new_name:
        raise HTTPException(status_code=400, detail=Message("admin.channel_name_is_required"))
    config.name = new_name

    name_conflict = next(
        (
            candidate
            for candidate in session.exec(select(Channel)).all()
            if candidate.id != channel.id
            and candidate.name.casefold() == new_name.casefold()
        ),
        None,
    )
    if name_conflict:
        raise HTTPException(status_code=409, detail=Message("admin.another_channel_already_uses_that_name"))

    save_channel_config(channel_dir, config)
    if channel.name != new_name:
        channel.name = new_name
        session.add(channel)
        session.commit()
        session.refresh(channel)

    bump_library_revision(session)
    session.commit()

    await channel_engine.refresh_channel_schedule(session, channel_id)
    return _portable_channel_configuration(session, channel)


@router.put(
    "/channels/{channel_id}/series/configuration",
    summary="Save Portable Series Configuration",
)
async def save_portable_series_configuration(
    channel_id: int,
    payload: SeriesPortableConfigUpdate,
    session: Session = Depends(get_session),
):
    channel = _get_admin_channel_or_404(session, channel_id)
    channel_dir = _channel_config_dir_or_404(channel)
    if payload.config.version != CONFIG_VERSION:
        raise HTTPException(status_code=400, detail=Message("admin.unsupported_configuration_version"))

    series_dir = _relative_config_target(channel_dir, payload.relative_dir, "series")
    series_name = payload.config.name.strip()
    if not series_name:
        if "name" in payload.config.model_fields_set:
            raise HTTPException(status_code=400, detail=Message("admin.series_name_is_required"))
        current_config = load_series_config(series_dir)
        series_name = current_config.name.strip() or series_dir.name
    payload.config.name = series_name
    save_series_config(series_dir, payload.config)
    clean_relative = payload.relative_dir.strip().replace("\\", "/").rstrip("/")
    prefix = f"{channel.folder_name or channel.name}/{clean_relative}/"
    episodes = session.exec(
        select(MediaItem).where(
            MediaItem.channel_id == channel.id,
            MediaItem.media_type == "episode",
        )
    ).all()
    for episode in episodes:
        if episode.relative_path.startswith(prefix):
            episode.media_title = series_name
            session.add(episode)
    bump_library_revision(session)
    session.commit()
    await channel_engine.refresh_channel_schedule(session, channel_id)
    return _portable_channel_configuration(session, channel)


@router.put(
    "/channels/{channel_id}/franchises/configuration",
    summary="Save Portable Movie Franchise Configuration",
)
async def save_portable_franchise_configuration(
    channel_id: int,
    payload: FranchisePortableConfigUpdate,
    session: Session = Depends(get_session),
):
    channel = _get_admin_channel_or_404(session, channel_id)
    channel_dir = _channel_config_dir_or_404(channel)
    if payload.config.version != CONFIG_VERSION:
        raise HTTPException(status_code=400, detail=Message("admin.unsupported_configuration_version"))

    franchise_name = payload.config.name.strip()
    if not franchise_name:
        raise HTTPException(status_code=400, detail=Message("admin.franchise_name_is_required"))
    payload.config.name = franchise_name

    franchise_dir = _relative_config_target(channel_dir, payload.relative_dir, "franchise")
    save_franchise_config(franchise_dir, payload.config)

    # Keep the searchable index/presentation in sync immediately; the YAML remains
    # the source of truth and a future scan will derive the same value again.
    clean_relative = payload.relative_dir.strip().replace("\\", "/").rstrip("/")
    prefix = f"{channel.folder_name or channel.name}/{clean_relative}/"
    movies = session.exec(
        select(MediaItem).where(
            MediaItem.channel_id == channel.id,
            MediaItem.media_type == "movie",
        )
    ).all()
    changed = False
    for movie in movies:
        if movie.relative_path.startswith(prefix) and movie.franchise != franchise_name:
            movie.franchise = franchise_name
            session.add(movie)
            changed = True
    if changed:
        session.commit()

    bump_library_revision(session)
    session.commit()

    await channel_engine.refresh_channel_schedule(session, channel_id)
    return _portable_channel_configuration(session, channel)


@router.patch(
    "/channels/{channel_id}/settings",
    response_model=ChannelRead,
    summary="Update Channel Settings",
)
async def update_channel_settings(
    channel_id: int,
    settings: ChannelSettingsUpdate,
    session: Session = Depends(get_session),
) -> ChannelRead:
    """Update the channel broadcast schedule."""
    channel = session.get(Channel, channel_id)
    if not channel:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=Message("admin.channel_not_found"),
        )

    channel_dir = get_channel_dir(channel.folder_name, channel.name)
    if (channel_dir / CHANNEL_CONFIG_FILENAME).exists():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                Message("admin.this_channel_uses_portable_configuration_update_it")
            ),
        )

    channel.batch_size = settings.batch_size
    channel.start_mode = settings.start_mode
    channel.loop = settings.loop

    session.add(channel)
    bump_library_revision(session)
    session.commit()
    session.refresh(channel)

    # The engine keeps the next episode pre-scheduled in memory. Recalculate
    # it immediately so a batch_size/loop/start_mode change takes effect
    # on the very next transition instead of one episode later.
    await channel_engine.refresh_channel_schedule(session, channel_id)

    return ChannelRead.model_validate(channel)
