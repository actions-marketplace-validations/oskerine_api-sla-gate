"""Report rendering: terminal, JSON and Markdown, plus a registry for custom reporters."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol, runtime_checkable

from .engine import format_ms
from .models import SLABudget
from .registry import Registry
from .runner import CheckResult, GateResult

COMMENT_MARKER = "<!-- api-sla-gate -->"


@runtime_checkable
class Reporter(Protocol):
    """Renders a gate result into text."""

    @property
    def id(self) -> str: ...

    def render(self, result: GateResult) -> str: ...


def _pct(value: float) -> str:
    return f"{value * 100:.2f}%"


def budget_text(budget: SLABudget | None) -> str:
    if budget is None:
        return "-"
    parts = []
    for name, value in budget.thresholds().items():
        if name in ("max_error_rate", "min_availability"):
            parts.append(f"{name}={_pct(value)}")
        else:
            parts.append(f"{name}<={value:g}")
    if budget.min_samples != 1:
        parts.append(f"min_samples={budget.min_samples}")
    return ", ".join(parts) or "-"


def headline(result: GateResult) -> str:
    status = "passed" if result.passed else "failed"
    return (
        f"{result.total_checks} check(s), {result.total_checks - result.failed_checks} passed, "
        f"{result.failed_checks} failed: gate {status}"
    )


def problems(check: CheckResult) -> list[str]:
    lines = []
    for f in check.assertion_failures:
        count = check.failure_counts.get((f.assertion, f.message), 1)
        measured = check.check.probes - check.check.warmup
        suffix = f" ({count}/{measured} probes)" if measured > 1 else ""
        lines.append(f"{f.assertion}: {f.message}{suffix}")
    if check.sla_breached:
        lines.extend(f"sla: {b.message}" for b in check.sla.breaches)
    return lines


class TerminalReporter:
    id = "terminal"

    def render(self, result: GateResult) -> str:
        header = ("check", "result", "n", "err", "p50", "p95", "p99", "max")
        rows = [
            (
                c.check.name,
                c.verdict.upper(),
                str(c.sla.overall.count),
                str(c.sla.overall.errors),
                format_ms(c.sla.overall.p50_ms),
                format_ms(c.sla.overall.p95_ms),
                format_ms(c.sla.overall.p99_ms),
                format_ms(c.sla.overall.max_ms),
            )
            for c in result.checks
        ]
        widths = [
            max(len(header[i]), *(len(r[i]) for r in rows)) if rows else len(header[i])
            for i in range(len(header))
        ]
        widths[0] = min(widths[0], 50)

        def line(cells: tuple[str, ...]) -> str:
            return "  ".join(
                (c[:w].ljust(w) if i == 0 else c.rjust(w))
                for i, (c, w) in enumerate(zip(cells, widths, strict=True))
            ).rstrip()

        out = [line(header), "  ".join("-" * w for w in widths)]
        out.extend(line(r) for r in rows)
        for c in result.checks:
            issues = problems(c)
            if issues:
                out.append("")
                out.append(f"{c.check.name} ({c.check.method} {c.check.display_url}):")
                out.extend(f"  - {p}" for p in issues)
        out.append("")
        out.append(headline(result))
        out.append("latencies in ms; percentiles use the nearest-rank method")
        return "\n".join(out)


class JsonReporter:
    id = "json"

    def render(self, result: GateResult) -> str:
        payload = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        payload.update(result.to_dict())
        return json.dumps(payload, indent=2) + "\n"


def _md(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


class MarkdownReporter:
    """Markdown table for job summaries, pull request comments and report files."""

    id = "markdown"

    def render(self, result: GateResult) -> str:
        icon = "passed" if result.passed else "failed"
        lines = [
            f"## API SLA gate: {icon}",
            "",
            headline(result) + ".",
            "",
            "| Check | Result | n | Errors | p50 | p95 | p99 | Max | Error rate | Budget |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
        ]
        for c in result.checks:
            s = c.sla.overall
            lines.append(
                f"| {_md(c.check.name)} | {'PASS' if c.passed else 'FAIL'} | {s.count} | "
                f"{s.errors} | {format_ms(s.p50_ms)} | {format_ms(s.p95_ms)} | "
                f"{format_ms(s.p99_ms)} | {format_ms(s.max_ms)} | {_pct(s.error_rate)} | "
                f"{_md(budget_text(c.check.budget))} |"
            )
        failed = [c for c in result.checks if not c.passed]
        if failed:
            lines.extend(["", "### Failures", ""])
            for c in failed:
                lines.append(
                    f"- **{_md(c.check.name)}** ({c.check.method} {_md(c.check.display_url)})"
                )
                lines.extend(f"  - {_md(p)}" for p in problems(c))
        lines.extend(["", "_Latencies in ms; percentiles use the nearest-rank method._", ""])
        return "\n".join(lines)


class JunitReporter:
    """JUnit XML for CI test reporters (one test case per check)."""

    id = "junit"

    def render(self, result: GateResult) -> str:
        duration = f"{result.duration_ms / 1000:.3f}"
        totals = {
            "tests": str(result.total_checks),
            "failures": str(result.failed_checks),
            "errors": "0",
            "time": duration,
        }
        root = ET.Element("testsuites", {"name": "api-sla-gate", **totals})
        suite = ET.SubElement(root, "testsuite", {"name": "api-sla-gate", **totals})
        for check in result.checks:
            elapsed = sum(sample.duration_ms for sample in check.samples) / 1000
            case = ET.SubElement(
                suite,
                "testcase",
                {
                    "classname": "api-sla-gate",
                    "name": check.check.name,
                    "time": f"{elapsed:.3f}",
                },
            )
            if not check.passed:
                issues = problems(check)
                failure = ET.SubElement(
                    case,
                    "failure",
                    {
                        "message": "; ".join(issues) or "Check failed",
                        "type": "AssertionError" if check.assertion_failures else "SLABreach",
                    },
                )
                failure.text = "\n".join(
                    [f"{check.check.method} {check.check.display_url}", *issues]
                )
        ET.indent(root, space="  ")
        return (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            + ET.tostring(root, encoding="unicode")
            + "\n"
        )


reporters: Registry[Reporter] = Registry("reporter")
reporters.register_all([TerminalReporter(), JsonReporter(), MarkdownReporter(), JunitReporter()])


def register_reporter(reporter: Reporter, *, replace: bool = False) -> Reporter:
    """Register a custom reporter (an object with id and render(result))."""
    return reporters.register(reporter, replace=replace)


def write_report(
    reporter_id: str,
    result: GateResult,
    path: str | Path,
    redact: Callable[[str], str] | None = None,
) -> Path:
    target = Path(path)
    if target.parent and not target.parent.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
    text = reporters.get(reporter_id).render(result)
    if callable(redact):
        text = redact(text)
    target.write_text(text, encoding="utf-8")
    return target
