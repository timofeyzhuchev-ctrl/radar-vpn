"""Calendar-day summaries for the operator. No identifiers, links or free text."""
import asyncio
from collections import Counter
from datetime import datetime, timedelta, timezone
import logging
import time

ZONE = timezone(timedelta(hours=3))
KEY = "daily-v1"
DAYS = 7
PROBE = {"ip", "dns", "udp_dns", "youtube", "download", "core", "startup"}
TELEGRAM = {"searches", "start_sent", "first_verified", "timeout", "error", "flood",
            "menu", "no_response", "ambiguous_response", "no_verified_nodes"}
FIELDS = ({"source_ok", "source_error", "source_empty", "source_partial",
           "source_expired", "source_exhausted", "probe_ok", "probe_other",
           "probe_timeout", "cycle_error", "gemini_error", "storage_error"}
          | {"probe_" + k for k in PROBE} | {"tg_" + k for k in TELEGRAM})


class Calendar:
    def __init__(self):
        self.days = {}
        self.saved = None
        self.storage_error = False

    def today(self):
        now = int(time.time())
        date = datetime.fromtimestamp(now, ZONE).date()
        day = date.isoformat()
        if day not in self.days:
            self.days[day] = Counter()
            oldest = (date - timedelta(days=DAYS)).isoformat()
            self.days = {k: v for k, v in self.days.items() if oldest <= k <= day}
        return day

    def add(self, key, n=1):
        if key in FIELDS and type(n) is int and n > 0:
            self.days[self.today()][key] += n

    def probe(self, error):
        if error is None:
            self.add("probe_ok")
        elif error in PROBE:
            self.add("probe_" + error)
        elif error in {"TimeoutError", "ReadTimeout", "ConnectTimeout", "WriteTimeout"}:
            self.add("probe_timeout")
        else:
            self.add("probe_other")

    def snapshot(self):
        self.today()
        return {day: dict(stats) for day, stats in self.days.items()}

    def restore(self, data):
        date = datetime.fromtimestamp(time.time(), ZONE).date()
        for i in range(DAYS + 1):
            day = (date - timedelta(days=i)).isoformat()
            raw = data.get(day) if isinstance(data, dict) else None
            if isinstance(raw, dict):
                self.days.setdefault(day, Counter()).update({
                    k: n for k, n in raw.items()
                    if k in FIELDS and type(n) is int and 0 < n < 2**63
                })

    def reports(self):
        today = self.today()
        rows = []
        for day in sorted(self.days, reverse=True):
            stats = self.days[day]
            reasons = {k: n for k, n in stats.items() if k not in {
                "probe_ok", "source_ok", "tg_searches", "tg_start_sent", "tg_first_verified"
            }}
            rows.append(dict(day=day, closed=day != today, counts=dict(stats),
                             issues=sorted(reasons, key=lambda k: (-reasons[k], k))))
        return dict(rows=rows, storageError=self.storage_error)

    async def flush(self, save):
        snapshot = self.snapshot()
        if snapshot == self.saved:
            return
        try:
            await asyncio.wait_for(save(KEY, snapshot), 8)
        except Exception:
            self.storage_error = True
            logging.warning("radar daily_save_failed")
        else:
            self.storage_error = False
            self.saved = snapshot

    async def worker(self, store):
        # Retry initial reads before writing, so a temporary outage cannot erase history.
        loaded = False
        try:
            while True:
                if not loaded:
                    try:
                        data = await asyncio.wait_for(store.read(KEY), 8)
                        if store.remote is not None and not store.shared:
                            raise ValueError()
                        self.restore(data)
                        loaded = True
                    except Exception:
                        self.storage_error = True
                        logging.warning("radar daily_read_failed")
                if loaded:
                    await self.flush(store.save)
                # UTC+3 has no daylight saving. Wake at midnight even on an idle server.
                await asyncio.sleep(min(300, 86400 - (time.time() + 10800) % 86400))
        finally:
            if loaded:
                await self.flush(store.save)


calendar = Calendar()
