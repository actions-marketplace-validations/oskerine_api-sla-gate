from __future__ import annotations

import json
import socket
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from api_sla_gate.core.config import load_config
from api_sla_gate.core.errors import ConfigError
from api_sla_gate.core.reporters import register_reporter, reporters
from api_sla_gate.core.runner import GateResult, run_gate


def run(tmp_path: Path, text: str, base_url: str | None = None) -> GateResult:
    p = tmp_path / "sla-gate.yml"
    p.write_text(text)
    return run_gate(load_config(p, base_url=base_url))


def test_passing_gate(tmp_path: Path, server: str) -> None:
    result = run(
        tmp_path,
        """
probes: 5
sla:
  p95_ms: 2000
  max_error_rate: 0
checks:
  - name: health
    path: /health
    assert:
      status: 2xx
      headers:
        content-type: application/json
        x-served-by: {equals: test-server}
      json_path:
        - {path: status, equals: ok}
        - {path: "items[0].id", type: integer}
      json_schema:
        type: object
        required: [status, version]
  - name: create
    path: /echo
    method: POST
    json: {hello: world}
    assert:
      status: 200
      json_path:
        - {path: method, equals: POST}
        - {path: body.hello, equals: world}
  - name: missing is expected
    path: /nope
    assert:
      status: 404
""",
        base_url=server,
    )
    assert result.passed, [c.to_dict() for c in result.checks]
    assert result.total_checks == 3 and result.failed_checks == 0
    assert result.checks[0].sla.overall.count == 5


def test_latency_breach(tmp_path: Path, server: str) -> None:
    result = run(
        tmp_path,
        """
checks:
  - name: slow
    path: /health?delay=80
    probes: 3
    sla: {p95_ms: 20, max_ms: 20}
""",
        base_url=server,
    )
    assert not result.passed
    check = result.checks[0]
    assert check.sla_breached
    assert {b.metric for b in check.sla.breaches} == {"p95_ms", "max_ms"}
    assert check.sla.overall.p95_ms is not None and check.sla.overall.p95_ms >= 75


def test_http_500_counts_as_error(tmp_path: Path, server: str) -> None:
    result = run(
        tmp_path,
        """
checks:
  - name: broken
    path: /status/500
    probes: 4
    sla: {max_error_rate: 0.0}
""",
        base_url=server,
    )
    check = result.checks[0]
    assert not result.passed
    assert check.sla.overall.errors == 4
    assert check.assertion_failures[0].message == "status 500, expected below 400"


def test_flaky_error_rate_and_availability(tmp_path: Path, server: str) -> None:
    result = run(
        tmp_path,
        """
checks:
  - name: flaky
    path: /flaky?every=2
    probes: 6
    sla: {max_error_rate: 0.1, min_availability: 0.9}
""",
        base_url=server,
    )
    check = result.checks[0]
    assert check.sla.overall.errors == 3
    assert {b.metric for b in check.sla.breaches} == {"max_error_rate", "min_availability"}


def test_asserted_404_is_not_an_sla_error(tmp_path: Path, server: str) -> None:
    result = run(
        tmp_path,
        """
checks:
  - path: /nope
    probes: 3
    assert: {status: 404}
    sla: {max_error_rate: 0}
""",
        base_url=server,
    )
    assert result.passed
    assert result.checks[0].sla.overall.errors == 0


def test_timeout(tmp_path: Path, server: str) -> None:
    result = run(
        tmp_path,
        """
timeout_ms: 100
checks:
  - name: too slow
    path: /health?delay=600
    probes: 2
    assert: {status: 200}
    sla: {max_error_rate: 0}
""",
        base_url=server,
    )
    check = result.checks[0]
    assert not result.passed
    assert check.sla.overall.errors == 2
    assert "timeout" in check.assertion_failures[0].message
    assert all(s.error and "timeout" in s.error for s in check.samples)


def test_connection_refused(tmp_path: Path) -> None:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    result = run(tmp_path, f"base_url: http://127.0.0.1:{port}\nchecks:\n  - path: /\n")
    assert not result.passed
    assert "connection error" in result.checks[0].assertion_failures[0].message


def test_contract_failure_with_fast_responses(tmp_path: Path, server: str) -> None:
    result = run(
        tmp_path,
        """
checks:
  - name: contract
    path: /text
    probes: 3
    assert:
      json_schema: {type: object}
    sla: {p99_ms: 5000}
""",
        base_url=server,
    )
    check = result.checks[0]
    assert not check.passed and not check.sla_breached
    assert check.failure_counts[("json_schema", "response body is not valid JSON")] == 3


