"""v2 cost rows (the producer's real ``UsageCostRecord``) for the cost screen tests."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

from aigp_console_api.cost_rollup.contracts import CostComponent, UsageCostRecord


def row(ref: str, day: date, model: str = "1.0", runtime: str | None = "0.5", spoke: str | None = None,
        computed_at: datetime | None = None) -> UsageCostRecord:
    """One v2 row; ``runtime=None`` makes the runtime component Unknown (left out of total_usd)."""
    start = datetime.combine(day, time(), tzinfo=UTC)
    parts = {CostComponent.model: Decimal(model), CostComponent.runtime: None if runtime is None else Decimal(runtime)}
    return UsageCostRecord(use_case_ref=ref, spoke_ref=spoke, day=day, window_start=start,
                           window_end=start + timedelta(days=1), components=parts,
                           total_usd=sum((value for value in parts.values() if value is not None), Decimal(0)),
                           unknown=[name for name, value in parts.items() if value is None],
                           computed_at=computed_at or start + timedelta(hours=23))


def table(*rows) -> dict:
    """The ``usage_cost_daily`` mapping of the Console state."""
    return {item.sort_key: item for item in rows}
