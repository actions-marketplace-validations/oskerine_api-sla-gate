from __future__ import annotations

import json
from typing import Any

import pytest

from api_sla_gate.core.assertions import (
    HeadersAssertion,
    JSONPathAssertion,
    JSONSchemaAssertion,
    Response,
    StatusAssertion,
    assertions,
    json_equal,
    status_matches,
)
from api_sla_gate.core.errors import ConfigError
from api_sla_gate.core.evaluators import evaluators, register_evaluator
from api_sla_gate.core.jsonpath import MISSING, JSONPathError, parse_path, resolve
from api_sla_gate.core.models import SLABudget, Stats
from api_sla_gate.core.registry import RegistryError
from api_sla_gate.core.schema import check_schema_definition, validate_schema
from api_sla_gate.core.stats import compute_stats, percentile

DOC = {
    "status": "ok",
    "count": 3,
    "items": [{"id": 1, "name": "a"}, {"id": 2, "name": "b"}],
    "content-type": "x",
    "nested": {"a.b": 5},
}


def resp(body: Any = DOC, status: int = 200, headers: dict[str, str] | None = None) -> Response:
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    return Response(status, {k.lower(): v for k, v in (headers or {}).items()}, data)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("status", "ok"),
        ("$.status", "ok"),
        ("items[0].id", 1),
        ("$.items[1].name", "b"),
        ("items[-1].id", 2),
        ("items.0.id", 1),
        ("['content-type']", "x"),
        ('nested["a.b"]', 5),
        ("$", DOC),
    ],
)
def test_json_path_resolve(path: str, expected: Any) -> None:
    assert resolve(DOC, path) == expected


@pytest.mark.parametrize("path", ["missing", "items[5]", "status.deep", "items[0].nope"])
def test_json_path_missing(path: str) -> None:
    assert resolve(DOC, path) is MISSING


def test_json_path_invalid() -> None:
    with pytest.raises(JSONPathError):
        parse_path("items[abc")


@pytest.mark.parametrize(
    ("code", "spec", "expected"),
    [
        (200, 200, True),
        (201, 200, False),
        (204, "2xx", True),
        (302, "2XX", False),
        (404, "400-499", True),
        (500, "400-499", False),
        (201, [200, 201], True),
        (202, [200, "201"], False),
        (200, "200", True),
    ],
)
def test_status_matches(code: int, spec: Any, expected: bool) -> None:
    assert status_matches(code, spec) is expected


@pytest.mark.parametrize("spec", ["ok", True, "6xx", 2.5])
def test_status_invalid(spec: Any) -> None:
    with pytest.raises(ConfigError):
        StatusAssertion().validate(spec)


def test_status_assertion_messages() -> None:
    a = StatusAssertion()
    assert a.check(resp(status=200), "2xx") == []
    assert a.check(resp(status=503), 200) == ["status 503, expected 200"]
    assert a.check(Response(None, error="timeout after 100 ms"), 200) == [
        "no response (timeout after 100 ms)"
    ]


def test_headers_assertion() -> None:
    a = HeadersAssertion()
    r = resp(headers={"Content-Type": "application/json; charset=utf-8", "X-Id": "abc-123"})
    assert a.check(r, {"content-type": "application/json"}) == []
    assert a.check(r, {"X-Id": {"equals": "abc-123", "regex": "^abc"}}) == []
    assert a.check(r, {"X-Id": {"equals": "zzz"}})
    assert a.check(r, {"X-Missing": "x"}) == ["header 'X-Missing' is missing"]
    assert a.check(r, {"X-Missing": {"exists": False}}) == []
    assert a.check(r, {"X-Id": {"exists": False}})
    a.validate({"X-Id": {"contains": "a"}})
    with pytest.raises(ConfigError, match="unknown operator"):
        a.validate({"X-Id": {"startswith": "a"}})


@pytest.mark.parametrize(
    ("rule", "ok"),
    [
        ({"path": "status", "equals": "ok"}, True),
        ({"path": "status", "equals": "bad"}, False),
        ({"path": "status", "not_equals": "bad"}, True),
        ({"path": "status", "contains": "o"}, True),
        ({"path": "items", "contains": {"id": 2, "name": "b"}}, True),
        ({"path": "count", "gt": 2, "lte": 3}, True),
        ({"path": "count", "gte": 4}, False),
        ({"path": "count", "lt": 3}, False),
        ({"path": "status", "gt": 1}, False),
        ({"path": "items", "type": "array"}, True),
        ({"path": "count", "type": "integer"}, True),
        ({"path": "version", "type": "string"}, False),
        ({"path": "version", "exists": False}, True),
        ({"path": "status", "exists": False}, False),
        ({"path": "status", "exists": True}, True),
        ({"path": "version", "equals": 1}, False),
        ({"path": "items[0].name", "regex": "^a$"}, True),
        ({"path": "count", "regex": "3"}, False),
    ],
)
def test_json_path_operators(rule: dict[str, Any], ok: bool) -> None:
    failures = JSONPathAssertion().check(resp(), [rule])
    assert (failures == []) is ok, failures


