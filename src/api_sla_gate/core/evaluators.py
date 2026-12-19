"""SLA rule evaluators and their registry."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from .models import SLABudget, Stats
from .registry import Registry


@runtime_checkable
class Evaluator(Protocol):
    """Checks one rule. Returns a breach message, or None when the rule holds."""

    @property
    def id(self) -> str: ...

    def check(self, stats: Stats, budget: SLABudget) -> str | None: ...


def _fmt_ms(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f} ms"


def _fmt_pct(value: float) -> str:
    return f"{value * 100:.2f} %"


@dataclass(frozen=True)
class LatencyEvaluator:
    """Upper bound on one latency statistic (p50/p90/p95/p99/max/avg)."""

    id: str
    label: str

    def check(self, stats: Stats, budget: SLABudget) -> str | None:
        limit = getattr(budget, self.id)
        if limit is None:
            return None
        actual = getattr(stats, self.id)
        if actual is None:
            return None
        if actual > limit:
            return f"{self.label} {_fmt_ms(actual)} exceeds {_fmt_ms(limit)}"
        return None


@dataclass(frozen=True)
class MaxErrorRateEvaluator:
    id: str = "max_error_rate"

    def check(self, stats: Stats, budget: SLABudget) -> str | None:
        limit = budget.max_error_rate
        if limit is None or stats.count == 0:
            return None
        if stats.error_rate > limit:
            return (
                f"error rate {_fmt_pct(stats.error_rate)} ({stats.errors}/{stats.count}) "
                f"exceeds {_fmt_pct(limit)}"
            )
        return None


@dataclass(frozen=True)
class MinAvailabilityEvaluator:
    id: str = "min_availability"

    def check(self, stats: Stats, budget: SLABudget) -> str | None:
        limit = budget.min_availability
        if limit is None or stats.count == 0:
            return None
        if stats.availability < limit:
            return (
                f"availability {_fmt_pct(stats.availability)} "
                f"({stats.count - stats.errors}/{stats.count}) is below {_fmt_pct(limit)}"
            )
        return None


@dataclass(frozen=True)
class MinSamplesEvaluator:
    id: str = "min_samples"

    def check(self, stats: Stats, budget: SLABudget) -> str | None:
        if stats.count < budget.min_samples:
            return f"only {stats.count} sample(s) recorded, min_samples is {budget.min_samples}"
        return None


evaluators: Registry[Evaluator] = Registry("evaluator")
evaluators.register_all(
    [
        LatencyEvaluator("p50_ms", "p50"),
        LatencyEvaluator("p90_ms", "p90"),
        LatencyEvaluator("p95_ms", "p95"),
        LatencyEvaluator("p99_ms", "p99"),
        LatencyEvaluator("max_ms", "max"),
        LatencyEvaluator("avg_ms", "avg"),
        MaxErrorRateEvaluator(),
        MinAvailabilityEvaluator(),
        MinSamplesEvaluator(),
    ]
)


def register_evaluator(evaluator: Evaluator, *, replace: bool = False) -> Evaluator:
    """Register a custom SLA rule (an object with id and check(stats, budget))."""
    return evaluators.register(evaluator, replace=replace)
