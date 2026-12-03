"""
GPU radar rendering.

Instead of reprojecting and colouring a scan in Python, send the map the raw
gate codes, an azimuth -> radial table and the colour table as small lossless
PNGs.  A WebGL custom layer in map_template.html does the reprojection and
colouring per pixel, so the radar stays sharp at any zoom for a few MB.

Two kinds of scan:
  - packed-code scans (live Level 3): the 8-bit codes go up as they are, with
    the 256-entry colour table of their value table.
  - float scans (archive Level 2): each gate's colour bin, worked out exactly
    as matplotlib does for the PNG path, goes up as a 16-bit code (velocity's
    colour map has 1024 bins).

Live radar draws this way only with --gpu-radar; archive radar does by
default.  Any machine in safe map or lite mode, or one whose map couldn't
start the WebGL layer, stays on the PNG path in radar_overlay.
"""
import io
import logging
from collections import OrderedDict
import threading

import numpy as np
from PIL import Image

import runtime_flags
from core.radar_scan import RadarScan
from ui.map import radar_overlay as ro

log = logging.getLogger(__name__)

# the azimuth table is ro._AZ_BINS entries laid out as an AZ_TEX_W x AZ_TEX_H texture
AZ_TEX_W = 200
AZ_TEX_H = ro._AZ_BINS // AZ_TEX_W

# smallest texture size WebGL guarantees in practice; a scan wider or with
# more radials (none are) stays on the PNG path
MAX_TEXTURE = 4096

# WGS84, for the shader's Gauss conformal sphere (see earth_params)
_WGS84_A = 6378137.0
_WGS84_F = 1 / 298.257223563
_SPHERE_R = 6371000.0

_az_png_lock = threading.Lock()
_az_png_cache: "OrderedDict[bytes, bytes]" = OrderedDict()
_AZ_PNG_CACHE_MAX = 8

# set when the map reports the WebGL layer failed; PNGs for the rest of the session
_unavailable = False


def _usable() -> bool:
    flags = runtime_flags.FLAGS
    return not _unavailable and not flags.safe_map_mode and not flags.lite_mode


def enabled() -> bool:
    """Live radar draws with WebGL (opt-in with --gpu-radar)."""
    return runtime_flags.FLAGS.gpu_radar and _usable()


def archive_enabled() -> bool:
    """Archive radar draws with WebGL (the default; --no-gpu-radar turns it off)."""
    return runtime_flags.FLAGS.gpu_archive_radar and _usable()


def mark_unavailable(reason: str = "") -> bool:
    """The map couldn't draw with WebGL: use PNGs from now on.  True the first time."""
    # pylint: disable=global-statement
    global _unavailable
    first = not _unavailable
    _unavailable = True
    if first:
        log.warning("GPU radar unavailable, drawing radar as PNGs: %s", reason or "unknown")
    return first


def supports(scan: RadarScan, mask_scan: RadarScan | None = None) -> bool:
    """True if the shader can draw this scan exactly like the PNG path."""
    if ro._mask_applies(scan, mask_scan):
        return False
    if scan.raw.shape[0] > MAX_TEXTURE or scan.raw.shape[1] > MAX_TEXTURE:
        return False
    if scan.value_table is not None:
        return scan.geodesy == "sphere" and scan.colormap == "nws_ref"
    return scan.geodesy in ("sphere", "wgs84") and _bins_fit(scan)


def _bins_fit(scan: RadarScan) -> bool:
    """The colour map's bins, plus under, over and no data, fit a 16-bit code
    and one row of a texture."""
    cmaps = ro.radar_colormaps()
    cmap = cmaps.get(scan.colormap, cmaps["nws_ref"])
    return cmap.N + 3 <= MAX_TEXTURE


def _png(array: np.ndarray, mode: str, compress_level: int = 1) -> bytes:
    buf = io.BytesIO()
    # level 1: on the desktop these are re-sent every scan and decoded once, so
    # speed beats size
    Image.fromarray(array, mode).save(buf, format="PNG", compress_level=compress_level)
    return buf.getvalue()


def _az_png(scan: RadarScan) -> bytes:
    """Radial number per azimuth bin as RGBA: R/G = row low/high byte, B = 255 if valid."""
    key = np.asarray(scan.azimuths_deg, dtype=np.float64).tobytes()
    with _az_png_lock:
        hit = _az_png_cache.get(key)
        if hit is not None:
            _az_png_cache.move_to_end(key)
            return hit

    rows = ro._az_row_table(scan.azimuths_deg)
    valid = rows >= 0
    safe = np.where(valid, rows, 0).astype(np.uint16)
    rgba = np.empty((ro._AZ_BINS, 4), dtype=np.uint8)
    rgba[:, 0] = safe & 0xFF
    rgba[:, 1] = safe >> 8
    rgba[:, 2] = np.where(valid, 255, 0)
    rgba[:, 3] = 255   # opaque, so the browser's alpha handling can't touch R/G/B
    png = _png(rgba.reshape(AZ_TEX_H, AZ_TEX_W, 4), "RGBA")

    with _az_png_lock:
        _az_png_cache[key] = png
        while len(_az_png_cache) > _AZ_PNG_CACHE_MAX:
            _az_png_cache.popitem(last=False)
    return png


