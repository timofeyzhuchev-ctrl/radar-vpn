"""Bounded live check from a clean runner. Never export profiles or print node data."""
import asyncio
import time

from backend import cascade
from tools.catalog_check import SERVICES, fetch


def now():
    return int(time.time())


async def snapshot():
    results = await asyncio.gather(
        *(asyncio.to_thread(fetch, name) for name in SERVICES), return_exceptions=True
    )
    rows = {}
    for result in results:
        if not isinstance(result, dict):
            continue
        ttl = result.get("ttl")
        if type(ttl) is not int or ttl <= 0:
            continue
        for row in result["servers"]:
            if not cascade.eligible(row, now()):
                continue
            if cascade.expiry(row, ttl) < now() + cascade.MIN_VALID:
                continue
            if row["checked"] > rows.get(row["id"], {}).get("checked", 0):
                rows[row["id"]] = row
    return list(rows.values())


async def check(direction):
    inventory = await snapshot()
    exporter = cascade.Exporter(lambda: inventory, now, lambda: 360, "https://example.invalid")
    filters = cascade.selection({"direction": direction})
    options = cascade.pairs(exporter.fresh(), filters)
    if not options:
        print(direction, "no_pair" if inventory else "no_eligible_rows")
        return False
    pair = options[0]
    # Only two live attempts. Refresh both measurements before the second.
    for attempt in range(cascade.MAX_ATTEMPTS):
        try:
            result = await cascade.verify(*pair)
        except cascade.CheckFailure as exc:
            print(direction, attempt + 1, exc.stage, exc.reason or "failed",
                  "elapsed_ms", exc.timings)
            if exc.stage == "baseline" or attempt + 1 == cascade.MAX_ATTEMPTS:
                return False
            exporter.reject(tuple(map(cascade.stamp, pair)), isinstance(exc, cascade.EntryFailure))
            inventory = await snapshot()
            candidates = cascade.pairs(exporter.fresh(), filters)
            todo = [(p, tuple(map(cascade.stamp, p))) for p in candidates]
            backup = exporter.standby(todo, pair)
            if not backup:
                print(direction, "no_backup")
                return False
            pair = backup[0]
            continue
        print(direction, attempt + 1, "elapsed_ms", result.get("timings", {}))
        current = {cascade.stamp(r) for r in await snapshot()}
        if not all(cascade.stamp(r) in current for r in pair):
            print(direction, "catalogue_changed")
            return False
        print(direction, "verified", pair[0]["country"], pair[1]["country"],
              "Mbps", float(result["mbps"]), "ms", int(result["latency"]))
        return True


async def main():
    # Run both even if the first route was not confirmed.
    outcomes = [await check(direction) for direction in ("from_ru", "to_ru")]
    if not all(outcomes):
        print("::warning::Public routes not both confirmed. No release or direct fallback.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        raise SystemExit("Public measurement unavailable") from None
