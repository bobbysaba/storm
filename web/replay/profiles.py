"""ARCHIVE's profiles, prepared by the build: the lidars' wind profiles for the
browser to draw (web/static/winds.js), and every observed sounding drawn by the
desktop's own window.

The parameters and the soundings are the desktop's code; nothing is worked out
for a visitor.
"""
import json
import logging
import os
import time
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

# the VAD window's intensity slider: step 0 is no floor
INTENSITY_STEP = 0.001
INTENSITY_STEPS = 60
DEFAULT_STEP = 2
# the sounding window's size on the desktop, and how much sharper to draw it
SOUNDING_SIZE = (760, 800)
SOUNDING_SCALE = 1.5


def _listed(values, places: int) -> list:
    return [None if v != v else round(v, places) for v in np.asarray(values, float).tolist()]


# -- lidar wind profiles -------------------------------------------------------

def wind_source(vad_set, name: str) -> dict:
    """One instrument's profiles, with the desktop's parameters and hodograph
    size at every position of the intensity slider."""
    from core.vad import calculate_vad_parameters

    profiles = vad_set.profiles
    # a profile loses levels only as the floor passes one of its intensities,
    # so most floors repeat the one before
    done: dict[tuple, dict] = {}

    def parameters(profile) -> dict:
        key = (id(profile.timestamp), len(profile.heights_m))
        if key not in done:
            found = asdict(calculate_vad_parameters(profile))
            done[key] = {k: None if v is None or v != v else round(float(v), 2) for k, v in found.items()}
        return done[key]

    floors = []
    for step in range(INTENSITY_STEPS + 1):
        floor = 1.0 + step * INTENSITY_STEP if step else None
        kept = [(i, p.above(floor)) for i, p in enumerate(profiles)]
        kept = [(i, p) for i, p in kept if len(p.heights_m)]
        floors.append({
            "bound": vad_set.above(floor).hodograph_bound_kt() if kept else 60.0,
            "profiles": [i for i, _ in kept],
            "params": [parameters(p) for _, p in kept]})
    # each distinct set of parameters once
    table: dict[str, int] = {}
    for floor in floors:
        floor["params"] = [table.setdefault(json.dumps(p, sort_keys=True), len(table))
                           for p in floor["params"]]
    return {
        "name": name,
        "profiles": [{
            "t": int(p.timestamp.timestamp()),
            "h": _listed(p.heights_m, 2),
            "wd": _listed(p.wind_dir, 1),
            "ws": _listed(p.wind_spd, 2),
            "i": None if p.intensity is None else _listed(p.intensity, 5),
        } for p in profiles],
        "floors": floors,
        "params": [json.loads(p) for p in table],
    }


def build_winds(out: Path, start: datetime) -> None:
    """winds.json from every code provider's archive_wind_profiles."""
    from matplotlib import colormaps

    import settings
    from archive import combined
    from settings import code_providers

    # every provider's, as the desktop's ARCHIVE gathers them
    found = [fetcher for _, fetcher in code_providers.every_hook(
        settings.SETTINGS, "archive_wind_profiles", archive_time=start, parent=None)]
    found += [drawer.wind_profiles for _, drawer in code_providers.every_hook(
        settings.SETTINGS, "archive_drawer", archive_time=start, parent=None)
        if getattr(drawer, "wind_profiles", None) is not None]
    fetcher = combined.wind_profiles(found, parent=None)
    if fetcher is None:
        raise RuntimeError("no provider in storm.toml has lidar wind profiles")
    # on this thread, as the fetcher's worker does it
    got: list = []
    fetcher.sets_ready.connect(got.append)
    fetcher.error.connect(lambda message: log.error("winds: %s", message))
    fetcher._bg_fetch()
    from PyQt6.QtCore import QCoreApplication
    QCoreApplication.processEvents()
    if not got or not got[0]:
        raise RuntimeError("no lidar wind profiles for the day")
    sources = {key: wind_source(vad_set, fetcher.source_name(key))
               for key, vad_set in sorted(got[0].items())}
    for key, source in sources.items():
        log.info("winds %s: %d profiles", key, len(source["profiles"]))
    cmap = colormaps["viridis"]
    value = {"step": INTENSITY_STEP, "steps": INTENSITY_STEPS, "default": DEFAULT_STEP,
             "speedColors": [[round(255 * c) for c in cmap(i / 63)[:3]] for i in range(64)],
             "sources": sources}
    (out / "winds.json").write_text(json.dumps(value, separators=(",", ":")), encoding="utf-8")


# -- observed soundings --------------------------------------------------------

def launch_times(start: datetime, end: datetime) -> list[str]:
    """Every time the desktop's ARCHIVE would ask for between start and end."""
    from archive.fetchers.sounding_archive_fetcher import _archive_timestamps_to_query

    found = set()
    when = start
    while True:
        found.update(t for t in _archive_timestamps_to_query(when)
                     if t <= end.strftime("%Y-%m-%dT%H:%M:%SZ"))
        if when >= end:
            return sorted(found)
        when = min(end, when + timedelta(hours=1))


