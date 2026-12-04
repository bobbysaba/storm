"""The replay day's Level 2 radar for ARCHIVE visitors: each volume's sweeps,
decoded as the desktop's ARCHIVE decodes them and drawn into the textures the
map's WebGL layer takes. Done once, by build.py.

The desktop lists each elevation once and shows, for an angle and product, the
one sweep its decoder picks (repeats of the low cuts are never shown), so those
are the sweeps drawn here.

OUT/level2/<epoch>.json says what one volume has, beside its textures.
"""
import json
import logging
import types
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("replay.level2")

DEALIASED = "velocity:dealiased"


def volume_name(t: int) -> str:
    return f"{t}.json"


def first_sweeps(angles: list[float]) -> list[tuple[float, int]]:
    """(angle, its first sweep), lowest first: the desktop's tilt list."""
    first: dict[float, int] = {}
    for i, angle in enumerate(angles):
        first.setdefault(angle, i)
    return sorted(first.items())


def render_volume(job: tuple) -> dict:
    """One volume file into ``folder``, in a worker process; its line of
    level2.json."""
    from archive.fetchers.level2_reader import Level2Volume
    from archive.fetchers.radar_archive_fetcher import ArchiveRadarFetcher, VelocityOptions
    from core.level2_radar_scan import L2_PRODUCTS
    from ui.map import radar_gl

    source, site, t, folder = job
    done = folder / volume_name(t)
    if done.is_file():
        return {"t": t}
    volume = Level2Volume(Path(source).read_bytes())
    volume.read_all()
    when = datetime.fromtimestamp(t, timezone.utc)
    # the decoder only asks its fetcher which station this is
    station = types.SimpleNamespace(_station=site)

    def decode(product: str, sweep: int, dealias: bool = False):
        return ArchiveRadarFetcher._decode_parsed(
            station, when, volume, product, sweep, VelocityOptions(dealias))

    base = decode("reflectivity", 0)
    angles = base.available_tilts
    scans: dict[str, dict] = {}
    for product in base.available_products:
        for key in (product, DEALIASED) if product == "velocity" else (product,):
            for angle, sweep in first_sweeps(angles):
                try:
                    scan = decode(product, sweep, key == DEALIASED)
                except RuntimeError as why:
                    log.warning("%s %s %.1f: %s", site, key, angle, why)
                    continue
                if not radar_gl.supports(scan):
                    raise RuntimeError(f"the browser can't draw {scan.label}")
                token = f"{site}-L2-{t}-{scan.tilt_index}-{key.replace(':', '-')}"
                payload = radar_gl.build_payload(scan, compress_level=9)
                for name in ("data", "az", "lut"):
                    (folder / f"{token}.{name}.png").write_bytes(payload[f"{name}_png"])
                notes = scan.velocity_processing
                scans.setdefault(key, {})[f"{angle:.1f}"] = {
                    "token": token, "meta": payload["meta"], "tilt": scan.tilt_deg,
                    # as the desktop's status line says it
                    "note": " · dealiased" if notes.startswith("dealiased")
                            else " · not dealiased" if notes.startswith("raw:") else ""}
    # written last: a volume cut off part way is drawn again
    partial = done.with_suffix(".part")
    partial.write_text(json.dumps({
        "t": t, "tilts": [f"{angle:.1f}" for angle, _ in first_sweeps(angles)],
        "products": [[p, L2_PRODUCTS[p]["label"]] for p in base.available_products],
        "scans": scans}, separators=(",", ":")))
    partial.replace(done)
    return {"t": t}
