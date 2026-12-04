"""Prepare a replay day for the web viewer: everything web/replay/play.py plays,
fetched and rendered once.

    STORM_CONFIG=web/demo/storm.replay.toml python -m web.replay.build \\
        --case storm-demo-20260517.zip --out replay/20260517

Vehicles and shared items come from the case package; hazards and their text,
radar, satellite, ASOS and observed soundings from the public archives, as they
stood at each time; lidar wind profiles and scans from the provider in storm.toml.
Every station plot and sounding is rendered here too.
Needs the desktop's environment (Qt is imported, not shown). Replies are cached
under OUT/.cache and finished images are kept, so a second run only does what
is missing.
"""
import argparse
import hashlib
import json
import logging
import re
import time
import zipfile
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

import settings
from data import endpoints
from data.hazards import discussion
from web.replay import FORMAT, lidar, profiles

log = logging.getLogger("replay.build")

# how far before the window the data starts: as far as a loop reaches back
HISTORY = timedelta(minutes=40)
RADAR_BUCKET = "https://unidata-nexrad-level3.s3.amazonaws.com"
# CONUS as the desktop's ARCHIVE draws it (archive/fetchers/satellite_archive_fetcher.py)
CONUS_BBOX = [-116.0, 28.0, -82.0, 49.0]
HAZARD_STEP = timedelta(minutes=1)
WATCH_STEP = timedelta(minutes=2)
EMPTY = '{"type":"FeatureCollection","features":[]}'


def iso(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)


def steps(start: datetime, end: datetime, step: timedelta):
    when = start
    while when <= end:
        yield when
        when += step


def get(url: str, cache: Path | None = None) -> bytes:
    path = cache / hashlib.sha256(url.encode()).hexdigest()[:24] if cache else None
    if path and path.is_file():
        return path.read_bytes()
    for attempt in range(5):
        try:
            with urlopen(Request(url, headers=discussion.HEADERS), timeout=60) as resp:
                body = resp.read()
            break
        except Exception as exc:
            if attempt == 4:
                raise
            log.warning("retrying %s: %s", url, exc)
            time.sleep(3 * (attempt + 1))
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        time.sleep(0.25)            # IEM throttles bursts
    return body


def s3_keys(bucket: str, prefix: str, cache: Path) -> list[str]:
    xml = get(f"{bucket}/?list-type=2&prefix={prefix}", cache).decode()
    if "<IsTruncated>true" in xml:
        raise RuntimeError(f"more than one page of keys under {prefix}")
    return re.findall(r"<Key>([^<]+)</Key>", xml)


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, separators=(",", ":")), encoding="utf-8")
    log.info("wrote %s (%.1f MB)", path.name, path.stat().st_size / 1e6)


# -- the case package: vehicles and shared items ------------------------------

def package_members(case: Path, kind: str):
    """(source URL, bytes) of the package's files of one kind."""
    with zipfile.ZipFile(case) as z:
        for entry in json.loads(z.read("package.json"))["data"]:
            if entry["kind"] == kind:
                yield entry["url"], z.read(entry["member"])


def vehicle_observations(case: Path, start: datetime) -> dict[str, list]:
    """Each vehicle's observations from the package, for the day and either side."""
    from settings import code_providers

    found: dict[str, list] = {}
    for url, body in package_members(case, "mesonet"):
        named = re.search(r"/([^/]+)/raw/(\d{8})\.txt$", url)
        if not named:
            continue
        vehicle, day = named[1], datetime.strptime(named[2], "%Y%m%d").date()
        if abs((day - start.date()).days) > 1:
            continue
        # the files are in their logger's own layout, which its provider knows
        parsed = code_providers.first_hook(settings.SETTINGS, "parse_vehicle_file",
                                           text=body.decode("utf-8", "replace"),
                                           vehicle_id=vehicle, file_date=day)
        if parsed is None:
            raise RuntimeError("no provider in storm.toml reads the package's vehicle files")
        found.setdefault(vehicle, []).extend(parsed[1])
    return found


