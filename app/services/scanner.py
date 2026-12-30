import asyncio
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Tuple

from sqlalchemy.engine import Engine
from sqlmodel import Session, func, select

from app.core.config import settings
from app.models.access import GroupChannelAccess
from app.models.media import LibraryRevision, MediaIdentityCounter, MediaItem, ScanResult
from app.models.channel import Channel, ChannelIdentityCounter, ChannelState
from app.models.preferences import UserBlockedChannel
from app.services.media_config import (
    ensure_franchise_config,
    ensure_series_config,
    load_channel_config,
    load_franchise_config,
    load_series_config,
    save_channel_config,
)
from app.services.media_defaults import MediaDefaults, read_media_defaults
from app.services.metadata import extract_metadata

logger = logging.getLogger(__name__)
library_sync_lock = asyncio.Lock()

# Regex patterns for season and episode parsing
SEASON_DIR_PATTERN = re.compile(r"(?i)^(?:season|temporada|s)[\s._-]*(\d{1,3})$")
SXXEXX_PATTERN = re.compile(r"(?i)[sS](\d{1,3})[eE](\d{1,4})")
EP_PATTERN = re.compile(r"(?i)(?:ep(?:isode)?|e)[\s._-]*(\d{1,4})")
BRACKET_EP_PATTERN = re.compile(r"\[(\d{1,4})\]")
NUMERIC_EP_PATTERN = re.compile(r"(?:^|[-_\s]+)(\d{1,4})(?:[-_\s\.]|$)")


@dataclass(frozen=True)
class ParsedMedia:
    channel_folder: str
    channel_name: str
    media_type: str
    title: str
    season_number: int = 0
    episode_number: int = 0
    episode_title: Optional[str] = None
    franchise: Optional[str] = None
    series_dir: Optional[Path] = None
    franchise_dir: Optional[Path] = None


def _parse_episode_stem(filename_stem: str, season_number: int = 1) -> tuple[int, int, Optional[str]]:
    episode_number = 0
    episode_title: Optional[str] = None

    s_match = SXXEXX_PATTERN.search(filename_stem)
    if s_match:
        season_number = int(s_match.group(1))
        episode_number = int(s_match.group(2))
        after = filename_stem[s_match.end():].strip(" -_.")
        if after:
            episode_title = after
    else:
        ep_match = EP_PATTERN.search(filename_stem)
        bracket_match = BRACKET_EP_PATTERN.search(filename_stem)
        num_match = NUMERIC_EP_PATTERN.search(filename_stem)
        if ep_match:
            episode_number = int(ep_match.group(1))
            after = filename_stem[ep_match.end():].strip(" -_.")
            if after:
                episode_title = after
        elif bracket_match:
            episode_number = int(bracket_match.group(1))
            after = filename_stem[bracket_match.end():].strip(" -_.")
            if after:
                episode_title = after
        elif num_match:
            episode_number = int(num_match.group(1))

    if episode_title and episode_title.isdigit():
        episode_title = None

    return season_number, episode_number, episode_title


def parse_media_filename(file_path: Path, root_dir: Path) -> Tuple[str, str, int, int, Optional[str]]:
    """Backwards-compatible parser for the legacy series hierarchy.

    This public helper retains its original five-value return contract because it
    is useful to callers/tests. The scanner itself uses :func:`parse_media_path`,
    which understands the new Series/Movies hierarchy.
    """
    try:
        rel_path = file_path.relative_to(root_dir)
        parts = rel_path.parts
    except ValueError:
        parts = file_path.parts

    filename_stem = file_path.stem
    channel_name = "Default"
    show_name = "Uncategorized"
    season_number = 1

    if len(parts) >= 4:
        channel_name = parts[0]
        show_name = parts[1]
        season_match = SEASON_DIR_PATTERN.search(parts[2])
        if season_match:
            season_number = int(season_match.group(1))
    elif len(parts) == 3:
        channel_name = parts[0]
        show_name = parts[1]
    elif len(parts) == 2:
        show_name = parts[0]
    elif " - " in filename_stem:
        show_name = filename_stem.split(" - ")[0].strip()

    season_number, episode_number, episode_title = _parse_episode_stem(
        filename_stem,
        season_number,
    )
    return channel_name, show_name, season_number, episode_number, episode_title


def _canonical_folder_name(path: Path) -> str:
    return path.name.casefold()


_TEMPORARY_SUFFIXES = (
    ".extracting", ".optimizing", ".converting",
    ".part", ".partial", ".crdownload", ".download",
)


def _is_temporary_name(name: str) -> bool:
    return name.casefold().endswith(_TEMPORARY_SUFFIXES)


