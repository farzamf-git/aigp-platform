"""Read the cost rollup's v2 cost rows (``usage-cost-daily`` partition) for the cost screens and the automatic pause.

The rollup (cost_rollup) owns the rows; this module only reads and sums them. Every amount is an estimate at list
price. A row that is not v2 is skipped. No v2 row for a day is Unknown (None), never 0.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from aigp_console_api.cost_rollup.contracts import UsageCostRecord

V2 = "aigp.console.usage-cost-daily.v2"
PLATFORM_REF = "aigp"  # the AIGP platform line's use_case_ref
LABEL = "estimate, list price"


def rows(state, use_case_ref: str | None = None) -> list[UsageCostRecord]:
    """Every v2 row, or one use case's (``"aigp"``: the platform line); other schema versions are skipped."""
    return [row for row in getattr(state, "usage_cost_daily", {}).values()
            if getattr(row, "schema_version", None) == V2 and use_case_ref in (None, row.use_case_ref)]


def total(found, start: date, end: date) -> Decimal | None:
    """Sum of ``total_usd`` of the rows from ``start`` to ``end`` (both included); None when no row is in range."""
    inside = [row.total_usd for row in found if start <= row.day <= end]
    return sum(inside, Decimal(0)) if inside else None


def as_of(found) -> datetime | None:
    """The latest ``computed_at`` of the rows."""
    return max((row.computed_at for row in found), default=None)


class StateCostRows:
    """This month's and today's cost of a use case from the v2 rows (the automatic pause's ``CostRead``). A use
    case with no v2 row for today is Unknown (None) on both, so it never pauses."""

    def __init__(self, state, today: Callable[[], date] | None = None) -> None:
        self._state, self._today = state, today or (lambda: datetime.now(UTC).date())

    def _today_rows(self, use_case_ref: str):
        found, day = rows(self._state, use_case_ref), self._today()
        return found, day, any(row.day == day for row in found)

    def __call__(self, use_case_ref: str) -> Decimal | None:
        found, day, seen = self._today_rows(use_case_ref)
        return total(found, day.replace(day=1), day) if seen else None

    def today(self, use_case_ref: str) -> Decimal | None:
        found, day, seen = self._today_rows(use_case_ref)
        return total(found, day, day) if seen else None


def recent_total(state, use_case_ref: str, today: date, days: int) -> Decimal | None:
    """The use case's cost over the ``days`` days ending today; None when no v2 row is in range."""
    return total(rows(state, use_case_ref), today - timedelta(days=days - 1), today)


__all__ = ["LABEL", "PLATFORM_REF", "V2", "StateCostRows", "as_of", "recent_total", "rows", "total"]