def bin_codes(scan: RadarScan) -> tuple[np.ndarray, np.ndarray]:
    """(codes, lut) for a float scan: each gate's colour-map bin as a code
    (0 no data, 1..N the bins, N+1 under, N+2 over) and the RGBA row they index.

    Mirrors radar_overlay._to_rgba step by step (the reflectivity floor, the
    float32 Normalize, matplotlib's binning), so a gate gets the colour the
    PNG path would give it.
    """
    values = scan.raw.astype(np.float32)
    if scan.colormap == "nws_ref":
        values = np.where(values < ro._MIN_REF_DBZ, np.nan, values)
    cmaps = ro.radar_colormaps()
    cmap = cmaps.get(scan.colormap, cmaps["nws_ref"])
    n = cmap.N
    norm = ro.mpl_colors().Normalize(vmin=scan.vmin, vmax=scan.vmax, clip=False)
    xa = np.array(np.ma.getdata(norm(values)), dtype=np.float32)
    # as Colormap.__call__: the top edge belongs to the last bin
    xa *= n
    xa[xa == n] = n - 1
    under = xa < 0
    over = xa >= n
    bad = np.isnan(xa)
    with np.errstate(invalid="ignore"):
        codes = xa.astype(np.int32) + 1
    codes[under] = n + 1
    codes[over] = n + 2
    codes[bad] = 0

    lut = np.zeros((n + 3, 4), dtype=np.uint8)    # code 0 stays transparent
    lut[1:n + 1] = cmap(np.arange(n), bytes=True)
    lut[n + 1] = cmap(np.array([-1]), bytes=True)[0]
    lut[n + 2] = cmap(np.array([n]), bytes=True)[0]
    return codes.astype(np.uint16), lut


def earth_params(scan: RadarScan) -> dict:
    """The sphere the shader measures range and azimuth on.

    Level 2 gates sit on the WGS84 ellipsoid.  The shader maps it onto the
    Gauss conformal sphere that touches it at the radar's latitude: angles
    are kept, and range and azimuth come out within 0.1 m and 1e-5 degrees
    of the true geodesic out to 460 km.  A spherical-earth scan uses the
    same formulas with c = 1 and e = 0.
    """
    lat0 = np.radians(scan.radar_lat)
    if scan.geodesy != "wgs84":
        return {"chi0": float(lat0), "c": 1.0, "e": 0.0, "R": _SPHERE_R}
    e2 = _WGS84_F * (2 - _WGS84_F)
    w = np.sqrt(1 - e2 * np.sin(lat0) ** 2)
    m = _WGS84_A * (1 - e2) / w ** 3      # meridian radius of curvature
    n = _WGS84_A / w                      # prime vertical radius of curvature
    c = np.sqrt(1 + e2 * np.cos(lat0) ** 4 / (1 - e2))
    return {
        "chi0": float(np.arcsin(np.sin(lat0) / c)),   # radar's latitude on the sphere
        "c": float(c),
        "e": float(np.sqrt(e2)),
        "R": float(np.sqrt(m * n)),
    }


def build_payload(scan: RadarScan, compress_level: int = 1) -> dict:
    """Everything the WebGL layer needs for one scan.  Thread-safe.
    ``compress_level`` is the data texture's PNG compression."""
    if scan.value_table is not None:
        data_png = _png(np.ascontiguousarray(scan.raw), "L", compress_level)
        lut = ro._code_lut(scan)
        wide = False
    else:
        codes, lut = bin_codes(scan)
        # 16-bit code as R (low byte) and G (high byte) of an opaque RGB image
        rgb = np.zeros(codes.shape + (3,), dtype=np.uint8)
        rgb[..., 0] = codes & 0xFF
        rgb[..., 1] = codes >> 8
        data_png = _png(rgb, "RGB", compress_level)
        wide = True
    return {
        "data_png": data_png,
        "az_png": _az_png(scan),
        "lut_png": _png(np.ascontiguousarray(lut.reshape(1, -1, 4)), "RGBA"),
        "meta": {
            "radarLat": float(scan.radar_lat),
            "radarLon": float(scan.radar_lon),
            "firstGateM": float(scan.first_gate_m),
            "gateWidthM": float(scan.gate_width_m),
            "farEdgeM": float(ro._far_edge_m(scan)),
            "nAz": int(scan.raw.shape[0]),
            "nGates": int(scan.raw.shape[1]),
            "azTexW": AZ_TEX_W,
            "azTexH": AZ_TEX_H,
            "lutW": int(lut.shape[0]),
            "wide": wide,
            "earth": earth_params(scan),
            "bounds": ro.footprint_bounds(scan),
        },
    }