def build_vehicles(case: Path, out: Path, start: datetime, end: datetime) -> None:
    from archive.vehicle_obs import cleanup_track

    found = vehicle_observations(case, start)
    rows = {}
    for vehicle, observations in sorted(found.items()):
        inside = [o for o in observations if start - HISTORY <= o.timestamp <= end]
        track, _, _ = cleanup_track(inside)
        # one fix every two seconds is as often as the replay reports
        kept = [o for o in track if int(o.timestamp.timestamp()) % 2 == 0]
        if kept:
            rows[vehicle] = [[int(o.timestamp.timestamp()), o.lat, o.lon, o.temperature_c, o.dewpoint_c,
                              o.wind_speed_ms, o.wind_dir_deg, o.pressure_mb, o.heading_deg]
                             for o in kept]
            log.info("vehicle %s: %d fixes", vehicle, len(kept))
    write_json(out / "vehicles.json", rows)


def build_items(case: Path, out: Path, end: datetime) -> None:
    items = []
    for url, body in package_members(case, "mqtt history"):
        named = re.search(r"storm\.(annotations|cones|drawings|scan_sectors)\.\d{8}$", url)
        if not named:
            continue
        kind = {"annotations": "annotation", "cones": "cone", "drawings": "drawing",
                "scan_sectors": "scan"}[named[1]]
        for line in body.decode("utf-8", "replace").splitlines():
            if not line.strip():
                continue
            record = json.loads(line)
            if kind == "scan":
                stamp = record.get("timestamp")
            else:
                stamp = record.get("deleted_at") if record.get("deleted") else record.get("created_at")
            if stamp and parse_iso(stamp) <= end:
                items.append([parse_iso(stamp).timestamp(), kind, record])
    items.sort(key=lambda item: item[0])
    log.info("items: %d records", len(items))
    write_json(out / "items.json", items)


# -- hazards, as they stood at each time -------------------------------------

def changes(pairs) -> list:
    """[epoch, args] for each time the args differ from the time before."""
    out: list = []
    for when, args in pairs:
        if not out or out[-1][1] != args:
            out.append([int(when.timestamp()), args])
    return out


def build_hazards(out: Path, cache: Path, start: datetime, end: datetime) -> None:
    from archive.fetchers import hazard_archive_fetcher as archive
    from archive.fetchers import spc_shapefiles

    first = start - HISTORY
    fetcher = archive.ArchiveHazardFetcher(first)
    outlooks: dict[datetime, list] = {}

    def outlook(when: datetime) -> list:
        cycle = archive._current_outlook_cycle(when, 1)
        if cycle not in outlooks:
            got: list = []
            keep = lambda *payload: got.append(list(payload))
            fetcher.spc_received.connect(keep)
            fetcher._fetch_outlook(1, cycle)
            fetcher.spc_received.disconnect(keep)
            if not got or got[0][0] == EMPTY:
                raise RuntimeError(f"no categorical outlook for the {iso(cycle)} cycle")
            outlooks[cycle] = got[0]
        return outlooks[cycle]

    def warnings(when: datetime) -> list:
        url = f"{endpoints.IEM_STORM_BASED_WARNINGS}?ts={iso(when)}"
        return [archive._normalize_sbw_geojson(get(url, cache).decode())]

    def watches(when: datetime) -> list:
        url = f"{endpoints.IEM_SPC_WATCHES}?ts={when.strftime('%Y%m%d%H%M')}"
        return [archive._normalize_watch_geojson(get(url, cache).decode())]

    # one request for every discussion around the window, then filtered by time
    lo, hi = first - timedelta(hours=3), end + timedelta(hours=3)
    query = "&".join(f"{name}{n}={getattr(t, name)}" for n, t in ((1, lo), (2, hi))
                     for name in ("year", "month", "day", "hour", "minute"))
    md_zip = get(f"{endpoints.IEM_SPC_MD_GIS}?{query}", cache)
    if not md_zip.startswith(b"PK"):
        raise RuntimeError(f"IEM didn't send the discussions: {md_zip[:200]!r}")

    def mds(when: datetime) -> list:
        features = spc_shapefiles.parse_mcd_zip(md_zip, when)
        return [archive._normalize_mcd_geojson(json.dumps({"type": "FeatureCollection", "features": features}))]

    hazards = {
        "spc": changes((t, outlook(t)) for t in steps(first, end, HAZARD_STEP)),
        "nws": changes((t, warnings(t)) for t in steps(first, end, HAZARD_STEP)),
        "watches": changes((t, watches(t)) for t in steps(first, end, WATCH_STEP)),
        "mds": changes((t, mds(t)) for t in steps(first, end, HAZARD_STEP)),
    }
    for layer, found in hazards.items():
        log.info("hazards %s: %d changes", layer, len(found))
    write_json(out / "hazards.json", hazards)
    write_json(out / "texts.json", build_texts(hazards, cache, first, end))


