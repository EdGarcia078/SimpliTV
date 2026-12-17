"""Installation-wide preferences used only when generating portable YAML files."""

import logging
from typing import Literal

from pydantic import ValidationError
from sqlalchemy import JSON, Column
from sqlalchemy.dialects.sqlite import insert
from sqlmodel import Field, Session, SQLModel, select

from app.services.languages import Message
from app.services.media_config import (
    default_channel_config,
    default_franchise_config,
    default_series_config,
)

logger = logging.getLogger(__name__)

MediaConfigKind = Literal["channel", "series", "franchise"]
MediaDefaults = dict[str, dict]

CONFIG_FACTORIES = {
    "channel": default_channel_config,
    "series": default_series_config,
    "franchise": default_franchise_config,
}


class MediaConfigDefaults(SQLModel, table=True):
    kind: str = Field(primary_key=True)
    overrides: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))


def _config_template(kind: MediaConfigKind):
    model = CONFIG_FACTORIES[kind]("default")
    return model, model.model_json_schema()


def _excluded_from_defaults(field: dict) -> bool:
    return bool(field.get("x-generated") or field.get("x-local-only"))


def _editor_schema(schema: dict) -> dict:
    result = dict(schema)
    if "properties" in schema:
        properties = {
            key: _editor_schema(field) for key, field in schema["properties"].items()
            if not _excluded_from_defaults(field)
        }
        result["properties"] = properties
        if "required" in schema:
            result["required"] = [key for key in schema["required"] if key in properties]
    if "$defs" in schema:
        result["$defs"] = {key: _editor_schema(field) for key, field in schema["$defs"].items()}
    for key in ("items", "additionalProperties"):
        if isinstance(schema.get(key), dict):
            result[key] = _editor_schema(schema[key])
    return result


def _resolved_field(field: dict, definitions: dict) -> dict:
    if "$ref" in field:
        return definitions[field["$ref"].rsplit("/", 1)[-1]]
    return field


def _default_values(value, field: dict, definitions: dict, *, reject_excluded: bool = False, path: str = ""):
    """Project a value onto the fields that can be shared across portable configs."""
    field = _resolved_field(field, definitions)
    if isinstance(value, dict):
        properties = field.get("properties", {})
        extra = field.get("additionalProperties", {})
        result = {}
        for key, entry in value.items():
            child = properties.get(key, extra if isinstance(extra, dict) else {})
            child_path = f"{path}.{key}" if path else key
            if _excluded_from_defaults(child):
                if reject_excluded:
                    raise ValueError(Message("media_defaults.field_cannot_be_configured_child_path", child_path=child_path))
                continue
            result[key] = _default_values(
                entry, child, definitions, reject_excluded=reject_excluded, path=child_path,
            )
        return result
    if isinstance(value, list) and isinstance(field.get("items"), dict):
        return [
            _default_values(
                entry, field["items"], definitions,
                reject_excluded=reject_excluded, path=f"{path}[{index}]",
            )
            for index, entry in enumerate(value)
        ]
    return value


def _properties(field: dict, definitions: dict) -> dict:
    return _resolved_field(field, definitions).get("properties", {})


def _overlay(base: dict, changes: dict, properties: dict, definitions: dict) -> dict:
    result = dict(base)
    for key, value in changes.items():
        nested = _properties(properties.get(key, {}), definitions)
        if nested and isinstance(value, dict) and isinstance(base.get(key), dict):
            value = _overlay(base[key], value, nested, definitions)
        result[key] = value
    return result


def _different_values(values: dict, base: dict, properties: dict, definitions: dict) -> dict:
    overrides = {}
    for key, value in values.items():
        old_value = base[key]
        if value == old_value:
            continue
        nested = _properties(properties[key], definitions)
        if nested and isinstance(value, dict) and isinstance(old_value, dict):
            value = _different_values(value, old_value, nested, definitions)
        overrides[key] = value
    return overrides


def _validated_values(model, schema: dict, changes: dict, *, reject_excluded: bool = True) -> dict:
    properties = schema["properties"]
    invalid_keys = changes.keys() - properties.keys()
    if invalid_keys:
        raise ValueError(Message("media_defaults.fields_cannot_be_configured_value1", value1=', '.join(sorted(invalid_keys))))
    definitions = schema.get("$defs", {})
    changes = _default_values(changes, schema, definitions, reject_excluded=reject_excluded)
    merged = _overlay(model.model_dump(mode="json"), changes, properties, definitions)
    validated = type(model).model_validate(merged)
    return _default_values(validated.model_dump(mode="json"), schema, definitions)


def _effective_values(kind, model, schema, overrides):
    factory = _default_values(model.model_dump(mode="json"), schema, schema.get("$defs", {}))
    try:
        # Old preferences can contain fields that are now local to each YAML.
        return _validated_values(model, schema, overrides, reject_excluded=False), factory, False
    except (ValidationError, ValueError) as exc:
        logger.warning("Invalid saved media defaults for %s: %s. Using factory defaults.", kind, exc)
        return factory, factory, True


def read_media_defaults(session: Session) -> MediaDefaults:
    """Take a snapshot for one scan or incremental operation."""
    result = {}
    for row in session.exec(select(MediaConfigDefaults)):
        if row.kind not in CONFIG_FACTORIES or not row.overrides:
            continue
        model, schema = _config_template(row.kind)
        values, _, invalid = _effective_values(row.kind, model, schema, row.overrides)
        if not invalid:
            result[row.kind] = values
    return result


def media_defaults_for_admin(session: Session, kind: MediaConfigKind) -> dict:
    model, schema = _config_template(kind)
    row = session.get(MediaConfigDefaults, kind)
    values, factory, invalid = _effective_values(kind, model, schema, row.overrides if row else {})
    return {"schema": _editor_schema(schema), "values": values, "factory": factory, "invalid_saved_values": invalid}


def save_media_defaults(session: Session, kind: MediaConfigKind, changes: dict) -> None:
    model, schema = _config_template(kind)
    properties = schema["properties"]
    values = _validated_values(model, schema, changes)
    definitions = schema.get("$defs", {})
    factory = _default_values(model.model_dump(mode="json"), schema, definitions)
    overrides = _different_values(values, factory, properties, definitions)
    statement = insert(MediaConfigDefaults).values(kind=kind, overrides=overrides)
    session.execute(statement.on_conflict_do_update(
        index_elements=["kind"], set_={"overrides": statement.excluded.overrides},
    ))
    session.commit()