def _prepare_channel_directory(channel_dir: Path, defaults: MediaDefaults) -> str:
    """Prepare the canonical channel scaffold without activating an empty channel."""
    config = load_channel_config(channel_dir, defaults.get("channel"))
    existing_dirs = [p for p in channel_dir.iterdir() if p.is_dir()]

    # Reuse case-insensitive user-created folders instead of creating both
    # ``series`` and ``Series`` on case-sensitive filesystems.
    series_root = next(
        (p for p in existing_dirs if _canonical_folder_name(p) == "series"),
        None,
    )
    if series_root is None:
        series_root = channel_dir / "Series"
        series_root.mkdir(exist_ok=True)

    movies_root = next(
        (p for p in existing_dirs if _canonical_folder_name(p) == "movies"),
        None,
    )
    if movies_root is None:
        movies_root = channel_dir / "Movies"
        movies_root.mkdir(exist_ok=True)

    # Canonical Series children are always series, even while empty.
    if series_root.exists():
        for series_dir in series_root.iterdir():
            if not _is_temporary_name(series_dir.name) and series_dir.is_dir():
                ensure_series_config(series_dir, defaults.get("series"))

    # Canonical Movies children are franchises. Loose movie files need no config.
    if movies_root.exists():
        for franchise_dir in movies_root.iterdir():
            if not _is_temporary_name(franchise_dir.name) and franchise_dir.is_dir():
                ensure_franchise_config(franchise_dir, defaults.get("franchise"))

    return config.name.strip() or channel_dir.name


def _get_or_create_channel(session: Session, channel_folder: str, channel_name: str) -> Channel:
    channel = session.exec(
        select(Channel).where(Channel.folder_name == channel_folder)
    ).first()

    if channel is None:
        name_conflict = next(
            (
                candidate
                for candidate in session.exec(select(Channel)).all()
                if candidate.name.casefold() == channel_name.casefold()
            ),
            None,
        )
        if name_conflict is not None:
            raise ValueError(
                f"The channel name '{channel_name}' in channel.yaml is already used by folder '{name_conflict.folder_name}'."
            )
        next_display_order = max(
            (candidate.display_order for candidate in session.exec(select(Channel)).all()),
            default=0,
        ) + 1
        channel = Channel(
            id=_allocate_channel_id(session),
            name=channel_name,
            folder_name=channel_folder,
            display_order=next_display_order,
        )
        session.add(channel)
        session.flush()
        return channel

    changed = False
    if channel.folder_name != channel_folder:
        channel.folder_name = channel_folder
        changed = True

    if channel.name != channel_name:
        name_conflict = next(
            (
                candidate
                for candidate in session.exec(select(Channel)).all()
                if candidate.id != channel.id
                and candidate.name.casefold() == channel_name.casefold()
            ),
            None,
        )
        if name_conflict:
            raise ValueError(
                f"The channel name '{channel_name}' in channel.yaml is already used by folder '{name_conflict.folder_name}'."
            )
        channel.name = channel_name
        changed = True

    if changed:
        session.add(channel)
        session.flush()
    return channel


def _ensure_channel_identity_counter(session: Session) -> ChannelIdentityCounter:
    counter = session.get(ChannelIdentityCounter, 1)
    highest_existing = session.exec(select(func.max(Channel.id))).one() or 0
    required_next = highest_existing + 1
    if counter is None:
        counter = ChannelIdentityCounter(id=1, next_id=required_next)
        session.add(counter)
        session.flush()
    elif counter.next_id < required_next:
        counter.next_id = required_next
        session.add(counter)
        session.flush()
    return counter


def _allocate_channel_id(session: Session) -> int:
    counter = _ensure_channel_identity_counter(session)
    allocated = counter.next_id
    counter.next_id += 1
    session.add(counter)
    session.flush()
    return allocated


def _ensure_media_identity_counter(session: Session) -> MediaIdentityCounter:
    counter = session.get(MediaIdentityCounter, 1)
    highest_existing = session.exec(select(func.max(MediaItem.id))).one() or 0
    required_next = highest_existing + 1
    if counter is None:
        counter = MediaIdentityCounter(id=1, next_id=required_next)
        session.add(counter)
        session.flush()
    elif counter.next_id < required_next:
        counter.next_id = required_next
        session.add(counter)
        session.flush()
    return counter


def _allocate_media_id(session: Session) -> int:
    counter = _ensure_media_identity_counter(session)
    allocated = counter.next_id
    counter.next_id += 1
    session.add(counter)
    session.flush()
    return allocated


