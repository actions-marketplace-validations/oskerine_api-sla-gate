"""Lightweight JSON Schema validation (pure Python).

Supported keywords: type, required, properties, items, enum, minimum, maximum,
minLength, maxLength, pattern. Other keywords are ignored, so a larger schema can be
reused as long as these keywords describe the contract you care about.
"""

from __future__ import annotations

import re
from typing import Any

TYPES = ("object", "array", "string", "number", "integer", "boolean", "null")


def _type_ok(value: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    if expected == "integer":
        if isinstance(value, bool):
            return False
        return isinstance(value, int) or (isinstance(value, float) and value.is_integer())
    if expected == "number":
        return isinstance(value, int | float) and not isinstance(value, bool)
    return True


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    return bool(a == b)


def _describe(value: Any) -> str:
    text = repr(value)
    return text if len(text) <= 80 else text[:77] + "..."


def validate_schema(value: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    """Return a list of human-readable errors; empty when value matches schema."""
    errors: list[str] = []
    expected = schema.get("type")
    if expected is not None:
        options = expected if isinstance(expected, list) else [expected]
        if not any(_type_ok(value, str(t)) for t in options):
            errors.append(f"{path}: expected type {' or '.join(map(str, options))}")
            return errors

    if "enum" in schema and not any(_same(value, option) for option in schema["enum"]):
        errors.append(f"{path}: {_describe(value)} is not one of {_describe(schema['enum'])}")

    if isinstance(value, int | float) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: {value} is below minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: {value} is above maximum {schema['maximum']}")

    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{path}: string shorter than minLength {schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{path}: string longer than maxLength {schema['maxLength']}")
        if "pattern" in schema:
            try:
                matched = re.search(str(schema["pattern"]), value) is not None
            except re.error as exc:
                errors.append(f"{path}: invalid pattern {schema['pattern']!r}: {exc}")
            else:
                if not matched:
                    errors.append(
                        f"{path}: {_describe(value)} does not match {schema['pattern']!r}"
                    )

    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}: missing required property {key!r}")
        for key, sub in schema.get("properties", {}).items():
            if key in value and isinstance(sub, dict):
                errors.extend(validate_schema(value[key], sub, f"{path}.{key}"))

    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for index, item in enumerate(value):
            errors.extend(validate_schema(item, schema["items"], f"{path}[{index}]"))
    return errors


def check_schema_definition(schema: Any, path: str = "$") -> list[str]:
    """Validate the schema itself at config load time."""
    problems: list[str] = []
    if not isinstance(schema, dict):
        return [f"{path}: schema must be a mapping"]
    expected = schema.get("type")
    if expected is not None:
        options = expected if isinstance(expected, list) else [expected]
        for t in options:
            if t not in TYPES:
                problems.append(f"{path}: unknown type {t!r}")
    if "enum" in schema and not isinstance(schema["enum"], list):
        problems.append(f"{path}: enum must be a list")
    if "required" in schema and (
        not isinstance(schema["required"], list)
        or not all(isinstance(k, str) for k in schema["required"])
    ):
        problems.append(f"{path}: required must be a list of property names")
    if "properties" in schema:
        if not isinstance(schema["properties"], dict):
            problems.append(f"{path}: properties must be a mapping")
        else:
            for key, sub in schema["properties"].items():
                problems.extend(check_schema_definition(sub, f"{path}.{key}"))
    if "items" in schema:
        problems.extend(check_schema_definition(schema["items"], f"{path}[]"))
    for key in ("minimum", "maximum", "minLength", "maxLength"):
        if key in schema and (
            isinstance(schema[key], bool) or not isinstance(schema[key], int | float)
        ):
            problems.append(f"{path}: {key} must be a number")
    if "pattern" in schema:
        try:
            re.compile(str(schema["pattern"]))
        except re.error as exc:
            problems.append(f"{path}: invalid pattern {schema['pattern']!r}: {exc}")
    return problems
