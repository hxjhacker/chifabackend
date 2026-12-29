from __future__ import annotations

import json
from collections import Counter, defaultdict

from sqlalchemy import text
from sqlmodel import Session

from app.db import engine
from app.services.city_registry import resolve_city


def main() -> None:
    rows = []
    with Session(engine) as session:
        result = session.execute(
            text(
                """
                SELECT id::text AS order_id, city, shipping_city, city_key, carrier
                FROM orders
                ORDER BY created_at DESC
                """
            )
        ).mappings()
        rows = list(result)

    raw_counter: Counter[str] = Counter()
    unmatched: Counter[str] = Counter()
    by_carrier = defaultdict(lambda: {"matched": 0, "unmatched": 0})
    samples: list[dict[str, str]] = []

    for row in rows:
        raw_city = str(row.get("shipping_city") or row.get("city") or "").strip()
        if not raw_city:
            continue
        raw_counter[raw_city] += 1
        resolved = resolve_city(raw_city)
        carrier = str(row.get("carrier") or "").strip() or "meta_livraison"
        if resolved.get("matched"):
            by_carrier[carrier]["matched"] += 1
            continue
        by_carrier[carrier]["unmatched"] += 1
        unmatched[raw_city] += 1
        if len(samples) < 50:
            samples.append(
                {
                    "order_id": str(row.get("order_id") or ""),
                    "carrier": carrier,
                    "city_raw": raw_city,
                    "city_key": str(row.get("city_key") or ""),
                    "suggestions": ", ".join(resolved.get("suggestions") or []),
                }
            )

    summary = {
        "total_orders": len(rows),
        "distinct_raw_cities": len(raw_counter),
        "top_raw_cities": raw_counter.most_common(100),
        "carrier_compatibility": dict(by_carrier),
        "unmatched_distinct": len(unmatched),
        "unmatched_top": unmatched.most_common(100),
        "unmatched_samples": samples,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
