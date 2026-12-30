"""Read-only, revision-consistent projections for the admin library."""
from sqlalchemy import case, or_
from sqlmodel import Session, func, select

from app.models.channel import Channel
from app.models.media import MediaItem


def _lower(value):
    return value.lower() if value is not None else None


def _filters(session: Session, q: str):
    term = q.strip().lower()
    if not term:
        return ()
    # SQLite lower() is ASCII-only. Match Python's old substring semantics,
    # including literal percent signs and underscores.
    conn = session.connection()
    if not conn.info.get("simplitv_lower"):
        conn.connection.driver_connection.create_function("simplitv_lower", 1, _lower, deterministic=True)
        conn.info["simplitv_lower"] = True
    return (or_(*(
        func.instr(func.simplitv_lower(column), term) > 0
        for column in (MediaItem.media_title, MediaItem.franchise, MediaItem.episode_title)
    )),)


def library_items(session: Session, q: str):
    return select(MediaItem).where(*_filters(session, q)).order_by(
        MediaItem.media_title, MediaItem.season_number, MediaItem.episode_number, MediaItem.id,
    )


def library_totals(session: Session, q: str):
    movie = MediaItem.media_type == "movie"
    rows = session.exec(
        select(
            MediaItem.channel_id, Channel.name,
            func.count(MediaItem.id).label("files"),
            func.count(case((movie, 1))).label("movies"),
            func.count(func.distinct(case((~movie, MediaItem.media_title)))).label("series"),
            func.count(func.distinct(case((movie, func.nullif(MediaItem.franchise, ""))))).label("franchises"),
            func.sum(MediaItem.duration).label("duration"),
            func.sum(MediaItem.file_size).label("size"),
        )
        .outerjoin(Channel, Channel.id == MediaItem.channel_id)
        .where(*_filters(session, q))
        .group_by(MediaItem.channel_id)
        .order_by(Channel.display_order, MediaItem.channel_id)
    )
    channels = [dict(row._mapping) for row in rows]
    totals = {key: sum(row[key] for row in channels)
              for key in ("files", "movies", "series", "franchises", "duration", "size")}
    totals["episodes"] = totals["files"] - totals["movies"]
    return totals, channels
