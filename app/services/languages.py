"""Load data-only language packs and publish the installation language."""

from __future__ import annotations

import json
import logging
import os
import re
import stat
from dataclasses import dataclass
from functools import cached_property
from hashlib import sha256
from pathlib import Path
from threading import Lock
from time import monotonic

from sqlalchemy.dialects.sqlite import insert
from sqlmodel import Session

from app.core.config import settings
from app.models.preferences import InstallationLanguage


DEFAULT_LANGUAGE = "en"
BUILTIN_DIR = Path(__file__).resolve().parents[1] / "locales"
MAX_PACK_BYTES = 512 * 1024
SCAN_INTERVAL_SECONDS = 1
LANGUAGE_CODE = re.compile(r"[a-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,4}", re.ASCII)
MESSAGE_KEY = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*", re.ASCII)
VARIABLE = re.compile(r"\{([a-zA-Z][a-zA-Z_0-9]*)\}", re.ASCII)
PLURAL_FORMS = {"zero", "one", "two", "few", "many", "other"}
logger = logging.getLogger(__name__)


def unique_fields(pairs):
    values = {}
    for key, value in pairs:
        if key in values:
            raise ValueError(f"Duplicate field: {key}")
        values[key] = value
    return values


def checked_text(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 4000:
        raise ValueError("Expected nonempty plain text of at most 4000 characters")
    if any(ord(char) < 32 and char not in "\n\t" or 0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise ValueError("Unsupported control character or Unicode surrogate")
    return value


@dataclass(frozen=True)
class LanguagePack:
    code: str
    name: str
    direction: str
    messages: dict

    def metadata(self):
        return {"code": self.code, "name": self.name, "direction": self.direction}

    @cached_property
    def catalog(self):
        messages = {**registry.builtin["en"].messages, **self.messages}
        body = json_bytes(messages)
        return messages, body, fingerprint(body)


def parse_pack(raw: bytes, code: str, reference: LanguagePack | None = None) -> LanguagePack:
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
    if not isinstance(data, dict) or set(data) != {"version", "code", "name", "direction", "messages"}:
        raise ValueError("Invalid language pack fields")
    if type(data["version"]) is not int or data["version"] != 1:
        raise ValueError("Unsupported language pack version")
    if not LANGUAGE_CODE.fullmatch(code) or data["code"] != code:
        raise ValueError("Language code must match the JSON filename")
    name = checked_text(data["name"])
    if len(name) > 80 or not isinstance(data["direction"], str) or data["direction"] not in ("ltr", "rtl"):
        raise ValueError("Invalid language name or direction")
    if not isinstance(data["messages"], dict):
        raise ValueError("Expected a message object")
    for key, message in data["messages"].items():
        if not MESSAGE_KEY.fullmatch(key):
            raise ValueError(f"Invalid message key: {key}")
        original = reference.messages.get(key) if reference else None
        if reference and original is None:
            raise ValueError(f"Unknown message key: {key}")
        if isinstance(message, dict):
            if "other" not in message or not message.keys() <= PLURAL_FORMS:
                raise ValueError(f"Invalid plural forms for {key}")
            forms = message
        else:
            forms = {"other": message}
        if original is not None and isinstance(original, dict) != isinstance(message, dict):
            raise ValueError(f"Invalid message type for {key}")
        for form, text in forms.items():
            variables = set(VARIABLE.findall(checked_text(text)))
            if original is not None:
                expected = original.get(form, original["other"]) if isinstance(original, dict) else original
                if variables != set(VARIABLE.findall(expected)):
                    raise ValueError(f"Invalid variables for {key}")
    return LanguagePack(code, name, data["direction"], data["messages"])


def pack_identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def read_pack(path: Path, expected):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or pack_identity(info) != expected:
            raise ValueError("Language pack changed while opening")
        raw = handle.read(MAX_PACK_BYTES + 1)
        if len(raw) > MAX_PACK_BYTES or pack_identity(os.fstat(handle.fileno())) != expected:
            raise ValueError("Language pack is too large or changed while reading")
        return raw


class LanguageRegistry:
    def __init__(self):
        english = parse_pack((BUILTIN_DIR / "en.json").read_bytes(), DEFAULT_LANGUAGE)
        spanish = parse_pack((BUILTIN_DIR / "es.json").read_bytes(), "es", english)
        if english.messages.keys() != spanish.messages.keys():
            raise ValueError("Built-in language packs must have the same keys")
        self.builtin = {"en": english, "es": spanish}
        self._lock = Lock()
        self._path = None
        self._next_scan = 0
        self._entries = {}
        self._packs = self.builtin

    def packs(self):
        folder = settings.LANGUAGE_PACK_DIR
        with self._lock:
            now = monotonic()
            if folder != self._path:
                self._path = folder
                self._next_scan = 0
                self._entries = {}
            if now < self._next_scan:
                return self._packs
            self._next_scan = now + SCAN_INTERVAL_SECONDS
            entries = {}
            packs = dict(self.builtin)
            try:
                paths = sorted(folder.glob("*.json"))
            except OSError as exc:
                logger.warning("Could not read language pack directory %s: %s", folder, exc)
                return self._packs
            seen = set(self.builtin)
            for path in paths:
                code = path.stem
                if code.lower() in seen or not LANGUAGE_CODE.fullmatch(code):
                    continue
                try:
                    info = path.lstat()
                    if not stat.S_ISREG(info.st_mode):
                        continue
                except OSError:
                    continue
                identity = pack_identity(info)
                previous_identity, pack = self._entries.get(path, (None, None))
                if identity != previous_identity:
                    try:
                        pack = parse_pack(read_pack(path, identity), code, self.builtin["en"])
                    except (OSError, ValueError, RecursionError) as exc:
                        logger.warning("Ignoring invalid language pack %s: %s", path.name, exc)
                entries[path] = identity, pack
                if pack is not None:
                    seen.add(code.lower())
                    packs[code] = pack
            self._entries = entries
            self._packs = packs
            return packs


registry = LanguageRegistry()


def json_bytes(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def fingerprint(value: bytes) -> str:
    return sha256(value).hexdigest()


@dataclass(frozen=True)
class LanguageSnapshot:
    pack: LanguagePack
    revision: int
    packs: dict[str, LanguagePack]

    def messages(self):
        return self.pack.catalog[0]

    def payload(self):
        fallback_plurals = [
            key for key, message in registry.builtin["en"].messages.items()
            if isinstance(message, dict) and key not in self.pack.messages
        ]
        return {
            **self.pack.metadata(),
            "revision": self.revision,
            "available": [pack.metadata() for pack in self.packs.values()],
            "catalog": self.pack.catalog[2],
            "fallback_plurals": fallback_plurals,
        }

    def text(self, key, **params):
        text = self.pack.messages.get(key, registry.builtin["en"].messages.get(key, key))
        if isinstance(text, dict):
            count = params.get("count")
            form = "one" if self.pack.code in ("en", "es") and count == 1 else "other"
            text = text.get(form, text["other"])
        return VARIABLE.sub(lambda match: str(params.get(match[1], match[0])), text)


def current_language(session: Session) -> LanguageSnapshot:
    packs = registry.packs()
    preference = session.get(InstallationLanguage, 1)
    if preference is None:
        return LanguageSnapshot(packs[DEFAULT_LANGUAGE], 0, packs)
    return LanguageSnapshot(packs.get(preference.code, packs[DEFAULT_LANGUAGE]), preference.revision, packs)


def save_language(session: Session, code: str) -> LanguageSnapshot:
    if code not in registry.packs():
        raise ValueError("Language is unavailable")
    statement = insert(InstallationLanguage).values(id=1, code=code, revision=1)
    session.exec(statement.on_conflict_do_update(
        index_elements=["id"],
        set_={"code": code, "revision": InstallationLanguage.revision + 1},
        where=InstallationLanguage.code != code,
    ))
    session.commit()
    return current_language(session)


class Message(str):
    """An English default with a stable translation key and named arguments."""

    def __new__(cls, key: str, **params):
        english = registry.builtin["en"].messages[key]
        if isinstance(english, dict):
            english = english["one" if params.get("count") == 1 else "other"]
        value = VARIABLE.sub(lambda match: cls.display_value(params.get(match[1], match[0])), english)
        instance = super().__new__(cls, value)
        instance.key = key
        instance.params = params
        return instance

    def __getnewargs_ex__(self):
        return (self.key,), self.params

    @staticmethod
    def display_value(value):
        return ", ".join(map(str, value)) if isinstance(value, (list, tuple)) else str(value)

    def arguments(self, language: LanguageSnapshot):
        return {
            name: value if isinstance(value, (int, float)) else self.display_value(translate(value, language))
            for name, value in self.params.items()
        }

    def render(self, language: LanguageSnapshot):
        return language.text(self.key, **self.arguments(language))


def translate(value, language: LanguageSnapshot):
    """Translate only explicitly marked messages, preserving data values."""
    if isinstance(value, Message):
        return value.render(language)
    if isinstance(value, dict):
        return {key: translate(item, language) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [translate(item, language) for item in value]
    return value


def exception_detail(exc):
    if exc.args and isinstance(exc.args[0], Message):
        return exc.args[0]
    return str(exc)
