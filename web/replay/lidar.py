"""ARCHIVE's lidar scans, prepared by the build: where each lidar scanned from,
and every PPI sweep's gates for the browser to draw (web/static/lidar.js), on
the map and in the scan window.

The files are read, the truck's rays placed and oriented, and the sweeps found
by the desktop's own code.
"""
import base64
import gzip
import json
import logging
from datetime import datetime
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)


def _floats(values) -> str:
    return base64.b64encode(np.ascontiguousarray(values, dtype="<f4").tobytes()).decode()


def sweep(scan) -> dict:
    """One sweep as the browser draws it: per ray, where it was measured from
    and where it pointed; per gate, the fields as the file has them."""
    rays, idx = scan.source, np.asarray(scan.indices, dtype=int)
    ranges = np.asarray(rays.distance_m, dtype=float)
    if ranges.ndim != 1:
        raise ValueError("a range axis that changes from ray to ray")
    listed = lambda values, places: [None if v != v else round(v, places)
                                     for v in np.asarray(values, float)[idx].tolist()]
    fields = {}
    for name, field in rays.fields.items():
        data = np.ma.masked_invalid(np.asarray(field["data"], dtype=np.float32)[idx])
        fields[name] = {"units": str(field.get("units", "")), "data": _floats(data.filled(np.nan))}
    placed = rays.ground_geometry_valid[idx]
    return {"range": np.round(ranges, 2).tolist(), "az": listed(rays.azimuth_deg, 3),
            "el": listed(rays.elevation_deg, 3), "lat": listed(rays.latitude, 6),
            "lon": listed(rays.longitude, 6), "placed": [bool(v) for v in placed], "fields": fields}


def _hex(cmap) -> list:
    return [[int(round(255 * c)) for c in cmap(i / 255)[:3]] for i in range(256)]


def build_lidar(out: Path, site: str, tracks: dict, start: datetime, end: datetime) -> None:
    """lidar.json and lidar/<sweep>.json.gz for the sweeps from start to end.
    ``tracks`` is each vehicle's observations (the truck's rays are placed
    from its own)."""
    from matplotlib import colormaps

    import settings
    from archive import combined
    from core import lidar_scans
    from core.geo import haversine_km
    from settings import code_providers
    from ui.app.main_window_lidar import MainWindowLidarMixin
    from ui.map.radar_colormaps import radar_colormaps
    from ui.controls.radar_controls import NEXRAD_SITES

    found = [f for _, f in code_providers.every_hook(
        settings.SETTINGS, "archive_lidar", archive_time=start, parent=None)]
    found += [d.lidar for _, d in code_providers.every_hook(
        settings.SETTINGS, "archive_drawer", archive_time=start, parent=None)
        if getattr(d, "lidar", None) is not None]
    fetcher = combined.lidar(found, parent=None)
    if fetcher is None:
        raise RuntimeError("no provider in storm.toml has lidar scans")
    parts = getattr(fetcher, "parts", [fetcher])

    folder = out / "lidar"
    folder.mkdir(parents=True, exist_ok=True)
    radar = next(((lat, lon) for sid, _, lat, lon in NEXRAD_SITES if sid == site), None)
    locations, written = [], set()
    for part in parts:
        # the fetcher's own steps, on this thread
        part.set_truck_track(lambda p=part: tracks.get(p.track_vehicle, []))
        assets: dict = {}
        part.assets_ready.connect(assets.update)
        part.error.connect(lambda message: log.error("lidar: %s", message))
        part._do_fetch()
        by_instrument: dict = {}
        for source in part.sources:
            by_instrument.setdefault(source.instrument, []).extend(assets.get(source.platform_id) or [])
        for instrument, wanted in by_instrument.items():
            files: list = []
            keep = lambda _instrument, rays, into=files: into.append(rays)
            part.file_ready.connect(keep)
            part._load_files(instrument, wanted, True)
            part.file_ready.disconnect(keep)
            scans = lidar_scans.timeline(files, start, end)
            source = next(s for s in part.sources if s.instrument == instrument)
            place = None
            if not source.mobile and files:
                place = {"lat": float(files[0].latitude[0]), "lon": float(files[0].longitude[0])}
            stops, unplaced = lidar_scans.locations(instrument, scans, place)
            if unplaced:
                log.warning("lidar %s: %d sweep(s) with no position", instrument, unplaced)
            log.info("lidar %s: %d sweeps from %d places", instrument, len(scans), len(stops))
            name = source.name or instrument
            marker = source.marker or instrument
            for stop in stops:
                title = f"{name} · {stop.place or f'stop {stop.number} of {len(stops)}'}"
                position = f"{title} ({stop.lat:.3f}, {stop.lon:.3f})"
                distance = (f", {haversine_km(stop.lat, stop.lon, *radar):.0f} km from {site}"
                            if radar else "")
                spans = lidar_scans.periods(stop.scans)
                heading = MainWindowLidarMixin._lidar_heading_text(stop)
                n = len(stop.scans)
                scanned = f"{lidar_scans.describe_periods(spans)} · {n} PPI scan{'s' if n != 1 else ''}"
                sweeps = []
                for scan in stop.scans:
                    token = f"{instrument}-{int(scan.start.timestamp() * 1000)}"
                    (folder / f"{token}.json.gz").write_bytes(gzip.compress(
                        json.dumps(sweep(scan), separators=(",", ":")).encode(), 6, mtime=0))
                    written.add(f"{token}.json.gz")
                    sweeps.append({"token": token, "start": scan.start.timestamp(), "end": scan.end.timestamp(),
                                   "describe": scan.describe()})
                provenance = next((s.source.provenance for s in stop.scans
                                   if s.source.provenance.get("heading_missing_in_file")
                                   or s.source.provenance.get("north_referenced") is False), None)
                locations.append({
                    "key": stop.key, "lat": stop.lat, "lon": stop.lon,
                    "label": f"{marker} {stop.number}" if source.mobile else marker,
                    "title": title, "short": position,
                    "hover": f"{title}\n{scanned}\n{heading}",
                    "details": f"{position}{distance}\n{scanned}\n{heading}\nClick to center the map on it",
                    "heading": heading,
                    # an amber or red mark beside the name, as the desktop's drawer
                    "notice": None if provenance is None else {
                        "estimated": bool(provenance.get("heading_missing_in_file")),
                        "text": str(provenance.get("azimuth_reference", ""))},
                    "spans": [[a.timestamp(), b.timestamp()] for a, b in spans],
                    "scans": sweeps})
    if not locations:
        raise RuntimeError("no lidar sweeps in the window")
    for stale in folder.glob("*.json.gz"):
        if stale.name not in written:
            stale.unlink()
    (out / "lidar.json").write_text(json.dumps(
        {"locations": locations,
         "colors": {"velocity": _hex(radar_colormaps()["nws_vel"]), "other": _hex(colormaps["viridis"])}},
        separators=(",", ":")), encoding="utf-8")
