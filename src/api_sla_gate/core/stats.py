"""Percentile and summary statistics (pure Python).

Percentiles use the nearest-rank method: for n sorted values and percentile p (0 < p <= 100),
the rank is ceil(p / 100 * n) and the result is the value at that rank (1-based).
Every reported percentile is therefore an actually observed duration.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence

from .models import Sample, Stats


def percentile(values: Sequence[float], p: float) -> float:
    """Nearest-rank percentile. p is 0-100."""
    if not values:
        raise ValueError("percentile of an empty sequence")
    if not 0 <= p <= 100:
        raise ValueError(f"percentile must be between 0 and 100, got {p}")
    ordered = sorted(values)
    if p == 0:
        return ordered[0]
    rank = math.ceil(p / 100.0 * len(ordered))
    return ordered[min(max(rank, 1), len(ordered)) - 1]


def compute_stats(samples: Iterable[Sample]) -> Stats:
    items = list(samples)
    count = len(items)
    errors = sum(1 for s in items if not s.ok)
    if count == 0:
        return Stats(0, 0, 0.0, 0.0, None, None, None, None, None, None, None)
    durations = [s.duration_ms for s in items]
    error_rate = errors / count
    return Stats(
        count=count,
        errors=errors,
        error_rate=error_rate,
        availability=1.0 - error_rate,
        min_ms=min(durations),
        avg_ms=sum(durations) / count,
        p50_ms=percentile(durations, 50),
        p90_ms=percentile(durations, 90),
        p95_ms=percentile(durations, 95),
        p99_ms=percentile(durations, 99),
        max_ms=max(durations),
    )


def group_by_endpoint(samples: Iterable[Sample]) -> dict[str, list[Sample]]:
    groups: dict[str, list[Sample]] = {}
    for s in samples:
        groups.setdefault(s.endpoint, []).append(s)
    return groups
