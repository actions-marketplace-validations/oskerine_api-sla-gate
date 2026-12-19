"""GitHub Actions integration: step summary and sticky pull request comments."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .errors import GitHubError
from .reporters import COMMENT_MARKER


def append_step_summary(markdown: str, env: Mapping[str, str] | None = None) -> bool:
    """Append markdown to $GITHUB_STEP_SUMMARY. Returns False when not running in Actions."""
    env = os.environ if env is None else env
    path = env.get("GITHUB_STEP_SUMMARY")
    if not path:
        return False
    with Path(path).open("a", encoding="utf-8") as fh:
        fh.write(markdown.rstrip("\n") + "\n")
    return True


def write_outputs(outputs: Mapping[str, str], env: Mapping[str, str] | None = None) -> bool:
    """Write step outputs to $GITHUB_OUTPUT. Returns False when not running in Actions."""
    env = os.environ if env is None else env
    path = env.get("GITHUB_OUTPUT")
    if not path:
        return False
    with Path(path).open("a", encoding="utf-8") as fh:
        for key, value in outputs.items():
            fh.write(f"{key}={value}\n")
    return True


def detect_pr_number(env: Mapping[str, str] | None = None) -> int | None:
    """Pull request number from the event payload, if this run is for a pull request."""
    env = os.environ if env is None else env
    event_path = env.get("GITHUB_EVENT_PATH")
    if event_path and Path(event_path).is_file():
        try:
            event = json.loads(Path(event_path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            event = {}
        pr = event.get("pull_request") if isinstance(event, dict) else None
        if isinstance(pr, dict) and isinstance(pr.get("number"), int):
            return int(pr["number"])
        if isinstance(event, dict) and isinstance(event.get("number"), int) and pr is not None:
            return int(event["number"])
    ref = env.get("GITHUB_REF", "")
    parts = ref.split("/")
    if len(parts) >= 3 and parts[0] == "refs" and parts[1] == "pull" and parts[2].isdigit():
        return int(parts[2])
    return None


class GitHubClient:
    """Tiny GitHub REST client (stdlib only) for issue comments."""

    def __init__(self, token: str, api_url: str = "https://api.github.com", timeout: float = 30):
        self.token = token
        self.api_url = api_url.rstrip("/")
        self.timeout = timeout

    def request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(self.api_url + path, data=data, method=method)
        req.add_header("Accept", "application/vnd.github+json")
        req.add_header("Authorization", f"Bearer {self.token}")
        req.add_header("X-GitHub-Api-Version", "2022-11-28")
        req.add_header("User-Agent", "api-sla-gate")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:200]
            raise GitHubError(
                f"GitHub API {method} {path} failed: HTTP {exc.code} {detail}"
            ) from None
        except urllib.error.URLError as exc:
            raise GitHubError(f"GitHub API {method} {path} failed: {exc.reason}") from None
        return json.loads(body) if body else None

    def list_comments(self, repo: str, issue: int) -> list[dict[str, Any]]:
        comments: list[dict[str, Any]] = []
        page = 1
        while True:
            batch = self.request(
                "GET", f"/repos/{repo}/issues/{issue}/comments?per_page=100&page={page}"
            )
            if not isinstance(batch, list) or not batch:
                break
            comments.extend(batch)
            if len(batch) < 100:
                break
            page += 1
        return comments


def upsert_pr_comment(
    client: GitHubClient,
    repo: str,
    pr_number: int,
    markdown: str,
    marker: str = COMMENT_MARKER,
) -> str:
    """Create the gate comment, or update the existing one carrying the marker.

    Returns "created" or "updated".
    """
    body = f"{marker}\n{markdown.rstrip()}\n"
    for comment in client.list_comments(repo, pr_number):
        if marker in str(comment.get("body", "")):
            client.request(
                "PATCH", f"/repos/{repo}/issues/comments/{comment['id']}", {"body": body}
            )
            return "updated"
    client.request("POST", f"/repos/{repo}/issues/{pr_number}/comments", {"body": body})
    return "created"