def _profiles(station: str, ts: str, cache: Path) -> list:
    from data.fetchers.obs_sounding_fetcher import _fetch_profiles_for_timestamp

    path = cache / "raob" / f"{station}-{ts[:13]}.json"
    if path.is_file():
        return json.loads(path.read_text())
    for attempt in range(4):
        try:
            found = _fetch_profiles_for_timestamp(station, ts)
            break
        except Exception as exc:
            if attempt == 3:
                raise
            log.warning("retrying %s %s: %s", station, ts, exc)
            time.sleep(5 * (attempt + 1))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(found))
    return found


def _render(window, station: str, info: dict, snd, folder: Path) -> dict:
    """The desktop window with this one sounding: its picture below the header
    (the browser has its own), and what its cursor line needs."""
    from io import BytesIO

    from PIL import Image
    from PyQt6.QtCore import QBuffer, QIODevice, QRect
    from PyQt6.QtWidgets import QApplication

    from core.sounding import SoundingSet

    window.load(SoundingSet(lat=info["lat"], lon=info["lon"], elevation=info["elev"],
                            fetch_time=snd.valid_time, soundings=[snd],
                            station_id=station, station_name=station, source="obs"))
    window.resize(*SOUNDING_SIZE)
    QApplication.processEvents()
    window._canvas.draw()
    canvas = window._canvas.geometry()
    top = canvas.top()
    shot = window.grab(QRect(0, top, window.width(), window.height() - top))
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    shot.save(buffer, "PNG")
    token = f"{station}-{int(snd.valid_time.timestamp())}"
    Image.open(BytesIO(bytes(buffer.data()))).convert("RGB").save(
        folder / f"{token}.webp", "WEBP", lossless=True)

    # where the skew-T sits in the picture, for reading levels under the pointer
    ax = window._skewt_ax
    figure = window._fig.bbox
    box = ax.bbox
    height = window.height() - top
    area = [(canvas.left() + canvas.width() * box.x0 / figure.width) / window.width(),
            canvas.height() * (1 - box.y1 / figure.height) / height,
            (canvas.left() + canvas.width() * box.x1 / figure.width) / window.width(),
            canvas.height() * (1 - box.y0 / figure.height) / height]
    low, high = ax.get_ylim()           # pressure at the bottom and the top
    levels = zip(_listed(snd.pressure, 1), _listed(snd.temperature, 1), _listed(snd.dewpoint, 1),
                 _listed(snd.wind_speed * 1.944, 0), _listed(snd.wind_direction, 0),
                 _listed(snd.height, 0))
    (folder / f"{token}.json").write_text(json.dumps(
        {"area": [round(v, 5) for v in area], "pressure": [low, high], "levels": list(levels)},
        separators=(",", ":")))
    return {"t": int(snd.valid_time.timestamp()),
            "valid": f"Valid {snd.valid_time.strftime('%Hz %d %b %Y')}  ·  {info['elev']:.0f} m MSL",
            "tick": snd.valid_time.strftime("%H%MZ")}


def build_soundings(out: Path, cache: Path, start: datetime, end: datetime) -> None:
    """soundings.json and soundings/<station>-<time>.webp, for every station on
    the map and every launch ARCHIVE could show."""
    from concurrent.futures import ThreadPoolExecutor

    from PyQt6.QtWidgets import QApplication

    from data.fetchers.obs_sounding_fetcher import _parse_profile
    from data.stations.sounding_stations import STATIONS, build_stations_geojson
    from ui import theme
    from ui.sounding.dialog import SoundingDialog

    os.environ["QT_SCALE_FACTOR"] = str(SOUNDING_SCALE)        # read as Qt starts
    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(theme.DARK_THEME)
    times = launch_times(start, end)
    wanted = [(station, ts) for station in STATIONS for ts in times]
    with ThreadPoolExecutor(max_workers=4) as pool:
        fetched = dict(zip(wanted, pool.map(lambda w: _profiles(*w, cache), wanted)))

    folder = out / "soundings"
    folder.mkdir(parents=True, exist_ok=True)
    window = SoundingDialog()
    stations: dict[str, list] = {}
    for station, info in STATIONS.items():
        found = {}
        for ts in times:
            for n, profile in enumerate(fetched[station, ts]):
                valid = datetime.fromisoformat(profile.get("valid", "").replace("Z", "+00:00"))
                snd = _parse_profile(info["lat"], info["lon"], info["elev"],
                                     profile.get("profile", []), valid.astimezone(timezone.utc), n)
                if snd is not None and snd.valid_time <= end:
                    found[snd.valid_time] = snd
        if found:
            stations[station] = [_render(window, station, info, found[t], folder) for t in sorted(found)]
            log.info("soundings %s: %d", station, len(found))
    if not stations:
        raise RuntimeError("no observed soundings for the day")
    (out / "soundings.json").write_text(json.dumps(
        {"map": build_stations_geojson(), "stations": stations}, separators=(",", ":")), encoding="utf-8")
    log.info("soundings: %d from %d stations",
             sum(map(len, stations.values())), len(stations))