def parse_media_path(
    file_path: Path, root_dir: Path, *, defaults: MediaDefaults | None = None,
    folder_names: dict[Path, str] | None = None,
) -> Optional[ParsedMedia]:
    """Parse only the canonical SimpliTV media hierarchy.

    Canonical:
        Channel/Series/Show/Season/MediaItem.ext
        Channel/Movies/Movie.ext
        Channel/Movies/Franchise/Movie.ext

    A series may place episodes directly in its directory when it has no
    seasons. Arbitrary nesting and the former Channel/Show hierarchy are not
    accepted.
    """
    try:
        rel = file_path.relative_to(root_dir)
    except ValueError:
        return None

    parts = rel.parts
    if len(parts) < 2:
        return None

    if any(_is_temporary_name(part) for part in parts[:-1]) or _is_temporary_media_file(file_path):
        return None

    channel_dir = root_dir / parts[0]
    if not channel_dir.is_dir():
        return None

    defaults = defaults or {}
    if folder_names is None:
        folder_names = {}

    def folder_name(directory: Path, load_config, kind: str) -> str:
        if directory not in folder_names:
            config = load_config(directory, defaults.get(kind))
            folder_names[directory] = config.name.strip() or directory.name
        return folder_names[directory]

    channel_folder = channel_dir.name
    channel_name = folder_name(channel_dir, load_channel_config, "channel")
    category = parts[1].casefold()

    if category == "movies":
        # Channel/Movies/file.ext
        if len(parts) == 3:
            return ParsedMedia(
                channel_folder=channel_folder,
                channel_name=channel_name,
                media_type="movie",
                title=file_path.stem,
            )

        # Channel/Movies/Franchise/file.ext
        if len(parts) == 4:
            franchise_dir = root_dir / parts[0] / parts[1] / parts[2]
            franchise_name = folder_name(franchise_dir, load_franchise_config, "franchise")
            return ParsedMedia(
                channel_folder=channel_folder,
                channel_name=channel_name,
                media_type="movie",
                title=file_path.stem,
                franchise=franchise_name,
                franchise_dir=franchise_dir,
            )
        return None

    if category == "series":
        if len(parts) not in {4, 5}:
            return None
        series_dir = root_dir / parts[0] / parts[1] / parts[2]
        show_name = folder_name(series_dir, load_series_config, "series")

        if len(parts) == 4:
            # The physical hierarchy is authoritative: S01E01 directly in the
            # series directory is still an episode of a seasonless series.
            _, ep_num, ep_title = _parse_episode_stem(file_path.stem, 0)
            season_number = 0
        else:
            season_match = SEASON_DIR_PATTERN.search(parts[3])
            if not season_match:
                return None
            folder_season = int(season_match.group(1))
            _, ep_num, ep_title = _parse_episode_stem(file_path.stem, folder_season)
            # The season directory wins over a conflicting filename.
            season_number = folder_season
        return ParsedMedia(
            channel_folder=channel_folder,
            channel_name=channel_name,
            media_type="episode",
            title=show_name,
            season_number=season_number,
            episode_number=ep_num,
            episode_title=ep_title,
            series_dir=series_dir,
        )

    return None


def _is_temporary_media_file(path: Path) -> bool:
    stem = path.stem.casefold()
    return (
        _is_temporary_name(path.name)
        or _is_temporary_name(stem)
        or ".optimizing" in stem
        or ".converting" in stem
    )


def _valid_media_file(path: Path) -> bool:
    return (
        path.is_file()
        and not _is_temporary_media_file(path)
        and path.suffix.lower() in settings.SUPPORTED_EXTENSIONS
    )


def _sequential_episode_number(file_path: Path) -> int:
    siblings = sorted(
        f for f in file_path.parent.iterdir()
        if _valid_media_file(f)
    )
    try:
        return siblings.index(file_path) + 1
    except ValueError:
        return 1


def bump_library_revision(session: Session) -> int:
    """Increment the durable catalog revision in the caller's transaction."""
    row = session.get(LibraryRevision, 1)
    if row is None:
        row = LibraryRevision(id=1, revision=1)
    else:
        row.revision += 1
        row.updated_at = datetime.now(timezone.utc)
    session.add(row)
    session.flush()
    return row.revision


def get_library_revision(session: Session) -> int:
    row = session.get(LibraryRevision, 1)
    return int(row.revision) if row else 0


def _replace_prefix(value: str, old_prefix: str, new_prefix: str) -> str:
    normalized = value.strip().replace("\\", "/")
    if normalized == old_prefix:
        return new_prefix
    marker = f"{old_prefix}/"
    if normalized.startswith(marker):
        return f"{new_prefix}/{normalized[len(marker):]}"
    return normalized


