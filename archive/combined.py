"""Several providers' ARCHIVE instruments behind one object: a team's own
lidar (the archive_lidar hook) beside a provider drawer's (NSSL's), and
their wind profiles (archive_wind_profiles) likewise. The window talks to
one lidar fetcher and one wind-profile fetcher (ui/app/main_window_lidar.py,
main_window_instruments.py); these give it that, routing each lidar's
requests to the fetcher it came from.

lidar() / wind_profiles() hand back None for none and the fetcher itself
for one, so a single provider is used exactly as before. A lidar instrument
or wind-profile id two providers both use is kept for the first and logged.
"""
from __future__ import annotations

import functools
import logging
import threading

from core.events import Event

log = logging.getLogger(__name__)


def lidar(parts: list):
    parts = [p for p in parts if p is not None]
    if len(parts) < 2:
        return parts[0] if parts else None
    return CombinedLidar(parts)


def wind_profiles(parts: list):
    parts = [p for p in parts if p is not None]
    if len(parts) < 2:
        return parts[0] if parts else None
    return CombinedWinds(parts)


def _description(parts) -> str:
    return "; ".join(dict.fromkeys(d for d in (str(getattr(p, "description", "") or "") for p in parts) if d))


def _owners(parts, key) -> dict:
    """instrument -> the part whose sources name it (the first, on a clash)."""
    owners = {}
    for part in parts:
        for source in getattr(part, "sources", ()):
            name = key(source)
            if name in owners and owners[name] is not part:
                log.warning("Lidar %s is offered by two providers; the first is used", name)
                continue
            owners.setdefault(name, part)
    return owners


class CombinedLidar:
    """Several lidar fetchers (ArchiveRawLidarFetcher's interface) as one."""
    EVENTS = ("assets_ready", "sites_ready", "file_ready", "large_file", "instrument_loaded", "survey_done", "error",)

    def __init__(self, parts: list):
        self.assets_ready = Event()
        self.sites_ready = Event()
        self.file_ready = Event()
        self.large_file = Event()
        self.instrument_loaded = Event()
        self.survey_done = Event()
        self.error = Event()
        self.parts = list(parts)
        self._owner = _owners(self.parts, lambda s: s.instrument)
        self.sources = tuple(s for p in self.parts for s in p.sources if self._owner.get(s.instrument) is p)
        self.description = _description(self.parts)
        self._lock = threading.Lock()    # the parts answer from their own threads
        self._assets: dict = {}          # part -> its assets_ready, until every part has answered
        self._surveying: set = set()
        stares = [p.stares for p in self.parts if getattr(p, "stares", None) is not None]
        self.stares = stares[0] if len(stares) == 1 else CombinedStares(stares) if stares else None
        for part in self.parts:
            part.assets_ready.connect(functools.partial(self._on_assets, part))
            part.sites_ready.connect(self.sites_ready.emit)
            part.file_ready.connect(self.file_ready.emit)
            part.large_file.connect(self.large_file.emit)
            part.instrument_loaded.connect(self.instrument_loaded.emit)
            part.survey_done.connect(functools.partial(self._on_survey_done, part))
            part.error.connect(self.error.emit)

    def set_truck_track(self, source) -> None:
        """source(vehicle) -> that vehicle's observations; each part is
        placed on its own vehicle's track (its track_vehicle)."""
        for part in self.parts:
            if hasattr(part, "set_truck_track"):
                part.set_truck_track(lambda p=part: source(getattr(p, "track_vehicle", None)))

    def fetch(self) -> None:
        with self._lock:
            self._assets = {}
        for part in self.parts:
            part.fetch()

    def cancel(self) -> None:
        for part in self.parts:
            if hasattr(part, "cancel"):
                part.cancel()

    def _on_assets(self, source, found: dict) -> None:
        with self._lock:
            self._assets[source] = found
            if len(self._assets) < len(self.parts):
                return
            merged = {}
            for part in self.parts:                    # in provider order
                merged.update({k: v for k, v in self._assets[part].items() if k not in merged})
        self.assets_ready.emit(merged)

    def survey(self, assets_by_instrument: dict) -> None:
        """Each part surveys its own lidars; survey_done once all have."""
        with self._lock:
            self._surveying = set(self.parts)
        for part in self.parts:
            part.survey({k: v for k, v in assets_by_instrument.items() if self._owner.get(k) is part})

    def _on_survey_done(self, source) -> None:
        with self._lock:
            self._surveying.discard(source)
            if self._surveying:
                return
        self.survey_done.emit()

    def load_files(self, instrument: str, assets) -> None:
        part = self._owner.get(instrument)
        if part is not None:
            part.load_files(instrument, assets)