# -- the text behind each hazard, as issued -----------------------------------

def issued(text: str, near: datetime) -> float:
    """When a product was sent, from its WMO heading (day, hour, minute)."""
    found = re.search(r"^[A-Z]{4}\d\d [A-Z]{4} (\d\d)(\d\d)(\d\d)", text, re.M)
    if not found:
        return 0.0
    day, hour, minute = (int(v) for v in found.groups())
    for shift in (0, -1, 1):
        month = (near.replace(day=15) + timedelta(days=31 * shift)).replace(day=1)
        try:
            when = month.replace(day=day, hour=hour, minute=minute, second=0)
        except ValueError:
            continue
        if abs(when - near) < timedelta(days=15):
            return when.timestamp()
    return 0.0


def afos(pil: str, start: datetime, end: datetime, cache: Path) -> list[str]:
    url = (f"{endpoints.IEM_AFOS}?pil={pil}&limit=100&fmt=text"
           f"&sdate={start:%Y-%m-%d}&edate={end + timedelta(days=1):%Y-%m-%d}")
    body = get(url, cache).decode("utf-8", "replace")
    return [p.strip("\x01\x02\x03\r\n ") for p in body.split("\x03") if p.strip("\x01\x02\x03\r\n ")]


def warning_products(identifier: str, cache: Path) -> list[str]:
    query = {k: v[0] for k, v in parse_qs(urlparse(identifier).query).items()}
    url = (f"{endpoints.IEM_VTEC_EVENT}?wfo={query['wfo']}&year={query['year']}"
           f"&phenomena={query['phenomena']}&significance={query['significance']}"
           f"&etn={int(query['eventid'])}")
    data = json.loads(get(url, cache))
    if not data.get("event_exists"):
        return []
    return [p["text"] for p in [data.get("report") or {}] + list(data.get("svs") or []) if p.get("text")]


def build_texts(hazards: dict, cache: Path, first: datetime, end: datetime) -> dict:
    """{"kind|identifier": [[epoch sent, text], ...]} for every product a
    visitor can click, oldest first."""
    sources = {"spc": "spc-cat", "mds": "spc-mds", "watches": "spc-watches", "nws": "nws-warnings"}
    wanted: dict[tuple[str, str], None] = {}
    for layer, found in hazards.items():
        for _, args in found:
            for collection in args:
                for feature in json.loads(collection).get("features", []):
                    raw = {"source": sources[layer], "properties": feature.get("properties") or {}}
                    for _title, kind, identifier in discussion.targets(raw, 1):
                        wanted[kind, identifier] = None
    texts = {}
    for kind, identifier in wanted:
        if kind == "swo":
            # the early outlooks were sent the same UTC day
            products = afos(f"SWODY{identifier}", first, end, cache)
        elif kind == "watch":
            number = re.compile(rf"Watch Number {int(identifier)}\b", re.I)
            products = [p for p in afos(f"SEL{int(identifier) % 10}", first - timedelta(days=1), end, cache)
                        if number.search(p)]
        elif kind == "mcd":
            products = [get(endpoints.spc_md_text(identifier), cache).decode("utf-8", "replace").strip()]
        else:
            products = warning_products(identifier, cache)
        if not products:
            log.warning("no text for %s %s", kind, identifier)
            continue
        texts[f"{kind}|{identifier}"] = sorted([issued(p, first), p] for p in products)
    log.info("texts: %d products", len(texts))
    return texts


# -- radar ---------------------------------------------------------------------

