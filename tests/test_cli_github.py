from __future__ import annotations

import json
import threading
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

import pytest

from api_sla_gate.cli import main
from api_sla_gate.core.github import GitHubClient, detect_pr_number, upsert_pr_comment
from api_sla_gate.core.reporters import COMMENT_MARKER


class FakeGitHub(BaseHTTPRequestHandler):
    comments: ClassVar[list[dict[str, Any]]] = []
    calls: ClassVar[list[tuple[str, str]]] = []
    next_id = 100
    require_auth = "Bearer test-token"

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _reply(self, code: int, payload: Any) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _auth_ok(self) -> bool:
        if self.headers.get("Authorization") != FakeGitHub.require_auth:
            self._reply(401, {"message": "Bad credentials"})
            return False
        return True

    def do_GET(self) -> None:
        FakeGitHub.calls.append(("GET", self.path))
        if not self._auth_ok():
            return
        page = 1
        if "page=" in self.path:
            page = int(self.path.rsplit("page=", 1)[1])
        start = (page - 1) * 100
        self._reply(200, FakeGitHub.comments[start : start + 100])

    def do_POST(self) -> None:
        FakeGitHub.calls.append(("POST", self.path))
        if not self._auth_ok():
            return
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeGitHub.next_id += 1
        comment = {"id": FakeGitHub.next_id, "body": data["body"]}
        FakeGitHub.comments.append(comment)
        self._reply(201, comment)

    def do_PATCH(self) -> None:
        FakeGitHub.calls.append(("PATCH", self.path))
        if not self._auth_ok():
            return
        cid = int(self.path.rsplit("/", 1)[1])
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        for c in FakeGitHub.comments:
            if c["id"] == cid:
                c["body"] = data["body"]
                self._reply(200, c)
                return
        self._reply(404, {"message": "Not Found"})


@pytest.fixture
def github_api(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    FakeGitHub.comments = []
    FakeGitHub.calls = []
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakeGitHub)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_address[1]}"
    monkeypatch.setenv("GITHUB_API_URL", url)
    yield url
    httpd.shutdown()
    httpd.server_close()


def write_config(tmp_path: Path, server: str, failing: bool = False) -> Path:
    p = tmp_path / "sla-gate.yml"
    path = "/status/500" if failing else "/health"
    p.write_text(
        f"base_url: {server}\nprobes: 3\nsla:\n  p95_ms: 5000\n"
        f"checks:\n  - name: health\n    path: {path}\n    assert:\n      status: 200\n"
    )
    return p


def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "GITHUB_OUTPUT",
        "GITHUB_STEP_SUMMARY",
        "GITHUB_EVENT_PATH",
        "GITHUB_REF",
        "GITHUB_TOKEN",
        "GITHUB_REPOSITORY",
    ):
        monkeypatch.delenv(key, raising=False)


def test_cli_pass_writes_reports_and_outputs(
    tmp_path: Path, server: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    clean_env(monkeypatch)
    out = tmp_path / "gh_output"
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    cfg = write_config(tmp_path, server)
    code = main(
        [
            "run",
            str(cfg),
            "--report-json",
            str(tmp_path / "r.json"),
            "--report-md",
            str(tmp_path / "r.md"),
            "--report-junit",
            str(tmp_path / "r.xml"),
        ]
    )
    assert code == 0
    assert "gate passed" in capsys.readouterr().out
    data = json.loads((tmp_path / "r.json").read_text())
    assert data["passed"] is True and data["total_checks"] == 1
    assert "API SLA gate: passed" in (tmp_path / "r.md").read_text()
    junit = ET.parse(tmp_path / "r.xml").getroot()
    assert junit.tag == "testsuites" and junit.attrib["failures"] == "0"
    assert "API SLA gate: passed" in summary.read_text()
    outputs = dict(line.split("=", 1) for line in out.read_text().splitlines())
    assert outputs["passed"] == "true"
    assert outputs["total-checks"] == "1" and outputs["failed-checks"] == "0"
    assert outputs["report-json"].endswith("r.json")
    assert outputs["report-junit"].endswith("r.xml")


def test_cli_breach_exit_1(tmp_path: Path, server: str, monkeypatch: pytest.MonkeyPatch) -> None:
    clean_env(monkeypatch)
    cfg = write_config(tmp_path, server, failing=True)
    code = main(["run", str(cfg), "--report-json", str(tmp_path / "r.json"), "--report-md", ""])
    assert code == 1
    data = json.loads((tmp_path / "r.json").read_text())
    assert data["passed"] is False and data["failed_checks"] == 1


def test_cli_config_errors_exit_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    clean_env(monkeypatch)
    assert main(["run", str(tmp_path / "missing.yml")]) == 2
    bad = tmp_path / "bad.yml"
    bad.write_text("checks:\n  - path: /x\n")
    assert main(["run", str(bad)]) == 2
    monkeypatch.delenv("UNSET_SECRET_VAR", raising=False)
    bad.write_text("base_url: ${UNSET_SECRET_VAR}\nchecks:\n  - path: /x\n")
    assert main(["run", str(bad)]) == 2
    err = capsys.readouterr().err
    assert "config error" in err and "UNSET_SECRET_VAR is not set" in err


def test_cli_usage_error_exit_2() -> None:
    with pytest.raises(SystemExit) as exc:
        main(["run"])
    assert exc.value.code == 2
    with pytest.raises(SystemExit) as exc:
        main(["run", "x.yml", "--step-summary", "maybe"])
    assert exc.value.code == 2


def test_cli_base_url_override_and_no_summary(
    tmp_path: Path, server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    clean_env(monkeypatch)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    cfg = tmp_path / "c.yml"
    cfg.write_text("checks:\n  - path: /health\n")
    code = main(
        [
            "run",
            str(cfg),
            "--base-url",
            server,
            "--step-summary",
            "false",
            "--report-json",
            str(tmp_path / "r.json"),
            "--report-md",
            str(tmp_path / "r.md"),
            "--quiet",
        ]
    )
    assert code == 0
    assert not summary.exists()


def test_cli_secret_never_in_output(
    tmp_path: Path,
    server: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    clean_env(monkeypatch)
    monkeypatch.setenv("API_TOKEN", "very-secret-token")
    cfg = tmp_path / "c.yml"
    cfg.write_text(
        f"base_url: {server}\nheaders:\n  Authorization: Bearer ${{API_TOKEN}}\n"
        "checks:\n  - path: /whoami\n    assert:\n      json_path:\n"
        "        - {path: authorization, equals: nope}\n"
    )
    code = main(
        [
            "run",
            str(cfg),
            "--report-json",
            str(tmp_path / "r.json"),
            "--report-md",
            str(tmp_path / "r.md"),
        ]
    )
    assert code == 1
    captured = capsys.readouterr()
    for text in (
        captured.out,
        captured.err,
        (tmp_path / "r.json").read_text(),
        (tmp_path / "r.md").read_text(),
    ):
        assert "very-secret-token" not in text
    assert "***" in (tmp_path / "r.json").read_text()


def test_detect_pr_number(tmp_path: Path) -> None:
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {"number": 42}}))
    assert detect_pr_number({"GITHUB_EVENT_PATH": str(event)}) == 42
    assert detect_pr_number({"GITHUB_REF": "refs/pull/7/merge"}) == 7
    event.write_text(json.dumps({"ref": "refs/heads/main"}))
    assert (
        detect_pr_number({"GITHUB_EVENT_PATH": str(event), "GITHUB_REF": "refs/heads/main"}) is None
    )


