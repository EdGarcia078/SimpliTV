"""Installation-wide web appearance and the validated logo it references."""

from app.services.languages import Message
from base64 import b64decode
from binascii import Error as Base64Error
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from threading import Lock
from typing import Annotated, Literal
from weakref import WeakKeyDictionary

from PIL import Image, ImageOps
from pydantic import BaseModel, ConfigDict, Field as InputField, field_validator
from sqlalchemy import Column, LargeBinary
from sqlalchemy.dialects.sqlite import insert
from sqlmodel import Field, Session, SQLModel, select


DEFAULT_LOGO = "/static/icons/favicon.png"
MAX_LOGO_BYTES = 512 * 1024
MAX_APPEARANCE_BODY = 4 * ((MAX_LOGO_BYTES + 2) // 3) + 4096
Color = Annotated[str, InputField(pattern=r"^#[0-9a-fA-F]{6}$")]


def luminance(color: str) -> float:
    channels = [int(color[start:start + 2], 16) / 255 for start in (1, 3, 5)]
    red, green, blue = [
        value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
        for value in channels
    ]
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(first: str, second: str) -> float:
    low, high = sorted((luminance(first), luminance(second)))
    return (high + 0.05) / (low + 0.05)


def readable_text(preferred: str, background: str) -> str:
    if contrast(preferred, background) >= 4.5:
        return preferred
    return max(("#000000", "#ffffff"), key=lambda color: contrast(color, background))


def tint(background: str, color: str, amount: float) -> str:
    channels = (
        round(int(background[i:i + 2], 16) * (1 - amount) + int(color[i:i + 2], 16) * amount)
        for i in (1, 3, 5)
    )
    return "#" + "".join(f"{channel:02x}" for channel in channels)


def semantic_ink(color: str, background: str) -> str:
    endpoint = readable_text(color, background)
    for amount in (0, 0.2, 0.4, 0.6, 0.8):
        candidate = tint(color, endpoint, amount)
        if contrast(candidate, background) >= 4.5:
            return candidate
    return endpoint


@lru_cache(maxsize=8)
def admin_color_roles(appearance: "Appearance") -> dict[str, str]:
    page, panel = appearance.background, appearance.surface
    page_hover = tint(page, readable_text("#f1f2f6", page), 0.08)
    panel_hover = tint(panel, readable_text("#f1f2f6", panel), 0.08)
    selection = tint(page, appearance.accent, 0.12)
    main = "#f1f2f6"
    muted = "#8e99a8"

    def resolve_text(default: str, preferred: str | None, surface: str) -> str:
        if not appearance.auto_text_colors:
            return preferred or default
        return readable_text(default, surface)

    warning_ink = "#ffb84d"
    warning_fill = tint(panel, warning_ink, 0.15)
    values = {
        "--admin-page-hover": page_hover,
        "--admin-page-hover-text": resolve_text(main, appearance.text_main, page_hover),
        "--admin-panel-hover": panel_hover,
        "--admin-selection": selection,
        "--admin-selection-text": resolve_text(main, appearance.text_main, selection),
        "--admin-panel-warning-fill": warning_fill,
        "--admin-panel-warning-ink": semantic_ink(warning_ink, warning_fill),
        "--admin-field-scheme": "light" if contrast("#000000", panel) >= contrast("#ffffff", panel) else "dark",
    }
    for role, surface in (("page", page), ("panel", panel), ("row-hover", panel_hover)):
        # Use a neutral boundary with contrast against the surface surrounding the control.
        values[f"--admin-{role}-edge"] = readable_text("#8e99a8", surface)
        values[f"--admin-{role}-text"] = resolve_text(main, appearance.text_main, surface)
        values[f"--admin-{role}-muted"] = resolve_text(muted, appearance.text_muted, surface)
        if role != "row-hover":
            subtle_accent = tint(surface, appearance.accent, 0.15)
            values[f"--theme-{role}-accent-fill"] = subtle_accent
            values[f"--theme-{role}-accent-ink"] = semantic_ink(appearance.accent, subtle_accent)
            values[f"--theme-{role}-focus"] = (
                appearance.accent if contrast(appearance.accent, surface) >= 3
                else values[f"--admin-{role}-edge"]
            )
            values[f"--theme-{role}-error-edge"] = semantic_ink("#ff4757", surface)
        for state, ink in (("success", "#2ed573"), ("danger", "#ff4757")):
            fill = tint(surface, ink, 0.15)
            values[f"--admin-{role}-{state}-fill"] = fill
            values[f"--admin-{role}-{state}-ink"] = semantic_ink(ink, fill)
            if state == "danger" or role == "page":
                active_fill = tint(surface, ink, 0.27)
                values[f"--admin-{role}-{state}-active-fill"] = active_fill
                values[f"--admin-{role}-{state}-active-ink"] = semantic_ink(ink, active_fill)
    return values


class Appearance(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: Annotated[str, InputField(min_length=1, max_length=48)] = "SimpliTV"
    accent: Color = "#ff4757"
    background: Color = "#08090d"
    surface: Color = "#12141c"
    auto_text_colors: bool = True
    text_main: Color | None = None
    text_muted: Color | None = None

    @field_validator("name", mode="before")
    @classmethod
    def clean_name(cls, name):
        if isinstance(name, str):
            if not name.strip().isprintable():
                raise ValueError(Message("appearance.enter_a_display_name_of_up_to"))
            return name.strip()
        return name

    @field_validator("accent", "background", "surface", "text_main", "text_muted")
    @classmethod
    def normalize_color(cls, color: str | None) -> str | None:
        return color.lower() if color is not None else None

    def css_values(self) -> dict[str, str]:
        def css_rgb(color: str) -> str:
            return ", ".join(str(int(color[start:start + 2], 16)) for start in (1, 3, 5))

        roles = admin_color_roles(self)
        on_accent = "#000000" if contrast(self.accent, "#000000") >= 4.5 else "#ffffff"
        accent_hover = "#ff6b81" if self.accent == "#ff4757" else tint(self.accent, on_accent, 0.12)
        return {
            "--bg-color": self.background,
            "--surface-color": self.surface,
            "--surface-rgb": css_rgb(self.surface),
            "--primary-accent": self.accent,
            "--primary-hover": accent_hover,
            "--accent-rgb": css_rgb(self.accent),
            "--on-accent": on_accent,
            "--on-accent-hover": readable_text(on_accent, accent_hover),
            "--preferred-text-main": roles["--admin-page-text"],
            "--preferred-text-muted": roles["--admin-page-muted"],
            "--surface-text-main": roles["--admin-panel-text"],
            "--surface-text-muted": roles["--admin-panel-muted"],
            **roles,
        }


class AppearanceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    appearance: Appearance
    logo_action: Literal["keep", "remove", "replace"]
    logo: str | None = None


class InstallationAppearance(SQLModel, table=True):
    id: int = Field(default=1, primary_key=True)
    name: str
    accent: str
    background: str
    surface: str
    auto_text_colors: bool = Field(default=True, sa_column_kwargs={"server_default": "1"})
    text_main: str | None = None
    text_muted: str | None = None
    logo_hash: str | None = None
    logo: bytes | None = Field(default=None, sa_column=Column(LargeBinary, nullable=True))


def _read_appearance(session: Session) -> tuple[Appearance, str | None]:
    row = session.exec(select(
        InstallationAppearance.name, InstallationAppearance.accent,
        InstallationAppearance.background, InstallationAppearance.surface,
        InstallationAppearance.auto_text_colors, InstallationAppearance.text_main,
        InstallationAppearance.text_muted,
        InstallationAppearance.logo_hash,
    ).where(InstallationAppearance.id == 1)).first()
    if row is None:
        return Appearance(), None
    return Appearance(
        name=row.name, accent=row.accent, background=row.background, surface=row.surface,
        auto_text_colors=row.auto_text_colors, text_main=row.text_main, text_muted=row.text_muted,
    ), row.logo_hash


# The application publishes appearance from a single process. Keep test and
# installation databases isolated, and release snapshots when engines go away.
_published_appearance = WeakKeyDictionary()
_publication_lock = Lock()
_snapshot_lock = Lock()


def load_appearance(session: Session) -> tuple[Appearance, str | None]:
    bind = session.get_bind()
    with _snapshot_lock:
        snapshot = _published_appearance.get(bind)
    if snapshot is not None:
        return snapshot

    # A cold read must not replace a snapshot published by a concurrent save.
    with _publication_lock, _snapshot_lock:
        snapshot = _published_appearance.get(bind)
        if snapshot is None:
            snapshot = _read_appearance(session)
            _published_appearance[bind] = snapshot
        return snapshot


def logo_url(logo_hash: str | None) -> str:
    return f"/appearance/logo/{logo_hash}.webp" if logo_hash else DEFAULT_LOGO


PWA_ICON_SIZES = {"192": 192, "512": 512, "maskable": 512, "apple": 180}


def pwa_icon_url(digest: str, variant: str) -> str:
    return f"/appearance/icons/v1/{digest}/{variant}.png"


@lru_cache(maxsize=8)
def render_pwa_icon(logo: bytes, variant: str) -> bytes:
    size = PWA_ICON_SIZES[variant]
    # Keep even the corners of square artwork inside the maskable safe circle.
    artwork_size = int(size * (0.55 if variant == "maskable" else 0.86))
    with Image.open(BytesIO(logo)) as source:
        artwork = ImageOps.contain(source.convert("RGBA"), (artwork_size, artwork_size), Image.Resampling.LANCZOS)
        canvas = Image.new("RGBA", (size, size), "#08090d")
        canvas.alpha_composite(artwork, ((size - artwork.width) // 2, (size - artwork.height) // 2))
        output = BytesIO()
        canvas.convert("RGB").save(output, format="PNG")
        return output.getvalue()


def normalize_logo(encoded: str) -> bytes:
    try:
        raw = b64decode(encoded, validate=True)
        if len(raw) > MAX_LOGO_BYTES:
            raise ValueError(Message("admin.the_logo_must_be_512_kb_or"))
    except Base64Error as exc:
        raise ValueError(Message("appearance.the_logo_file_is_invalid")) from exc
    try:
        with Image.open(BytesIO(raw), formats=("PNG", "WEBP", "JPEG")) as source:
            if max(source.size) > 1024 or getattr(source, "is_animated", False):
                raise ValueError(Message("appearance.use_a_still_image_up_to_1024"))
            if source.format == "JPEG":
                ImageOps.exif_transpose(source, in_place=True)
            with source.convert("RGBA") as decoded:
                # Start with a fresh image so the published file carries no upload metadata.
                with Image.new("RGBA", decoded.size) as pixels:
                    pixels.paste(decoded)
                    output = BytesIO()
                    pixels.save(output, format="WEBP", quality=88)
                    return output.getvalue()
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError(Message("appearance.upload_a_valid_png_webp_or_jpg")) from exc


def save_appearance(session: Session, update: AppearanceUpdate) -> None:
    values = update.appearance.model_dump()
    # Older clients may omit the text settings when saving other appearance fields.
    for key in ("auto_text_colors", "text_main", "text_muted"):
        if key not in update.appearance.model_fields_set:
            del values[key]
    if update.logo_action == "replace":
        if not update.logo:
            raise ValueError(Message("appearance.select_an_image_for_the_logo"))
        logo = normalize_logo(update.logo)
        values.update(logo=logo, logo_hash=sha256(logo).hexdigest())
    elif update.logo_action == "remove":
        values.update(logo=None, logo_hash=None)

    statement = insert(InstallationAppearance).values(id=1, **values)
    bind = session.get_bind()
    with _publication_lock:
        session.exec(statement.on_conflict_do_update(index_elements=["id"], set_=values))
        snapshot = _read_appearance(session)
        session.commit()
        with _snapshot_lock:
            _published_appearance[bind] = snapshot