def build_radar(site: str, out: Path, cache: Path, start: datetime, end: datetime) -> None:
    from data.radar.radar_decoder import decode_nexrad_l3
    from web import radar

    folder = out / "radar"
    folder.mkdir(parents=True, exist_ok=True)
    first = start - HISTORY
    refs: list = []             # reflectivity, which comes first and masks the rest
    scans = []
    for product, _ in radar.PRODUCTS:
        keys = []
        for day in sorted({first.date(), end.date()}):
            keys += s3_keys(RADAR_BUCKET, f"{site[1:]}_{product}_{day:%Y_%m_%d}_", cache)
        count = len(scans)
        for key in keys:
            when = datetime.strptime(key[-19:], "%Y_%m_%d_%H_%M_%S").replace(tzinfo=timezone.utc)
            if not first <= when <= end:
                continue
            scan = decode_nexrad_l3(site, product, get(f"{RADAR_BUCKET}/{key}", cache))
            if scan is None or not radar.drawable(scan):
                log.warning("radar: %s can't be drawn", key)
                continue
            if product == radar.REFLECTIVITY:
                refs.append(scan)
            token, meta, textures = radar.prepare(scan, refs, compress_level=9)
            for name, png in textures.items():
                (folder / f"{token}.{name}.png").write_bytes(png)
            scans.append({"t": int(scan.scan_time.timestamp()), "product": product, "token": token,
                          "label": scan.label, "time": scan.scan_time.isoformat(), "meta": meta})
        if len(scans) == count:
            raise RuntimeError(f"no {product} scans from {site} in the window")
        log.info("radar %s: %d scans", product, len(scans) - count)
    write_json(out / "radar.json", sorted(scans, key=lambda s: s["t"]))


def build_level2(site: str, case: Path, out: Path, cache: Path, start: datetime, end: datetime,
                 workers: int) -> None:
    """ARCHIVE's radar: from the volume on screen as the window opens to its
    end, from the case package where it has them."""
    from archive.fetchers.radar_archive_fetcher import _parse_l2_filename_time
    from web.replay import level2

    folder = out / "level2"
    folder.mkdir(parents=True, exist_ok=True)
    keys = {}
    for day in sorted({(start - HISTORY).date(), end.date()}):
        for key in s3_keys(endpoints.NEXRAD_LEVEL2_BUCKET, f"{day:%Y/%m/%d}/{site}/", cache):
            name = key.split("/")[-1]
            when = None if "MDM" in name else _parse_l2_filename_time(name, site)
            if when and when <= end:
                keys[when] = key
    first = max((when for when in keys if when <= start), default=start)
    keys = {when: key for when, key in sorted(keys.items()) if when >= first}
    if not keys:
        raise RuntimeError(f"no Level 2 volumes from {site} in the window")

    packaged = {url.split("/")[-1]: data for url, data in package_members(case, "radar")}
    jobs = []
    for when, key in keys.items():
        name = key.split("/")[-1]
        source = cache / "level2" / name
        t = int(when.timestamp())
        if not (folder / level2.volume_name(t)).is_file() and not source.is_file():
            source.parent.mkdir(parents=True, exist_ok=True)
            data = packaged.get(name) or get(f"{endpoints.NEXRAD_LEVEL2_BUCKET}/{key}")
            source.write_bytes(data)
        jobs.append((str(source), site, t, folder))
    with ProcessPoolExecutor(max_workers=workers) as pool:
        volumes = []
        for volume in pool.map(level2.render_volume, jobs):
            volumes.append(volume)
            log.info("level2: %d of %d volumes", len(volumes), len(jobs))
    write_json(out / "level2.json", {"site": site, "volumes": [v["t"] for v in volumes]})


# -- satellite -----------------------------------------------------------------

def render_one(job: tuple) -> dict | None:
    """One GOES scan to WebP, in a worker process; its line of satellite.json."""
    key, sector, band, when, folder = job
    from io import BytesIO

    from PIL import Image

    from archive.fetchers import goes_scan
    from data.satellite.feed import WEBP_QUALITY, WIDTHS

    token = f"{sector}-{band}-{int(when.timestamp())}"
    image_path, box_path = Path(folder) / f"{token}.webp", Path(folder) / f"{token}.json"
    if not (image_path.is_file() and box_path.is_file()):
        url = f"{endpoints.s3_bucket_url(endpoints.GOES19_BUCKET)}/{key}"
        for attempt in range(3):
            try:
                if sector == "conus":
                    scan = goes_scan.load_scan(url, "conus", CONUS_BBOX, ranged=band == "vis")
                else:
                    scan = goes_scan.load_scan(url, sector, None, width=WIDTHS[band])
                break
            except Exception as exc:
                log.warning("satellite: %s: %s", key.rsplit("/", 1)[-1], exc)
                time.sleep(3)
        else:
            return None
        pixels = goes_scan.scan_pixels(scan, band)
        image = Image.fromarray(pixels, "RGBA" if band == "ir" else "LA").convert("RGBA")
        buffer = BytesIO()
        image.save(buffer, "WEBP", quality=WEBP_QUALITY)
        image_path.write_bytes(buffer.getvalue())
        box_path.write_text(json.dumps(scan.bbox))
    return {"t": int(when.timestamp()), "sector": sector, "band": band, "token": token,
            "bbox": json.loads(box_path.read_text())}