def test_redirect_not_followed(tmp_path: Path, server: str) -> None:
    result = run(
        tmp_path,
        "checks:\n  - path: /redirect\n    assert: {status: 302}\n",
        base_url=server,
    )
    assert result.passed


def test_concurrency(tmp_path: Path, server: str) -> None:
    result = run(
        tmp_path,
        "checks:\n  - path: /health?delay=100\n    probes: 6\n    concurrency: 6\n",
        base_url=server,
    )
    assert result.passed
    assert result.duration_ms < 500


def test_secret_header_sent_but_not_reported(tmp_path: Path, server: str, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("API_TOKEN", "very-secret-token")
    p = tmp_path / "c.yml"
    p.write_text(
        "base_url: " + server + "\nheaders:\n  Authorization: Bearer ${API_TOKEN}\n"
        "checks:\n  - path: /whoami\n    assert:\n      json_path:\n"
        "        - {path: authorization, equals: nope}\n"
    )
    config = load_config(p)
    result = run_gate(config)
    raw = reporters.get("json").render(result)
    assert "very-secret-token" in raw  # the response echoed the header
    assert "Bearer ***" in config.secrets.redact(raw)
    assert result.checks[0].assertion_failures
    for rid in ("terminal", "json", "markdown"):
        text = config.secrets.redact(reporters.get(rid).render(result))
        assert "very-secret-token" not in text


def test_invalid_assertion_is_config_error(tmp_path: Path, server: str) -> None:
    with pytest.raises(ConfigError, match="unknown operator"):
        run(
            tmp_path,
            "checks:\n  - path: /health\n    assert:\n      json_path:\n"
            "        - {path: a, eq: 1}\n",
            base_url=server,
        )
    with pytest.raises(ConfigError, match="No assertion with id"):
        run(
            tmp_path,
            "checks:\n  - path: /health\n    assert:\n      body_size: 1\n",
            base_url=server,
        )


def test_reports_content(tmp_path: Path, server: str) -> None:
    result = run(
        tmp_path,
        "checks:\n  - name: a|b\n    path: /status/503\n    sla: {p95_ms: 5000}\n",
        base_url=server,
    )
    md = reporters.get("markdown").render(result)
    assert "API SLA gate: failed" in md and "a\\|b" in md and "### Failures" in md
    data = json.loads(reporters.get("json").render(result))
    assert data["passed"] is False and data["failed_checks"] == 1
    assert data["checks"][0]["samples"][0]["status_code"] == 503
    term = reporters.get("terminal").render(result)
    assert "FAIL" in term and "gate failed" in term

    class Csv:
        id = "csv"

        def render(self, result: GateResult) -> str:
            return "name,verdict\n" + "\n".join(
                f"{c.check.name},{c.verdict}" for c in result.checks
            )

    register_reporter(Csv())
    try:
        assert reporters.get("csv").render(result) == "name,verdict\na|b,fail"
    finally:
        reporters.unregister("csv")


def test_junit_report_shape_and_failures(tmp_path: Path, server: str) -> None:
    result = run(
        tmp_path,
        "checks:\n"
        "  - name: health & <ok>\n"
        "    path: /health\n"
        "  - name: broken\n"
        "    path: /status/503\n"
        "  - name: slow\n"
        "    path: /health?delay=60\n"
        "    sla: {p95_ms: 1}\n",
        base_url=server,
    )
    text = reporters.get("junit").render(result)
    assert text.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    root = ET.fromstring(text)
    assert root.tag == "testsuites"
    assert root.attrib["tests"] == "3" and root.attrib["failures"] == "2"
    assert root.attrib["errors"] == "0"
    suite = root.find("testsuite")
    assert suite is not None and suite.attrib["tests"] == "3"
    cases = {case.attrib["name"]: case for case in suite.findall("testcase")}
    assert set(cases) == {"health & <ok>", "broken", "slow"}
    assert cases["health & <ok>"].find("failure") is None
    broken = cases["broken"].find("failure")
    assert broken is not None and broken.attrib["type"] == "AssertionError"
    assert "status 503" in broken.attrib["message"]
    assert "/status/503" in (broken.text or "")
    slow = cases["slow"].find("failure")
    assert slow is not None and slow.attrib["type"] == "SLABreach"
    assert "p95" in slow.attrib["message"]