class CombinedStares:
    """Several lidar fetchers' stares (ArchiveLidarStareFetcher's interface) as one."""
    EVENTS = ("found", "ready", "failed", "progress",)

    def __init__(self, parts: list):
        self.found = Event()
        self.ready = Event()
        self.failed = Event()
        self.progress = Event()
        self.parts = list(parts)
        self._owner = _owners(self.parts, lambda s: s.instrument)
        self.sources = tuple(s for p in self.parts for s in p.sources if self._owner.get(s.instrument) is p)
        self._lock = threading.Lock()
        self._found: dict = {}
        for part in self.parts:
            part.found.connect(functools.partial(self._on_found, part))
            part.ready.connect(self.ready.emit)
            part.failed.connect(self.failed.emit)
            if hasattr(part, "progress"):
                part.progress.connect(self.progress.emit)

    def name(self, instrument: str) -> str:
        part = self._owner.get(instrument)
        return part.name(instrument) if part is not None else instrument

    def fetch(self) -> None:
        with self._lock:
            self._found = {}
        for part in self.parts:
            part.fetch()

    def cancel(self) -> None:
        for part in self.parts:
            part.cancel()

    def load(self, instrument: str) -> None:
        part = self._owner.get(instrument)
        if part is not None:
            part.load(instrument)

    def _on_found(self, source, found: dict) -> None:
        with self._lock:
            self._found[source] = found
            if len(self._found) < len(self.parts):
                return
            merged = {}
            for part in self.parts:
                merged.update({k: v for k, v in self._found[part].items() if k not in merged})
        self.found.emit(merged)


class CombinedWinds:
    """Several wind-profile fetchers (ArchiveClampsWindFetcher's interface)
    as one: a fetch asks every part and answers once all have, with every
    part's sets, or the errors when none had any."""
    EVENTS = ("sets_ready", "error",)

    def __init__(self, parts: list):
        self.sets_ready = Event()
        self.error = Event()
        self.parts = list(parts)
        self.description = _description(self.parts)
        self._owner: dict = {}                  # platform id -> the part whose set it is
        self._waiting: set = set()
        self._results: dict = {}
        self._errors: list = []
        self._lock = threading.Lock()
        for part in self.parts:
            part.sets_ready.connect(functools.partial(self._on_sets, part))
            part.error.connect(functools.partial(self._on_error, part))

    @property
    def sets(self):
        """Every part's sets, or None until every part has loaded."""
        loaded = [p.sets for p in self.parts]
        if any(s is None for s in loaded):
            return None
        merged = {}
        for found in loaded:
            merged.update({k: v for k, v in found.items() if k not in merged})
        return merged

    def is_loading(self) -> bool:
        return bool(self._waiting) or any(p.is_loading() for p in self.parts)

    def source_name(self, platform_id: str) -> str:
        part = self._owner.get(platform_id, self.parts[0])
        return part.source_name(platform_id)

    def fetch(self) -> bool:
        with self._lock:
            if self._waiting:
                return False                    # this round's answer is coming
            self._waiting = set(self.parts)
            self._results, self._errors = {}, []
        for part in self.parts:
            part.fetch()
        return True

    def _on_sets(self, part, sets: dict) -> None:
        with self._lock:
            for platform_id, found in sets.items():
                if platform_id in self._results:
                    log.warning("Wind profiles %s are offered by two providers; the first is used", platform_id)
                    continue
                self._results[platform_id] = found
                self._owner[platform_id] = part
        self._answered(part)

    def _on_error(self, part, msg: str) -> None:
        with self._lock:
            self._errors.append(msg)
        self._answered(part)

    def _answered(self, part) -> None:
        with self._lock:
            if part not in self._waiting:
                return
            self._waiting.discard(part)
            if self._waiting:
                return
            results, errors = dict(self._results), list(self._errors)
        if results or not errors:
            self.sets_ready.emit(results)
        else:
            self.error.emit("; ".join(dict.fromkeys(errors)))
