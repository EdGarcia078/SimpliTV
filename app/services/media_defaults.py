"""Installation-wide preferences used only when generating portable YAML files."""

import logging
from typing import Literal

from pydantic import ValidationError
from sqlalchemy import JSON, Column
from sqlalchemy.dialects.sqlite import insert
from sqlmodel import Field, Session, SQLModel, select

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
    schema = model.model_json_schema()
    properties = schema["properties"]
    generated = {key for key, field in properties.items() if field.get("x-generated")}
    schema["properties"] = {key: field for key, field in properties.items() if key not in generated}
    if "required" in schema:
        schema["required"] = [key for key in schema["required"] if key not in generated]
    return model, schema


def _properties(field: dict, definitions: dict) -> dict:
    if "$ref" in field:
        field = definitions[field["$ref"].rsplit("/", 1)[-1]]
    return field.get("properties", {})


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


def _validated_values(model, schema: dict, changes: dict) -> dict:
    properties = schema["properties"]
    invalid_keys = changes.keys() - properties.keys()
    if invalid_keys:
        raise ValueError(f"Campos no configurables: {', '.join(sorted(invalid_keys))}")
    merged = _overlay(model.model_dump(mode="json"), changes, properties, schema.get("$defs", {}))
    validated = type(model).model_validate(merged)
    return validated.model_dump(mode="json", include=set(properties))


def _effective_values(kind, model, schema, overrides):
    factory = model.model_dump(mode="json", include=set(schema["properties"]))
    try:
        return _validated_values(model, schema, overrides), factory, False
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
    return {"schema": schema, "values": values, "factory": factory, "invalid_saved_values": invalid}


def save_media_defaults(session: Session, kind: MediaConfigKind, changes: dict) -> None:
    model, schema = _config_template(kind)
    properties = schema["properties"]
    values = _validated_values(model, schema, changes)
    factory = model.model_dump(mode="json", include=set(properties))
    overrides = _different_values(values, factory, properties, schema.get("$defs", {}))
    statement = insert(MediaConfigDefaults).values(kind=kind, overrides=overrides)
    session.execute(statement.on_conflict_do_update(
        index_elements=["kind"], set_={"overrides": statement.excluded.overrides},
    ))
    session.commit()