def test_json_path_non_json_body() -> None:
    assert JSONPathAssertion().check(resp(b"not json"), [{"path": "a", "exists": True}]) == [
        "response body is not valid JSON"
    ]


def test_json_path_validation() -> None:
    a = JSONPathAssertion()
    with pytest.raises(ConfigError, match="unknown operator"):
        a.validate([{"path": "a", "equals_to": 1}])
    with pytest.raises(ConfigError, match="needs an operator"):
        a.validate([{"path": "a"}])
    with pytest.raises(ConfigError, match="unknown type"):
        a.validate([{"path": "a", "type": "str"}])


def test_json_equal_bool_vs_int() -> None:
    assert not json_equal(True, 1)
    assert json_equal([1, {"a": None}], [1, {"a": None}])


SCHEMA = {
    "type": "object",
    "required": ["status", "items"],
    "properties": {
        "status": {"type": "string", "enum": ["ok", "degraded"], "pattern": "^[a-z]+$"},
        "count": {"type": "integer", "minimum": 0, "maximum": 10},
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["id"],
                "properties": {"id": {"type": "integer"}, "name": {"minLength": 1, "maxLength": 3}},
            },
        },
    },
}


def test_schema_valid() -> None:
    assert validate_schema(DOC, SCHEMA) == []
    assert check_schema_definition(SCHEMA) == []


def test_schema_errors() -> None:
    bad = {"count": 11, "items": [{"id": "x"}, {"name": "toolong"}]}
    errors = validate_schema(bad, SCHEMA)
    text = "\n".join(errors)
    assert "missing required property 'status'" in text
    assert "above maximum 10" in text
    assert "$.items[0].id: expected type integer" in text
    assert "missing required property 'id'" in text
    assert "longer than maxLength 3" in text


@pytest.mark.parametrize(
    ("value", "schema", "ok"),
    [
        (True, {"type": "integer"}, False),
        (True, {"type": "boolean"}, True),
        (1, {"type": "number"}, True),
        (1.5, {"type": "integer"}, False),
        (2.0, {"type": "integer"}, True),
        (None, {"type": ["string", "null"]}, True),
        (True, {"enum": [1]}, False),
        ("abc", {"enum": ["abc"]}, True),
        ("ab", {"minLength": 3}, False),
        ("x1", {"pattern": r"\d"}, True),
    ],
)
def test_schema_types(value: Any, schema: dict[str, Any], ok: bool) -> None:
    assert (validate_schema(value, schema) == []) is ok


def test_schema_definition_problems() -> None:
    problems = check_schema_definition(
        {"type": "str", "required": "a", "pattern": "(", "minimum": "x", "properties": []}
    )
    assert len(problems) == 5


def test_schema_assertion_non_json() -> None:
    assert JSONSchemaAssertion().check(resp(b"<html>"), SCHEMA) == [
        "response body is not valid JSON"
    ]


def test_percentiles_nearest_rank() -> None:
    values = [float(v) for v in range(1, 101)]
    assert percentile(values, 50) == 50
    assert percentile(values, 95) == 95
    assert percentile(values, 99) == 99
    assert percentile([5.0], 99) == 5.0
    assert percentile([1, 2, 3, 4], 95) == 4
    with pytest.raises(ValueError):
        percentile([], 50)


def test_compute_stats_empty() -> None:
    s = compute_stats([])
    assert s.count == 0 and s.p95_ms is None


def test_registries() -> None:
    assert assertions.ids() == ["status", "headers", "json_path", "json_schema"]
    assert "p95_ms" in evaluators and "min_availability" in evaluators

    class BodySize:
        id = "max_body_bytes"

        def validate(self, spec: Any) -> None:
            if not isinstance(spec, int):
                raise ConfigError("max_body_bytes must be an integer")

        def check(self, response: Response, spec: Any) -> list[str]:
            return [] if len(response.body) <= spec else ["body too large"]

    register = __import__("api_sla_gate").register_assertion
    register(BodySize())
    try:
        assert assertions.get("max_body_bytes").check(resp(), 1) == ["body too large"]
        with pytest.raises(RegistryError):
            register(BodySize())
    finally:
        assertions.unregister("max_body_bytes")

    class AlwaysBreach:
        id = "always"

        def check(self, stats: Stats, budget: SLABudget) -> str | None:
            return "always breached"

    register_evaluator(AlwaysBreach())
    try:
        assert evaluators.get("always").check(compute_stats([]), SLABudget()) == "always breached"
    finally:
        evaluators.unregister("always")