def remap_channel_config_paths(channel_dir: Path, old_prefix: str, new_prefix: str) -> bool:
    """Atomically remap every channel-relative selector reference after a move."""
    config = load_channel_config(channel_dir)
    changed = False

    def remap_list(values: list[str]) -> list[str]:
        nonlocal changed
        result = [_replace_prefix(value, old_prefix, new_prefix) for value in values]
        if result != values:
            changed = True
        return list(dict.fromkeys(result))

    for slot in config.schedule.slots:
        slot.programming.series.items = remap_list(slot.programming.series.items)
        slot.programming.movies.franchises = remap_list(slot.programming.movies.franchises)
        slot.programming.movies.movies = remap_list(slot.programming.movies.movies)

    remapped_weights: dict[str, int] = {}
    for path, weight in config.loose_movie_weights.items():
        remapped = _replace_prefix(path, old_prefix, new_prefix)
        changed = changed or remapped != path
        remapped_weights[remapped] = weight
    config.loose_movie_weights = remapped_weights

    if changed:
        save_channel_config(channel_dir, config)
    return changed


def prune_missing_channel_config_references(channel_dir: Path) -> bool:
    """Remove selector paths only when their physical file/folder is gone.

    Empty series and franchise folders deliberately remain valid dormant
    references, as requested.  A missing target is removed and an emptied
    only/except rule becomes ``all`` so the YAML remains valid.
    """
    config = load_channel_config(channel_dir)
    changed = False

    def valid_reference(value: str, kind: str) -> bool:
        relative = Path(value)
        parts = relative.parts
        if relative.is_absolute() or ".." in parts or len(parts) != 2:
            return False
        if kind == "series":
            expected_category, expected_directory = "series", True
        elif kind == "franchise":
            expected_category, expected_directory = "movies", True
        else:
            expected_category, expected_directory = "movies", False
        if parts[0].casefold() != expected_category:
            return False
        target = channel_dir / relative
        if expected_directory:
            return target.is_dir()
        return _valid_media_file(target)

    def keep_existing(values: list[str], kind: str) -> list[str]:
        nonlocal changed
        kept = [value for value in values if valid_reference(value, kind)]
        if kept != values:
            changed = True
        return kept

    for slot in config.schedule.slots:
        series = slot.programming.series
        series.items = keep_existing(series.items, "series")
        if series.mode in {"only", "except"} and not series.items:
            series.mode = "all"
            changed = True

        movies = slot.programming.movies
        movies.franchises = keep_existing(movies.franchises, "franchise")
        movies.movies = keep_existing(movies.movies, "movie")
        if movies.mode in {"only", "except"} and not movies.franchises and not movies.movies:
            movies.mode = "all"
            changed = True

    weights = {
        path: weight
        for path, weight in config.loose_movie_weights.items()
        if valid_reference(path, "movie")
    }
    if weights != config.loose_movie_weights:
        config.loose_movie_weights = weights
        changed = True

    if changed:
        save_channel_config(channel_dir, config)
    return changed


def compact_channel_display_order(session: Session) -> None:
    """Keep presentation positions contiguous without touching durable IDs."""
    channels = session.exec(select(Channel).order_by(Channel.display_order, Channel.id)).all()
    changed = False
    for position, channel in enumerate(channels, start=1):
        if channel.display_order != position:
            channel.display_order = position
            session.add(channel)
            changed = True
    if changed:
        session.flush()


def _delete_channel_relations(session: Session, channel_id: int) -> None:
    state = session.get(ChannelState, channel_id)
    if state is not None:
        session.delete(state)
    for model in (UserBlockedChannel, GroupChannelAccess):
        rows = session.exec(select(model).where(model.channel_id == channel_id)).all()
        for row in rows:
            session.delete(row)


def _prepare_removed_media(session: Session, items: list[MediaItem]) -> set[int]:
    """Remove persisted playback states that point at rows about to disappear."""
    removed_ids = {item.id for item in items if item.id is not None}
    affected_channels = {item.channel_id for item in items if item.channel_id is not None}
    if not removed_ids:
        return affected_channels
    for state in session.exec(select(ChannelState)).all():
        if state.current_episode_id in removed_ids:
            session.delete(state)
        elif state.next_episode_id in removed_ids:
            state.next_episode_id = None
            state.updated_at = datetime.now(timezone.utc)
            session.add(state)
    return affected_channels