def test_upsert_creates_then_updates(github_api: str) -> None:
    client = GitHubClient("test-token", github_api)
    assert upsert_pr_comment(client, "o/r", 5, "first") == "created"
    FakeGitHub.comments.insert(0, {"id": 1, "body": "unrelated comment"})
    assert upsert_pr_comment(client, "o/r", 5, "second") == "updated"
    assert len(FakeGitHub.comments) == 2
    marked = [c for c in FakeGitHub.comments if COMMENT_MARKER in c["body"]]
    assert len(marked) == 1 and "second" in marked[0]["body"] and "first" not in marked[0]["body"]
    assert ("POST", "/repos/o/r/issues/5/comments") in FakeGitHub.calls
    assert any(m == "PATCH" for m, _ in FakeGitHub.calls)


def test_upsert_pages_through_comments(github_api: str) -> None:
    FakeGitHub.comments = [{"id": i, "body": f"c{i}"} for i in range(150)]
    FakeGitHub.comments.append({"id": 999, "body": COMMENT_MARKER + "\nold"})
    client = GitHubClient("test-token", github_api)
    assert upsert_pr_comment(client, "o/r", 5, "new") == "updated"
    assert len(FakeGitHub.comments) == 151


def pr_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {"number": 3}}))
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setenv("GITHUB_REPOSITORY", "oskerine/example")


def test_cli_pr_comment_create_and_update(
    tmp_path: Path,
    server: str,
    github_api: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    clean_env(monkeypatch)
    pr_env(monkeypatch, tmp_path)
    cfg = write_config(tmp_path, server)
    args = ["run", str(cfg), "--pr-comment", "--report-json", "", "--report-md", "", "--quiet"]
    assert main(args) == 0
    assert main(args) == 0
    assert len(FakeGitHub.comments) == 1
    assert FakeGitHub.comments[0]["body"].startswith(COMMENT_MARKER)
    assert "API SLA gate: passed" in FakeGitHub.comments[0]["body"]
    err = capsys.readouterr().err
    assert "PR comment created on #3" in err and "PR comment updated on #3" in err


def test_cli_pr_comment_api_failure_does_not_change_exit_code(
    tmp_path: Path,
    server: str,
    github_api: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    clean_env(monkeypatch)
    pr_env(monkeypatch, tmp_path)
    monkeypatch.setenv("GITHUB_TOKEN", "wrong")
    cfg = write_config(tmp_path, server, failing=True)
    code = main(["run", str(cfg), "--pr-comment", "--report-json", "", "--report-md", ""])
    assert code == 1
    assert "HTTP 401" in capsys.readouterr().err


def test_cli_pr_comment_skipped_outside_pr(
    tmp_path: Path, server: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    clean_env(monkeypatch)
    cfg = write_config(tmp_path, server)
    assert main(["run", str(cfg), "--pr-comment", "--report-json", "", "--report-md", ""]) == 0
    assert "skipped" in capsys.readouterr().err
