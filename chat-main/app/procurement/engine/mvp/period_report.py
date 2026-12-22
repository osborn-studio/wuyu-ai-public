"""Read-only, per-batch procurement classification shared by UI and dispatch."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from typing import Callable, Sequence

if __package__:
    from .task_mvp import Anomaly, DailyDetail, normalize_store
else:
    from task_mvp import Anomaly, DailyDetail, normalize_store


def _cents(value: float | int | Decimal | None) -> int:
    return int(Decimal(str(value or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) * 100)


def build_period_report(
    daily: Sequence[DailyDetail],
    items: Sequence[Anomaly],
    canonical_name: Callable[[str], str] = normalize_store,
) -> dict[str, object]:
    """Classify stores by the net difference of the *whole* selected period."""
    stores: dict[str, dict[str, object]] = {}
    daily_issues: dict[str, list[dict[str, object]]] = defaultdict(list)
    for row in daily:
        key = normalize_store(canonical_name(row.store_name))
        if not key:
            continue
        store = stores.setdefault(key, {
            "key": key,
            "name": row.store_name,
            "netDifferenceCents": 0,
            "itemCount": 0,
            "issues": [],
        })
        difference = _cents(row.difference)
        store["netDifferenceCents"] += difference
        if difference:
            daily_issues[key].append({
                "date": row.date,
                "product": "每日汇总",
                "differenceCents": difference,
            })

    for row in items:
        key = normalize_store(canonical_name(row.store_name))
        difference = _cents(row.difference)
        if not key or not difference:
            continue
        if key not in stores:
            raise ValueError(f"逐项差异门店未出现在每日明细中: {row.store_name}")
        store = stores[key]
        store["itemCount"] += 1
        store["issues"].append({
            "date": row.date,
            "product": row.system_product or row.supplier_product or "未注明商品",
            "systemProduct": row.system_product,
            "supplierProduct": row.supplier_product,
            "differenceCents": difference,
        })

    counts = {"candidate": 0, "offset": 0, "no_difference": 0}
    result_stores = []
    for key, store in stores.items():
        net = store["netDifferenceCents"]
        item_count = store["itemCount"]
        category = "candidate" if net else ("offset" if item_count else "no_difference")
        store["category"] = category
        if net and not item_count:
            store["issues"] = daily_issues[key]
        counts[category] += 1
        result_stores.append(store)
    result_stores.sort(key=lambda row: (row["category"], row["name"]))
    return {
        "totalStores": len(result_stores),
        "candidateStores": counts["candidate"],
        "noDifferenceStores": counts["no_difference"],
        "offsetStores": counts["offset"],
        "stores": result_stores,
    }