async def move_indexed_path(
    session: Session,
    source: Path,
    destination: Path,
    media_dir: Optional[Path] = None,
) -> bool:
    """Preserve DB identities for an unambiguous move within one channel/type."""
    async with library_sync_lock:
        root = (media_dir or settings.resolved_media_dir).resolve()
        try:
            source_rel = source.absolute().relative_to(root).as_posix()
            destination_rel = destination.absolute().relative_to(root).as_posix()
        except ValueError:
            return False

        source_parts = Path(source_rel).parts
        destination_parts = Path(destination_rel).parts
        if not source_parts or not destination_parts:
            return False

        if any(_is_temporary_name(part) for part in destination_parts) or (
            destination.is_file() and _is_temporary_media_file(destination)
        ):
            return False

        channel_move = len(source_parts) == 1 and len(destination_parts) == 1
        same_channel_type = (
            source_parts[0] == destination_parts[0]
            and len(source_parts) >= 2
            and len(destination_parts) >= 2
            and source_parts[1].casefold() == destination_parts[1].casefold()
            and source_parts[1].casefold() in {"series", "movies"}
        )
        if not channel_move and not same_channel_type:
            return False

        rows = [
            item for item in session.exec(select(MediaItem)).all()
            if item.relative_path == source_rel or item.relative_path.startswith(f"{source_rel}/")
        ]

        channel: Optional[Channel] = None
        if channel_move:
            channel = session.exec(
                select(Channel).where(Channel.folder_name == source_parts[0])
            ).first()
            if channel is not None:
                conflict = session.exec(
                    select(Channel).where(
                        Channel.folder_name == destination_parts[0],
                        Channel.id != channel.id,
                    )
                ).first()
                if conflict is not None:
                    return False
                channel.folder_name = destination_parts[0]
                session.add(channel)

        if same_channel_type:
            channel = session.exec(
                select(Channel).where(Channel.folder_name == destination_parts[0])
            ).first()

        if not rows and channel is None:
            return False

        moving_ids = {item.id for item in rows}
        defaults = read_media_defaults(session)
        planned: list[tuple[MediaItem, Path, str, ParsedMedia]] = []
        for item in rows:
            suffix = item.relative_path[len(source_rel):].lstrip("/")
            new_rel = destination_rel if not suffix else f"{destination_rel}/{suffix}"
            new_path = root / new_rel
            if not new_path.is_file():
                return False
            parsed = parse_media_path(new_path, root, defaults=defaults)
            if parsed is None:
                return False
            conflict = session.exec(
                select(MediaItem).where(MediaItem.relative_path == new_rel)
            ).first()
            if conflict is not None and conflict.id not in moving_ids:
                return False
            planned.append((item, new_path, new_rel, parsed))

        for item, new_path, new_rel, parsed in planned:
            stat = new_path.stat()
            item.relative_path = new_rel
            item.file_path = str(new_path.resolve())
            item.file_size = stat.st_size
            item.file_mtime_ns = stat.st_mtime_ns
            item.media_title = parsed.title
            item.season_number = parsed.season_number
            item.episode_number = parsed.episode_number or _sequential_episode_number(new_path)
            item.episode_title = parsed.episode_title
            item.media_type = parsed.media_type
            item.franchise = parsed.franchise
            item.updated_at = datetime.now(timezone.utc)
            session.add(item)

        config_remapped = False
        if same_channel_type:
            channel_dir = root / destination_parts[0]
            old_inside = Path(*source_parts[1:]).as_posix()
            new_inside = Path(*destination_parts[1:]).as_posix()
            config_remapped = remap_channel_config_paths(
                channel_dir, old_inside, new_inside
            )

        if not planned and not channel_move and not config_remapped:
            return False

        bump_library_revision(session)
        session.commit()
        logger.info("Preserved indexed identities for move: %s -> %s", source_rel, destination_rel)
        return True


