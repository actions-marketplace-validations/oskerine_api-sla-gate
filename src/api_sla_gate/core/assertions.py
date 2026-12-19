"""Functional response assertions and the assertion registry."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from .config import AssertionSpec
from .errors import ConfigError
from .jsonpath import MISSING, JSONPathError, parse_path, resolve
from .registry import Registry, RegistryError
from .schema import check_schema_definition, validate_schema


@dataclass
class Response:
    """One HTTP response as seen by assertions."""

    status_code: int | None
    headers: dict[str, str] = field(default_factory=dict)
    """Header names are lower-cased."""
    body: bytes = b""
    error: str | None = None
    """Transport error (timeout, connection refused, ...), if the request got no response."""

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))

    def header(self, name: str) -> str | None:
        return self.headers.get(name.lower())


@dataclass(frozen=True)
class AssertionFailure:
    assertion: str
    message: str
    probe: int | None = None


@runtime_checkable
class Assertion(Protocol):
    """Checks one kind of assertion. Returns failure messages, empty when it holds."""

    @property
    def id(self) -> str: ...

    def validate(self, spec: Any) -> None:
        """Raise ConfigError if spec is invalid."""
        ...

    def check(self, response: Response, spec: Any) -> list[str]: ...


def _short(value: Any) -> str:
    text = json.dumps(value, default=str) if not isinstance(value, str) else repr(value)
    return text if len(text) <= 80 else text[:77] + "..."


def json_equal(a: Any, b: Any) -> bool:
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(json_equal(x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(json_equal(a[k], b[k]) for k in a)
    return bool(a == b)


# --- status -------------------------------------------------------------------------------

_CLASS_RE = re.compile(r"^([1-5])xx$", re.IGNORECASE)
_RANGE_RE = re.compile(r"^(\d{3})\s*-\s*(\d{3})$")


def status_matches(code: int, spec: Any) -> bool:
    if isinstance(spec, bool):
        raise ConfigError(f"status must be a number, string or list, got {spec!r}")
    if isinstance(spec, int):
        return code == spec
    if isinstance(spec, list):
        return any(status_matches(code, item) for item in spec)
    if isinstance(spec, str):
        text = spec.strip()
        if text.isdigit():
            return code == int(text)
        cls = _CLASS_RE.match(text)
        if cls:
            return code // 100 == int(cls.group(1))
        rng = _RANGE_RE.match(text)
        if rng:
            return int(rng.group(1)) <= code <= int(rng.group(2))
    raise ConfigError(f"Invalid status assertion {spec!r}; use 200, '2xx', '200-299' or a list")


class StatusAssertion:
    id = "status"

    def validate(self, spec: Any) -> None:
        status_matches(200, spec)

    def check(self, response: Response, spec: Any) -> list[str]:
        if response.status_code is None:
            return [f"no response ({response.error or 'request failed'})"]
        if not status_matches(response.status_code, spec):
            expected = spec if isinstance(spec, str) else json.dumps(spec)
            return [f"status {response.status_code}, expected {expected}"]
        return []


# --- headers ------------------------------------------------------------------------------


def _header_failures(name: str, actual: str | None, rule: Any) -> list[str]:
    if actual is None:
        return [f"header {name!r} is missing"]
    if not isinstance(rule, dict):
        rule = {"contains": rule}
    failures: list[str] = []
    for op, expected in rule.items():
        if op == "equals":
            if actual != str(expected):
                failures.append(f"header {name!r} is {actual!r}, expected {str(expected)!r}")
        elif op == "contains":
            if str(expected).lower() not in actual.lower():
                failures.append(f"header {name!r} is {actual!r}, expected to contain {expected!r}")
        elif op == "regex":
            if re.search(str(expected), actual) is None:
                failures.append(f"header {name!r} is {actual!r}, expected to match {expected!r}")
        elif op == "exists":
            if bool(expected) is False:
                failures.append(f"header {name!r} is present but expected to be absent")
        else:
            failures.append(f"header {name!r}: unknown operator {op!r}")
    return failures


class HeadersAssertion:
    """Header checks. A plain value means "contains" (case-insensitive)."""

    id = "headers"

    def validate(self, spec: Any) -> None:
        if not isinstance(spec, dict):
            raise ConfigError("assert.headers must be a mapping of header name to expectation")
        for name, rule in spec.items():
            if isinstance(rule, dict):
                unknown = set(rule) - {"equals", "contains", "regex", "exists"}
                if unknown:
                    raise ConfigError(
                        f"header {name!r}: unknown operator(s) {', '.join(sorted(unknown))}; "
                        "use equals, contains, regex or exists"
                    )
                if "regex" in rule:
                    try:
                        re.compile(str(rule["regex"]))
                    except re.error as exc:
                        raise ConfigError(f"header {name!r}: invalid regex: {exc}") from None

    def check(self, response: Response, spec: Any) -> list[str]:
        failures: list[str] = []
        for name, rule in spec.items():
            actual = response.header(str(name))
            if isinstance(rule, dict) and rule.get("exists") is False and len(rule) == 1:
                if actual is not None:
                    failures.append(f"header {name!r} is present but expected to be absent")
                continue
            failures.extend(_header_failures(str(name), actual, rule))
        return failures


# --- json path ----------------------------------------------------------------------------

OPERATORS = (
    "exists",
    "equals",
    "not_equals",
    "contains",
    "gt",
    "gte",
    "lt",
    "lte",
    "type",
    "regex",
)
_TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "number": lambda v: isinstance(v, int | float) and not isinstance(v, bool),
    "integer": lambda v: (
        (isinstance(v, int) and not isinstance(v, bool))
        or (isinstance(v, float) and v.is_integer())
    ),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
}


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _contains(value: Any, expected: Any) -> bool:
    if isinstance(value, str):
        return str(expected) in value
    if isinstance(value, list):
        return any(json_equal(item, expected) for item in value)
    if isinstance(value, dict):
        return str(expected) in value
    return False


def check_json_path_rule(document: Any, rule: dict[str, Any]) -> list[str]:
    path = str(rule["path"])
    value = resolve(document, path)
    ops = {k: v for k, v in rule.items() if k != "path"}
    if "exists" in ops:
        want = bool(ops.pop("exists"))
        if want and value is MISSING:
            return [f"{path} does not exist"]
        if not want and value is not MISSING:
            return [f"{path} exists but should not"]
        if not want:
            return []
    if value is MISSING:
        return [f"{path} does not exist"]
    failures: list[str] = []
    for op, expected in ops.items():
        ok = True
        if op == "equals":
            ok = json_equal(value, expected)
        elif op == "not_equals":
            ok = not json_equal(value, expected)
        elif op == "contains":
            ok = _contains(value, expected)
        elif op in ("gt", "gte", "lt", "lte"):
            if not _is_number(value) or not _is_number(expected):
                failures.append(f"{path} is {_short(value)}, cannot compare with {op} {expected!r}")
                continue
            ok = {
                "gt": value > expected,
                "gte": value >= expected,
                "lt": value < expected,
                "lte": value <= expected,
            }[op]
        elif op == "type":
            ok = _TYPES[str(expected)](value)
        elif op == "regex":
            ok = isinstance(value, str) and re.search(str(expected), value) is not None
        if not ok:
            failures.append(f"{path} is {_short(value)}, expected {op} {_short(expected)}")
    return failures


class JSONPathAssertion:
    id = "json_path"

    def validate(self, spec: Any) -> None:
        if not isinstance(spec, list):
            raise ConfigError("assert.json_path must be a list of rules")
        for rule in spec:
            if not isinstance(rule, dict) or "path" not in rule:
                raise ConfigError("each json_path rule needs a path")
            try:
                parse_path(str(rule["path"]))
            except JSONPathError as exc:
                raise ConfigError(str(exc)) from None
            ops = set(rule) - {"path"}
            if not ops:
                raise ConfigError(f"json_path {rule['path']!r} needs an operator")
            unknown = ops - set(OPERATORS)
            if unknown:
                raise ConfigError(
                    f"json_path {rule['path']!r}: unknown operator(s) "
                    f"{', '.join(sorted(unknown))}; use {', '.join(OPERATORS)}"
                )
            if "type" in rule and rule["type"] not in _TYPES:
                raise ConfigError(f"json_path {rule['path']!r}: unknown type {rule['type']!r}")
            if "regex" in rule:
                try:
                    re.compile(str(rule["regex"]))
                except re.error as exc:
                    raise ConfigError(f"json_path {rule['path']!r}: invalid regex: {exc}") from None

    def check(self, response: Response, spec: Any) -> list[str]:
        try:
            document = response.json()
        except (ValueError, UnicodeDecodeError):
            return ["response body is not valid JSON"]
        failures: list[str] = []
        for rule in spec:
            failures.extend(check_json_path_rule(document, rule))
        return failures


# --- json schema --------------------------------------------------------------------------


class JSONSchemaAssertion:
    id = "json_schema"

    def validate(self, spec: Any) -> None:
        problems = check_schema_definition(spec)
        if problems:
            raise ConfigError("assert.json_schema: " + "; ".join(problems))

    def check(self, response: Response, spec: Any) -> list[str]:
        try:
            document = response.json()
        except (ValueError, UnicodeDecodeError):
            return ["response body is not valid JSON"]
        return [f"schema {e}" for e in validate_schema(document, spec)]


assertions: Registry[Assertion] = Registry("assertion")
assertions.register_all(
    [StatusAssertion(), HeadersAssertion(), JSONPathAssertion(), JSONSchemaAssertion()]
)


def register_assertion(assertion: Assertion, *, replace: bool = False) -> Assertion:
    """Register a custom assertion type, usable as a key under assert: in the config."""
    return assertions.register(assertion, replace=replace)


def validate_assertions(spec: AssertionSpec, where: str) -> None:
    items: list[tuple[str, Any]] = []
    if spec.status is not None:
        items.append(("status", spec.status))
    if spec.headers:
        items.append(("headers", spec.headers))
    if spec.json_path:
        items.append(("json_path", spec.json_path))
    if spec.json_schema is not None:
        items.append(("json_schema", spec.json_schema))
    items.extend(spec.extra.items())
    for key, value in items:
        try:
            assertions.get(key).validate(value)
        except RegistryError as exc:
            raise ConfigError(f"{where}: {exc}") from None
        except ConfigError as exc:
            raise ConfigError(f"{where}: {exc}") from None


def run_assertions(spec: AssertionSpec, response: Response) -> list[AssertionFailure]:
    failures: list[AssertionFailure] = []
    items: list[tuple[str, Any]] = []
    if spec.status is not None:
        items.append(("status", spec.status))
    if spec.headers:
        items.append(("headers", spec.headers))
    if spec.json_path:
        items.append(("json_path", spec.json_path))
    if spec.json_schema is not None:
        items.append(("json_schema", spec.json_schema))
    items.extend(spec.extra.items())
    if response.error is not None and response.status_code is None:
        return [AssertionFailure("request", f"no response ({response.error})")]
    if spec.status is None and response.status_code is not None and response.status_code >= 400:
        # Without an explicit status assertion, HTTP 4xx/5xx fails the check.
        failures.append(
            AssertionFailure("status", f"status {response.status_code}, expected below 400")
        )
    for key, value in items:
        for message in assertions.get(key).check(response, value):
            failures.append(AssertionFailure(key, message))
    return failures
