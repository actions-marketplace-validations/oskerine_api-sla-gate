"""Command line interface: api-sla-gate run <config>."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from . import __version__
from .core.config import Secrets, load_config
from .core.errors import ConfigError, GateError
from .core.github import (
    GitHubClient,
    append_step_summary,
    detect_pr_number,
    upsert_pr_comment,
    write_outputs,
)
from .core.reporters import COMMENT_MARKER, reporters, write_report
from .core.runner import run_gate

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_CONFIG = 2


def _tri_state(value: str) -> bool | None:
    text = value.strip().lower()
    if text in ("", "auto"):
        return None
    if text in ("true", "1", "yes", "on"):
        return True
    if text in ("false", "0", "no", "off"):
        return False
    raise argparse.ArgumentTypeError(f"expected auto, true or false, got {value!r}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="api-sla-gate",
        description="Declarative API smoke, contract and SLA gates for CI.",
    )
    parser.add_argument("--version", action="version", version=f"api-sla-gate {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="Run the checks in a YAML or JSON config")
    run.add_argument("config", help="Path to the config file (sla-gate.yml or .json)")
    run.add_argument("--base-url", help="Override base_url from the config")
    run.add_argument(
        "--report-json",
        metavar="PATH",
        default="api-sla-gate-report.json",
        help="Where to write the JSON report (default: api-sla-gate-report.json)",
    )
    run.add_argument(
        "--report-md",
        metavar="PATH",
        default="api-sla-gate-report.md",
        help="Where to write the Markdown report (default: api-sla-gate-report.md)",
    )
    run.add_argument(
        "--report-junit",
        metavar="PATH",
        default="api-sla-gate-report.xml",
        help="Where to write the JUnit XML report (default: api-sla-gate-report.xml)",
    )
    run.add_argument(
        "--step-summary",
        nargs="?",
        const="true",
        default="auto",
        type=_tri_state,
        help="Write the Markdown summary to $GITHUB_STEP_SUMMARY: auto (default, when set), "
        "true or false",
    )
    run.add_argument(
        "--pr-comment",
        nargs="?",
        const="true",
        default="false",
        type=_tri_state,
        help="Create or update one summary comment on the pull request (marker "
        f"{COMMENT_MARKER}); needs GITHUB_TOKEN with pull-requests: write",
    )
    run.add_argument("--quiet", action="store_true", help="Do not print the terminal report")
    return parser


def _run(args: argparse.Namespace, secrets: Secrets) -> int:
    config = load_config(args.config, base_url=args.base_url)
    # secrets collected while loading are shared so later messages can be redacted too
    secrets._values.update(config.secrets._values)
    result = run_gate(config)

    if not args.quiet:
        print(secrets.redact(reporters.get("terminal").render(result)))

    json_path = Path(args.report_json) if args.report_json else None
    md_path = Path(args.report_md) if args.report_md else None
    junit_path = Path(args.report_junit) if args.report_junit else None
    if json_path:
        write_report("json", result, json_path, secrets.redact)
    if md_path:
        write_report("markdown", result, md_path, secrets.redact)
    if junit_path:
        write_report("junit", result, junit_path, secrets.redact)
    markdown = secrets.redact(reporters.get("markdown").render(result))

    if args.step_summary is not False:
        wrote = append_step_summary(markdown)
        if args.step_summary is True and not wrote:
            print(
                "api-sla-gate: GITHUB_STEP_SUMMARY is not set; step summary skipped",
                file=sys.stderr,
            )

    if args.pr_comment:
        token = os.environ.get("GITHUB_TOKEN", "")
        repo = os.environ.get("GITHUB_REPOSITORY", "")
        pr = detect_pr_number()
        if not token or not repo:
            print(
                "api-sla-gate: --pr-comment needs GITHUB_TOKEN and GITHUB_REPOSITORY; skipped",
                file=sys.stderr,
            )
        elif pr is None:
            print("api-sla-gate: not a pull request run; PR comment skipped", file=sys.stderr)
        else:
            client = GitHubClient(token, os.environ.get("GITHUB_API_URL", "https://api.github.com"))
            try:
                action = upsert_pr_comment(client, repo, pr, markdown)
                print(f"api-sla-gate: PR comment {action} on #{pr}", file=sys.stderr)
            except GateError as exc:
                print(f"api-sla-gate: {secrets.redact(str(exc))}", file=sys.stderr)

    write_outputs(
        {
            "passed": "true" if result.passed else "false",
            "total-checks": str(result.total_checks),
            "failed-checks": str(result.failed_checks),
            "report-json": str(json_path) if json_path else "",
            "report-md": str(md_path) if md_path else "",
            "report-junit": str(junit_path) if junit_path else "",
        }
    )
    return EXIT_OK if result.passed else EXIT_FAILED


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    secrets = Secrets()
    try:
        return _run(args, secrets)
    except ConfigError as exc:
        print(f"api-sla-gate: config error: {secrets.redact(str(exc))}", file=sys.stderr)
        return EXIT_CONFIG
    except OSError as exc:
        print(f"api-sla-gate: {secrets.redact(str(exc))}", file=sys.stderr)
        return EXIT_CONFIG


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