async def _upsert_episode_file_unlocked(
    session: Session,
    file_path: Path,
    media_dir: Optional[Path] = None,
) -> Optional[MediaItem]:
    """Idempotently index one episode or movie from the filesystem."""
    target_dir = (media_dir or settings.resolved_media_dir).resolve()
    resolved_path = file_path.resolve()

    if not _valid_media_file(resolved_path):
        return None

    try:
        rel_path = resolved_path.relative_to(target_dir).as_posix()
    except ValueError:
        return None

    defaults = read_media_defaults(session)
    parsed = parse_media_path(resolved_path, target_dir, defaults=defaults)
    if parsed is None:
        logger.warning("Ignoring media outside supported hierarchy: %s", rel_path)
        return None

    channel_dir = target_dir / parsed.channel_folder
    _prepare_channel_directory(channel_dir, defaults)
    channel = _get_or_create_channel(session, parsed.channel_folder, parsed.channel_name)

    ep_num = parsed.episode_number
    if parsed.media_type == "episode" and ep_num == 0:
        ep_num = _sequential_episode_number(resolved_path)

    file_stat = resolved_path.stat()
    file_size = file_stat.st_size
    file_mtime_ns = file_stat.st_mtime_ns
    existing = session.exec(
        select(MediaItem).where(MediaItem.relative_path == rel_path)
    ).first()

    if existing is None:
        meta = await extract_metadata(resolved_path)
        item = MediaItem(
            id=_allocate_media_id(session),
            channel_id=channel.id,
            media_title=parsed.title,
            season_number=parsed.season_number,
            episode_number=ep_num,
            episode_title=parsed.episode_title,
            media_type=parsed.media_type,
            franchise=parsed.franchise,
            relative_path=rel_path,
            file_path=str(resolved_path),
            file_size=file_size,
            file_mtime_ns=file_mtime_ns,
            duration=meta["duration"],
            mime_type=meta["mime_type"],
            video_codec=meta["video_codec"],
            audio_codec=meta["audio_codec"],
            play_count=0,
            last_played_at=None,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
        session.add(item)
        bump_library_revision(session)
        session.commit()
        session.refresh(item)
        logger.info("Dynamically indexed %s: %s", parsed.media_type, rel_path)
        return item

    changed = False
    if existing.file_size != file_size or existing.file_mtime_ns != file_mtime_ns:
        meta = await extract_metadata(resolved_path)
        existing.file_size = file_size
        existing.file_mtime_ns = file_mtime_ns
        existing.duration = meta["duration"]
        existing.mime_type = meta["mime_type"]
        existing.video_codec = meta["video_codec"]
        existing.audio_codec = meta["audio_codec"]
        changed = True

    desired = {
        "channel_id": channel.id,
        "media_title": parsed.title,
        "season_number": parsed.season_number,
        "episode_number": ep_num,
        "episode_title": parsed.episode_title,
        "media_type": parsed.media_type,
        "franchise": parsed.franchise,
        "file_path": str(resolved_path),
    }
    for field, value in desired.items():
        if getattr(existing, field) != value:
            setattr(existing, field, value)
            changed = True

    if changed:
        existing.updated_at = datetime.now(timezone.utc)
        session.add(existing)
        bump_library_revision(session)
        session.commit()
        session.refresh(existing)
        logger.info("Dynamically updated %s: %s", parsed.media_type, rel_path)

    return existing


async def upsert_episode_file(
    session: Session,
    file_path: Path,
    media_dir: Optional[Path] = None,
) -> Optional[MediaItem]:
    async with library_sync_lock:
        return await _upsert_episode_file_unlocked(session, file_path, media_dir)


def remove_episode_by_path(
    session: Session,
    file_path: Path,
    media_dir: Optional[Path] = None,
) -> bool:
    """Remove an indexed media row when its file has been deleted."""
    target_dir = (media_dir or settings.resolved_media_dir).resolve()
    try:
        rel_path = file_path.resolve().relative_to(target_dir).as_posix()
    except Exception:
        rel_path = str(file_path)

    stmt = select(MediaItem).where(
        (MediaItem.relative_path == rel_path) | (MediaItem.file_path == str(file_path.resolve()))
    )
    existing = session.exec(stmt).first()
    if existing:
        channel_id = existing.channel_id
        _prepare_removed_media(session, [existing])
        session.delete(existing)
        session.flush()
        if channel_id is not None:
            remaining = session.exec(
                select(MediaItem.id).where(MediaItem.channel_id == channel_id).limit(1)
            ).first()
            if remaining is None:
                channel = session.get(Channel, channel_id)
                _delete_channel_relations(session, channel_id)
                if channel is not None:
                    session.delete(channel)
        compact_channel_display_order(session)
        bump_library_revision(session)
        session.commit()
        logger.info("Removed deleted media from index: %s", rel_path)
        return True
    return False


async def remove_episode_by_path_locked(
    session: Session,
    file_path: Path,
    media_dir: Optional[Path] = None,
) -> bool:
    """Serialized watcher-facing variant of :func:`remove_episode_by_path`."""
    async with library_sync_lock:
        try:
            return remove_episode_by_path(session, file_path, media_dir)
        except Exception:
            session.rollback()
            raise


async def _scan_library_unlocked(session: Session, media_dir: Optional[Path] = None) -> ScanResult:
    """Build a complete canonical snapshot and reconcile it atomically."""
    start_time = time.time()
    target_dir = (media_dir or settings.resolved_media_dir).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)

    scanned_count = 0
    added_count = 0
    updated_count = 0
    deleted_count = 0
    channels_added = 0
    channels_deleted = 0
    defaults = read_media_defaults(session)
    _ensure_channel_identity_counter(session)
    media_identity = _ensure_media_identity_counter(session)

    # Every top-level directory is a prepared channel candidate. It receives the
    # portable scaffold immediately but is activated in SQLite only after at
    # least one canonical media file is found.
    folder_names: dict[Path, str] = {}
    for channel_dir in sorted(
        p for p in target_dir.iterdir() if not _is_temporary_name(p.name) and p.is_dir()
    ):
        folder_names[channel_dir] = _prepare_channel_directory(channel_dir, defaults)

    media_files: list[Path] = []
    walk_errors: list[OSError] = []
    for root, directories, files in os.walk(target_dir, onerror=walk_errors.append):
        directories[:] = [name for name in directories if not _is_temporary_name(name)]
        for file_name in sorted(files):
            file_path = Path(root) / file_name
            if _valid_media_file(file_path):
                media_files.append(file_path)

    if walk_errors:
        detail = "; ".join(str(error) for error in walk_errors[:3])
        raise OSError(f"Library scan was incomplete; refusing destructive reconciliation: {detail}")

    parsed_files: list[tuple[Path, str, ParsedMedia]] = []
    active_channel_folders: set[str] = set()
    for file_path in media_files:
        try:
            rel_path = file_path.relative_to(target_dir).as_posix()
        except ValueError:
            continue
        parsed = parse_media_path(file_path, target_dir, defaults=defaults, folder_names=folder_names)
        if parsed is None:
            logger.warning("Ignoring media outside the canonical hierarchy: %s", rel_path)
            continue
        parsed_files.append((file_path, rel_path, parsed))
        active_channel_folders.add(parsed.channel_folder)

    # channel.yaml is authoritative, so two active folders cannot safely claim
    # the same visible name. Abort before deleting or rewriting any DB rows.
    active_names: dict[str, str] = {}
    for _, _, parsed in parsed_files:
        normalized_name = parsed.channel_name.casefold()
        previous_folder = active_names.get(normalized_name)
        if previous_folder is not None and previous_folder != parsed.channel_folder:
            raise ValueError(
                f"Folders '{previous_folder}' and '{parsed.channel_folder}' both define channel name '{parsed.channel_name}'."
            )
        active_names[normalized_name] = parsed.channel_folder

    indexed_channels = session.exec(select(Channel)).all()
    initial_channel_ids = {channel.id for channel in indexed_channels}

    # Remove channels which are no longer active before creating replacements.
    # This also releases unique display names for a newly created channel. A
    # paired live rename is remapped by move_indexed_path before this scan.
    for channel in indexed_channels:
        folder = channel.folder_name or channel.name
        if folder in active_channel_folders:
            continue
        old_items = session.exec(
            select(MediaItem).where(MediaItem.channel_id == channel.id)
        ).all()
        _prepare_removed_media(session, list(old_items))
        for item in old_items:
            session.delete(item)
            deleted_count += 1
        _delete_channel_relations(session, channel.id)
        session.delete(channel)
        channels_deleted += 1
    session.flush()

    # Avoid hydrating ORM objects for every unchanged file on each audit.
    indexed = select(
        MediaItem.id, MediaItem.relative_path, MediaItem.file_size, MediaItem.file_mtime_ns,
        MediaItem.channel_id, MediaItem.media_title, MediaItem.season_number,
        MediaItem.episode_number, MediaItem.episode_title, MediaItem.media_type,
        MediaItem.franchise, MediaItem.file_path,
    )
    unmatched_media = {row.relative_path: row for row in session.exec(indexed)}
    sibling_numbers: dict[Path, dict[Path, int]] = {}
    active_channels: dict[str, Channel] = {}
    for file_path, rel_path, parsed in parsed_files:
        scanned_count += 1
        file_stat = file_path.stat()
        file_size = file_stat.st_size
        file_mtime_ns = file_stat.st_mtime_ns
        existing = unmatched_media.pop(rel_path, None)

        channel = active_channels.get(parsed.channel_folder)
        if channel is None:
            channel = _get_or_create_channel(session, parsed.channel_folder, parsed.channel_name)
            active_channels[parsed.channel_folder] = channel
            if channel.id not in initial_channel_ids:
                channels_added += 1
        ep_num = parsed.episode_number
        if parsed.media_type == "episode" and ep_num == 0:
            if file_path.parent not in sibling_numbers:
                siblings = sorted(p for p in file_path.parent.iterdir() if _valid_media_file(p))
                sibling_numbers[file_path.parent] = {p: n for n, p in enumerate(siblings, 1)}
            ep_num = sibling_numbers[file_path.parent].get(file_path, 1)

        if existing is None:
            meta = await extract_metadata(file_path)
            session.add(MediaItem(
                id=media_identity.next_id,
                channel_id=channel.id,
                media_title=parsed.title,
                season_number=parsed.season_number,
                episode_number=ep_num,
                episode_title=parsed.episode_title,
                media_type=parsed.media_type,
                franchise=parsed.franchise,
                relative_path=rel_path,
                file_path=str(file_path.resolve()),
                file_size=file_size,
                file_mtime_ns=file_mtime_ns,
                duration=meta["duration"],
                mime_type=meta["mime_type"],
                video_codec=meta["video_codec"],
                audio_codec=meta["audio_codec"],
                play_count=0,
                last_played_at=None,
                created_at=datetime.now(timezone.utc),
                updated_at=datetime.now(timezone.utc),
            ))
            media_identity.next_id += 1
            added_count += 1
            continue

        desired = {
            "channel_id": channel.id,
            "media_title": parsed.title,
            "season_number": parsed.season_number,
            "episode_number": ep_num,
            "episode_title": parsed.episode_title,
            "media_type": parsed.media_type,
            "franchise": parsed.franchise,
            "file_path": str(file_path.resolve()),
        }
        if existing.file_size != file_size or existing.file_mtime_ns != file_mtime_ns:
            meta = await extract_metadata(file_path)
            desired.update(file_size=file_size, file_mtime_ns=file_mtime_ns,
                           duration=meta["duration"], mime_type=meta["mime_type"],
                           video_codec=meta["video_codec"], audio_codec=meta["audio_codec"])
        if any(getattr(existing, key, None) != value for key, value in desired.items()):
            item = session.get_one(MediaItem, existing.id)
            for field, value in desired.items():
                setattr(item, field, value)
            item.updated_at = datetime.now(timezone.utc)
            updated_count += 1

    remaining_stale = []
    stale_ids = [row.id for row in unmatched_media.values()]
    for start in range(0, len(stale_ids), 500):
        remaining_stale.extend(session.exec(
            select(MediaItem).where(MediaItem.id.in_(stale_ids[start:start + 500]))
        ).all())
    _prepare_removed_media(session, remaining_stale)
    for db_item in remaining_stale:
        session.delete(db_item)
        deleted_count += 1

    session.flush()

    config_pruned = False

    # Defensive second pass for historical orphan channels.
    populated_channel_ids = set(session.exec(select(MediaItem.channel_id).distinct()).all())
    for channel in session.exec(select(Channel)).all():
        if channel.id in populated_channel_ids:
            channel_dir = target_dir / (channel.folder_name or channel.name)
            if channel_dir.is_dir():
                config_pruned = (
                    prune_missing_channel_config_references(channel_dir)
                    or config_pruned
                )
            continue
        _delete_channel_relations(session, channel.id)
        session.delete(channel)
        channels_deleted += 1

    compact_channel_display_order(session)

    changed = bool(
        added_count
        or updated_count
        or deleted_count
        or channels_added
        or channels_deleted
        or config_pruned
    )
    if changed:
        bump_library_revision(session)
    session.commit()

    total_items = session.exec(select(func.count(MediaItem.id))).one()
    elapsed = round(time.time() - start_time, 3)
    logger.info(
        "Library scan complete in %.3fs: %s scanned, %s added, %s updated, %s deleted, "
        "%s channels added, %s channels deleted. Total: %s",
        elapsed,
        scanned_count,
        added_count,
        updated_count,
        deleted_count,
        channels_added,
        channels_deleted,
        total_items,
    )

    return ScanResult(
        scanned_count=scanned_count,
        added_count=added_count,
        updated_count=updated_count,
        deleted_count=deleted_count,
        total_episodes=total_items,
        duration_seconds=elapsed,
        channels_added=channels_added,
        channels_deleted=channels_deleted,
    )


