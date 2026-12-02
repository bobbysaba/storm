import io
from datetime import datetime, timezone

import numpy as np
from PIL import Image

import pytest

import runtime_flags as rf
from core.level2_radar_scan import L2_PRODUCTS, Level2RadarScan
from core.radar_scan import RadarScan
from ui.map import radar_gl
from ui.map import radar_overlay as ro


def _scan(colormap="nws_ref", first_az=0.27):
    table = np.full(256, np.nan, dtype=np.float32)
    table[2:] = (np.arange(2, 256) - 2) * 0.5 - 32.0
    raw = np.random.default_rng(0).integers(0, 256, size=(360, 400), dtype=np.uint8)
    return RadarScan(
        site="KTST", product="N0B", scan_time=datetime(2026, 1, 1, tzinfo=timezone.utc),
        raw=raw, vmin=-32.0, vmax=90.0, units="dBZ", colormap=colormap,
        radar_lat=35.0, radar_lon=-97.0,
        azimuths_deg=(first_az + np.arange(360)) % 360.0,
        first_gate_m=500.0, gate_width_m=1000.0, value_table=table,
    )


def _l2_scan(field="velocity", lat=35.333, seed=0):
    """A Level 2 scan of float noise spilling past both ends of the colour scale."""
    meta = L2_PRODUCTS[field]
    lo, hi = meta["vmin"], meta["vmax"]
    span = hi - lo
    rng = np.random.default_rng(seed)
    raw = rng.uniform(lo - 0.1 * span, hi + 0.1 * span, size=(720, 300)).astype(np.float16)
    raw[::5, ::3] = np.nan
    raw[0, :5] = [lo, hi, lo + span / 2, 8.0, 7.99]    # both edges, and the reflectivity floor
    return Level2RadarScan(
        site="KTLX", product="X", scan_time=datetime(2013, 5, 31, tzinfo=timezone.utc), raw=raw,
        vmin=lo, vmax=hi, units=meta["units"], colormap=meta["colormap"],
        radar_lat=lat, radar_lon=-97.278, azimuths_deg=0.25 + np.arange(720) * 0.5,
        first_gate_m=2125.0, gate_width_m=250.0, tilt_deg=0.5, available_tilts=[0.5],
        available_products=[field], pyart_field=field,
    )


def _decode(png):
    return np.asarray(Image.open(io.BytesIO(png)))


def setup_function():
    rf.reset_flags()
    radar_gl._unavailable = False


def teardown_function():
    radar_gl._unavailable = False


def test_enabled_only_when_opted_in_and_not_safe_or_lite():
    assert not radar_gl.enabled()
    rf.FLAGS.gpu_radar = True
    assert radar_gl.enabled()
    rf.FLAGS.lite_mode = True
    assert not radar_gl.enabled()
    rf.FLAGS.lite_mode = False
    rf.FLAGS.safe_map_mode = True
    assert not radar_gl.enabled()


def test_archive_draws_with_webgl_unless_turned_off():
    assert radar_gl.archive_enabled()
    rf.FLAGS.gpu_archive_radar = False
    assert not radar_gl.archive_enabled()
    rf.FLAGS.gpu_archive_radar = True
    rf.FLAGS.lite_mode = True
    assert not radar_gl.archive_enabled()
    rf.FLAGS.lite_mode = False
    rf.FLAGS.safe_map_mode = True
    assert not radar_gl.archive_enabled()


def test_a_webgl_failure_turns_both_off_for_the_session():
    rf.FLAGS.gpu_radar = True
    assert radar_gl.mark_unavailable("no context") is True
    assert radar_gl.mark_unavailable("again") is False
    assert not radar_gl.enabled()
    assert not radar_gl.archive_enabled()


def test_supports_live_reflectivity_and_level2():
    assert radar_gl.supports(_scan())
    assert not radar_gl.supports(_scan(colormap="nws_vel"))
    for field in L2_PRODUCTS:
        assert radar_gl.supports(_l2_scan(field))


def test_a_masked_or_oversized_scan_stays_on_png():
    vel = _l2_scan("velocity")
    ref = _l2_scan("reflectivity")
    assert not radar_gl.supports(vel, mask_scan=ref)
    wide = _l2_scan()
    wide.raw = np.zeros((10, radar_gl.MAX_TEXTURE + 1), dtype=np.float16)
    assert not radar_gl.supports(wide)


