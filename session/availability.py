"""Qt-free archive availability scanner and case-finder helpers (plan step 8)."""
from __future__ import annotations

import logging
import threading
import time
from datetime import date, datetime, timezone

from archive.catalog import (
    AvailabilityIndex,
    INSTRUMENTS,
    RECORDED,
    ScanCanceled,
    VEHICLES,
    campaign_years,
    platforms_by_site,
)
from core import perf_log
from core.events import Event

log = logging.getLogger(__name__)

FIRST_YEAR = 1999


def dates_by_site(snapshot, sites) -> dict[str, frozenset[date]]:
    """Every date with data for each site (all of the site's products)."""
    if snapshot is None:
        return {}
    return {
        site: frozenset(
            d for p in plats for d in getattr(snapshot.platforms.get(p.platform_id), "dates", ())
        )
        for site, plats in sites.items()
    }


def match_dates(by_site, chosen=(), require_all: bool = True, years=None, months=(), campaign_years=None):
    """Dates that pass every filter."""
    pools = [by_site.get(s, frozenset()) for s in chosen] or list(by_site.values())
    if not pools:
        return frozenset()
    dates = frozenset.intersection(*pools) if chosen and require_all else frozenset().union(*pools)
    return frozenset(
        d for d in dates
        if (years is None or years[0] <= d.year <= years[1])
        and (not months or d.month in months)
        and (campaign_years is None or d.year in campaign_years)
    )


def sites_on(day: date, by_site) -> list[str]:
    return sorted(s for s, dates in by_site.items() if day in dates)


def finder_schema(platforms=None) -> dict:
    """Static campaign & grouped site/family metadata for the case finder UI."""
    sites = platforms_by_site(platforms)
    by_group: dict[str, list[str]] = {}
    for site, plats in sites.items():
        by_group.setdefault(plats[0].group, []).append(site)
    order = [INSTRUMENTS, RECORDED, VEHICLES]
    headings = sorted(by_group, key=lambda g: (order.index(g) if g in order else len(order), g))
    groups = []
    for heading in headings:
        rows = []
        for site in sorted(by_group[heading]):
            rows.append({
                "site": site,
                "family": ", ".join(sorted({p.family for p in sites[site]})),
            })
        groups.append({"heading": heading, "sites": rows})
    campaigns = [[name, list(yrs)] for name, yrs in campaign_years().items()]
    return {
        "firstYear": FIRST_YEAR,
        "currentYear": datetime.now(timezone.utc).year,
        "campaigns": campaigns,
        "groups": groups,
    }


def snapshot_payload(snapshot, platforms=None) -> dict:
    """JSON representation of an ``AvailabilitySnapshot`` for browser state/SSE."""
    if snapshot is None:
        return {"checked": 0, "total": 0, "running": True, "dates": [], "bySite": {}}
    sites = platforms_by_site(platforms)
    by_site = dates_by_site(snapshot, sites)
    return {
        "checked": int(snapshot.checked),
        "total": int(snapshot.total),
        "running": bool(snapshot.checked < snapshot.total),
        "dates": sorted(d.isoformat() for d in snapshot.dates),
        "bySite": {site: sorted(d.isoformat() for d in dates) for site, dates in by_site.items()},
    }


class AvailabilityFeed:
    """Cancellable background catalog scanner without Qt (``Event`` based)."""

    EVENTS = ("updated",)

    def __init__(self, index: AvailabilityIndex | None = None):
        self.updated = Event()
        self._index = index or AvailabilityIndex()
        self._condition = threading.Condition()
        self._cancel = threading.Event()
        self._pending: int | None = None
        self._refresh_pending = False
        self._closed = False
        self._thread: threading.Thread | None = None

    @property
    def platforms(self):
        return self._index.platforms

    def request(self, generation: int, refresh: bool = False) -> None:
        with self._condition:
            if self._closed:
                return
            self._cancel.set()
            self._pending = generation
            self._refresh_pending |= refresh
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, daemon=True, name="archive-catalog-web")
                self._thread.start()
            self._condition.notify()

    def cancel(self) -> None:
        with self._condition:
            self._cancel.set()
            self._pending = None

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._cancel.set()
            self._pending = None
            self._condition.notify()

    def _run(self) -> None:
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._closed or self._pending is not None)
                if self._closed:
                    return
                generation, self._pending = self._pending, None
                refresh, self._refresh_pending = self._refresh_pending, False
                cancel = self._cancel = threading.Event()
            if refresh:
                self._index.clear()
            started, snapshot, outcome = time.perf_counter(), None, "done"
            try:
                for snapshot in self._index.scan(cancel):
                    if cancel.is_set():
                        outcome = "canceled"
                        break
                    self.updated.emit(generation, snapshot)
            except ScanCanceled:
                outcome = "canceled"
            except Exception as exc:  # noqa: BLE001
                outcome = f"failed: {exc}"
                log.exception("Archive date scan failed")
            finally:
                perf_log.event(
                    "catalog.scan",
                    ms=round((time.perf_counter() - started) * 1000),
                    outcome=outcome,
                    checked=getattr(snapshot, "checked", None),
                    total=getattr(snapshot, "total", None),
                    dates=len(snapshot.dates) if snapshot is not None else None,
                )