def _scan_in_worker(bind: Engine, media_dir: Optional[Path]) -> ScanResult:
    with Session(bind) as worker:
        return asyncio.run(_scan_library_unlocked(worker, media_dir))


async def scan_library(session: Session, media_dir: Optional[Path] = None) -> ScanResult:
    """Keep the reconciliation lock on the application loop, including during cancellation."""
    bind = session.get_bind()
    # Preserve caller-owned transactions and ORM deletion semantics for callers
    # holding live catalog objects. A private SQLite database is thread-local.
    standalone = (
        isinstance(bind, Engine) and bind.url.database not in (None, "", ":memory:")
        and not (session.new or session.dirty or session.deleted)
        and not any(isinstance(item, (Channel, MediaItem, ChannelState)) for item in session.identity_map.values())
        and not session.in_nested_transaction()
        and (not session.in_transaction() or (
            bind.dialect.name == "sqlite"
            and not session.connection().connection.driver_connection.in_transaction
        ))
    )
    if standalone:
        session.rollback()  # release any read checkout before waiting for the lock
    async with library_sync_lock:
        if standalone:
            task = asyncio.create_task(asyncio.to_thread(_scan_in_worker, bind, media_dir))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                # A thread cannot be stopped by cancelling its awaiter.
                await task
                raise
        try:
            return await _scan_library_unlocked(session, media_dir)
        except Exception:
            session.rollback()
            raise