def satellite_jobs(cache: Path, folder: Path, first: datetime, end: datetime) -> list[tuple]:
    from data.satellite.feed import BANDS, CHANNELS, SECTORS, parse_keys

    bucket = endpoints.s3_bucket_url(endpoints.GOES19_BUCKET)
    hours = sorted({t.strftime("%Y/%j/%H") for t in steps(first, end, timedelta(minutes=10))}
                   | {end.strftime("%Y/%j/%H")})
    streams = [("ABI-L2-CMIPM", f"M{s[-1]}", s, b) for s in SECTORS for b in BANDS]
    streams.append(("ABI-L2-CMIPC", "C", "conus", "vis"))
    jobs = []
    for product, scene, sector, band in streams:
        for hour in hours:
            prefix = f"{product}/{hour}/OR_ABI-L2-CMIP{scene}-M6{CHANNELS[band]}"
            for scan in parse_keys("".join(f"<Key>{k}</Key>" for k in s3_keys(bucket, prefix, cache)),
                                   sector, band):
                if first <= scan.timestamp <= end:
                    jobs.append((scan.key, sector, band, scan.timestamp, str(folder)))
    return sorted(jobs, key=lambda j: j[3])


def build_satellite(out: Path, cache: Path, start: datetime, end: datetime, workers: int) -> None:
    folder = out / "satellite"
    folder.mkdir(parents=True, exist_ok=True)
    jobs = satellite_jobs(cache, folder, start - HISTORY, end)
    log.info("satellite: %d scans to render", len(jobs))
    frames = []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for n, frame in enumerate(pool.map(render_one, jobs), 1):
            if frame:
                frames.append(frame)
            if n % 100 == 0:
                log.info("satellite: %d of %d", n, len(jobs))
    log.info("satellite: %d images, %d failed", len(frames), len(jobs) - len(frames))
    write_json(out / "satellite.json", frames)


# -- surface stations -----------------------------------------------------------

def build_surface(out: Path, bbox: list[float], start: datetime, end: datetime) -> None:
    """ASOS reports from IEM, as the desktop's ARCHIVE fetches them, for every
    station a visitor can draw a box around."""
    from archive.fetchers import asos_archive_fetcher as asos
    from data.fetchers.surface_fetcher import load_asos_station_roster

    roster = load_asos_station_roster()
    ids = asos.stations_in_bbox(roster, *bbox)
    # a report this old is long since red, but is still the station's latest
    first = start - HISTORY - timedelta(hours=2)
    stations = {}
    for station, observations in sorted(asos.fetch_asos_history(ids, roster, start).items()):
        rows = [[int(o.timestamp.timestamp()), o.lat, o.lon, o.temperature_c, o.dewpoint_c,
                 o.wind_speed_ms, o.wind_dir_deg, o.pressure_mb]
                for o in observations if first <= o.timestamp <= end]
        if rows:
            stations[f"surface:asos:{station}"] = {
                "name": roster[station]["name"], "lat": rows[0][1], "lon": rows[0][2],
                "rows": [[row[0], *row[3:]] for row in rows]}
    if not stations:
        raise RuntimeError("IEM returned no ASOS reports for the box")
    log.info("surface: %d of %d stations reported", len(stations), len(ids))
    write_json(out / "surface.json", stations)


# -- station plots ---------------------------------------------------------------

def render_plot(job: tuple) -> None:
    from ui.layers.station_plot_layer import render_cached

    key, color, path = job
    Path(path).write_bytes(render_cached(key, color))