@pytest.mark.parametrize("field", list(L2_PRODUCTS))
def test_level2_bin_codes_give_the_png_paths_colours(field):
    scan = _l2_scan(field)
    codes, lut = radar_gl.bin_codes(scan)
    want = ro._to_rgba(scan, scan.raw.astype(np.float32).ravel())
    assert np.array_equal(lut[codes.ravel()], want)
    assert (lut[0] == 0).all()                      # no data is transparent


def test_level2_payload_is_16_bit_and_lossless():
    scan = _l2_scan("velocity")
    p = radar_gl.build_payload(scan)
    codes, lut = radar_gl.bin_codes(scan)
    rgb = _decode(p["data_png"]).astype(np.int32)
    assert rgb.shape == scan.raw.shape + (3,)
    assert np.array_equal(rgb[..., 0] + 256 * rgb[..., 1], codes)
    assert codes.max() > 255                        # velocity has 1024 colour bins
    assert np.array_equal(_decode(p["lut_png"])[0], lut)
    meta = p["meta"]
    assert meta["wide"] is True and meta["lutW"] == lut.shape[0]
    assert meta["bounds"] == ro.footprint_bounds(scan)


def test_live_payload_keeps_8_bit_codes_on_a_plain_sphere():
    meta = radar_gl.build_payload(_scan())["meta"]
    assert meta["wide"] is False and meta["lutW"] == 256
    assert meta["earth"] == {"chi0": pytest.approx(np.radians(35.0)), "c": 1.0, "e": 0.0, "R": 6371000.0}


@pytest.mark.parametrize("lat", [18.0, 35.333, 64.5])
def test_the_gauss_sphere_matches_wgs84_geodesics(lat):
    """The shader's earth (radar_gl.earth_params), worked in float64 here:
    range and azimuth to WGS84 points out to 460 km agree with pyproj."""
    from pyproj import Geod
    scan = _l2_scan(lat=lat)
    E = radar_gl.earth_params(scan)
    az, rng = np.meshgrid(np.arange(0.0, 360.0, 2.0), np.linspace(1e3, 460e3, 60))
    lon, la, _ = Geod(ellps="WGS84").fwd(np.full(az.shape, scan.radar_lon), np.full(az.shape, lat), az, rng)

    def conformal_y(phi):
        e = E["e"]
        return E["c"] * (np.log(np.tan(np.pi / 4 + phi / 2)) - e * np.arctanh(e * np.sin(phi)))

    chi0 = E["chi0"]
    y0 = np.log(np.tan(np.pi / 4 + chi0 / 2))
    y = y0 + conformal_y(np.radians(la)) - conformal_y(np.radians(lat))
    chi = 2 * np.arctan(np.exp(y)) - np.pi / 2
    dlam = E["c"] * np.radians(lon - scan.radar_lon)
    h = np.sin((chi - chi0) / 2) ** 2 + np.cos(chi0) * np.cos(chi) * np.sin(dlam / 2) ** 2
    got_rng = 2 * E["R"] * np.arcsin(np.sqrt(h))
    got_az = np.degrees(np.arctan2(np.sin(dlam) * np.cos(chi),
                                   np.cos(chi0) * np.sin(chi) - np.sin(chi0) * np.cos(chi) * np.cos(dlam)))
    assert np.abs(got_rng - rng).max() < 1.0                          # metres
    assert np.abs((got_az - az + 180) % 360 - 180).max() < 1e-4       # degrees


def test_payload_textures_are_lossless():
    scan = _scan()
    p = radar_gl.build_payload(scan)

    assert np.array_equal(_decode(p["data_png"]), scan.raw)
    assert np.array_equal(_decode(p["lut_png"])[0], ro._code_lut(scan))

    az = _decode(p["az_png"]).reshape(-1, 4).astype(np.int32)
    rows = ro._az_row_table(scan.azimuths_deg)
    decoded = np.where(az[:, 2] == 255, az[:, 0] + 256 * az[:, 1], -1)
    assert np.array_equal(decoded, rows)
    assert (az[:, 3] == 255).all()

    meta = p["meta"]
    assert (meta["nAz"], meta["nGates"]) == scan.raw.shape
    assert meta["azTexW"] * meta["azTexH"] == ro._AZ_BINS
    assert meta["bounds"] == ro._pixel_index(scan, 64).bounds