def plot_jobs(out: Path) -> dict[str, tuple]:
    """{name: (what it shows, center color)} for every station plot the replay
    can come to."""
    from core.observation import Observation
    from ui import palette as P
    from ui.layers.station_plot_layer import _display_key
    from web import plots

    wanted: dict[str, tuple] = {}

    def add(key: tuple, color: str) -> None:
        wanted[plots.name(key, color)] = (key, color)

    def obs(t, temp, dew, speed, direction, pressure) -> Observation:
        return Observation(vehicle_id="", lat=0.0, lon=0.0,
                           timestamp=datetime.fromtimestamp(t, timezone.utc), temperature_c=temp,
                           dewpoint_c=dew, wind_speed_ms=speed, wind_dir_deg=direction,
                           pressure_mb=pressure)

    for rows in json.loads((out / "vehicles.json").read_text()).values():
        for t, _lat, _lon, temp, dew, speed, direction, pressure, _heading in rows:
            add(*plots.vehicle_plot(obs(t, temp, dew, speed, direction, pressure)))
    for station in json.loads((out / "surface.json").read_text()).values():
        for row in station["rows"]:
            key = _display_key(obs(*row))
            for color in (P.OK, P.WARN, P.ERROR):       # by the report's age
                add(key, color)
    return wanted


def build_plots(out: Path, workers: int) -> None:
    folder = out / "plots"
    folder.mkdir(parents=True, exist_ok=True)
    wanted = plot_jobs(out)
    for stale in folder.glob("*.png"):
        if stale.stem not in wanted:
            stale.unlink()
    jobs = [(key, color, str(folder / f"{token}.png")) for token, (key, color) in wanted.items()
            if not (folder / f"{token}.png").is_file()]
    log.info("station plots: %d, %d to render", len(wanted), len(jobs))
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for n, _ in enumerate(pool.map(render_plot, jobs, chunksize=50), 1):
            if n % 2000 == 0:
                log.info("station plots: %d of %d", n, len(jobs))


PARTS = ("vehicles", "items", "hazards", "radar", "level2", "satellite", "surface", "plots",
         "winds", "soundings", "lidar")


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m web.replay.build", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--case", type=Path, required=True, help="the day's STORM case package")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--site", default="KUEX")
    ap.add_argument("--start", type=parse_iso, default=parse_iso("2026-05-17T21:30:00Z"),
                    help="when the replay starts (default %(default)s)")
    ap.add_argument("--end", type=parse_iso, default=parse_iso("2026-05-18T00:00:00Z"),
                    help="when it loops back to the start")
    ap.add_argument("--data-end", type=parse_iso, default=parse_iso("2026-05-18T01:00:00Z"),
                    help="how far the data reaches, for a later --end")
    ap.add_argument("--surface-bbox", type=float, nargs=4, metavar=("WEST", "SOUTH", "EAST", "NORTH"),
                    default=[-104.5, 38.0, -94.0, 44.0], help="where the surface stations are")
    ap.add_argument("--only", choices=PARTS, action="append", help="build just this part")
    ap.add_argument("--workers", type=int, default=2, help="render processes")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not args.start < args.end <= args.data_end:
        ap.error("need --start < --end <= --data-end")
    args.out.mkdir(parents=True, exist_ok=True)
    cache = args.out / ".cache"
    parts = args.only or PARTS
    if "vehicles" in parts:
        build_vehicles(args.case, args.out, args.start, args.data_end)
    if "items" in parts:
        build_items(args.case, args.out, args.data_end)
    if "hazards" in parts:
        build_hazards(args.out, cache, args.start, args.data_end)
    if "radar" in parts:
        build_radar(args.site, args.out, cache, args.start, args.data_end)
    if "level2" in parts:
        build_level2(args.site, args.case, args.out, cache, args.start, args.data_end, args.workers)
    if "satellite" in parts:
        build_satellite(args.out, cache, args.start, args.data_end, args.workers)
    if "surface" in parts:
        build_surface(args.out, args.surface_bbox, args.start, args.data_end)
    if "plots" in parts:
        build_plots(args.out, args.workers)
    if "winds" in parts:
        profiles.build_winds(args.out, args.start)
    if "soundings" in parts:
        profiles.build_soundings(args.out, cache, args.start, args.data_end)
    if "lidar" in parts:
        tracks = {v: sorted(o, key=lambda obs: obs.timestamp)
                  for v, o in vehicle_observations(args.case, args.start).items()}
        lidar.build_lidar(args.out, args.site, tracks, args.start, args.data_end)
    write_json(args.out / "manifest.json", {
        "format": FORMAT, "site": args.site, "start": iso(args.start), "end": iso(args.end),
        "data_start": iso(args.start - HISTORY), "data_end": iso(args.data_end)})


if __name__ == "__main__":
    main()
