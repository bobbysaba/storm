import bz2
import io
import struct
from datetime import datetime, timezone

import numpy as np
import pytest

import archive.fetchers.radar_archive_fetcher as raf
from archive.fetchers.level2_reader import Level2Volume, UnsupportedLevel2, codes_to_values
from archive.fetchers.radar_archive_fetcher import ArchiveRadarFeed as ArchiveRadarFetcher

_SCAN_TIME = datetime(2024, 5, 6, 2, 4, 1, tzinfo=timezone.utc)
_AZIMUTHS = (0.0, 90.0, 180.0, 270.0)
# scale, offset, bits per moment, as the radar sends them
_MOMENTS = {
    b"REF": (2.0, 66.0, 8), b"VEL": (2.0, 129.0, 8), b"SW": (2.0, 129.0, 8),
    b"ZDR": (16.0, 128.0, 16), b"PHI": (2.8361, 2.0, 16),
}


@pytest.fixture
def fetcher():
    f = ArchiveRadarFetcher("KICT", datetime(2024, 5, 6, tzinfo=timezone.utc))
    yield f
    f.shutdown()


# a synthetic Message 31 volume, framed as the ICD (and MetPy) expect

def _message(msg_type, body, *, fixed=False):
    size_hw = (16 + len(body)) // 2
    msg = bytes(12) + struct.pack(">HBBHHIHH", size_hw, 8, msg_type, 1, 20000, 0, 1, 1) + body
    return msg + bytes(2432 - len(msg)) if fixed else msg


def _vcp_message(angles):
    body = struct.pack(">HHHHBBBB4xHH2x", (22 + 46 * len(angles)) // 2, 2, 212, len(angles),
                       1, 1, 2, 2, 0, 0)
    for angle in angles:
        body += struct.pack(">HBB", round(angle * 2 ** 16 / 360), 0, 1) + bytes(42)
    return _message(5, body, fixed=True)


def _gate_codes(moment, sweep, ray, n_gates):
    # every code, including 0 (below threshold) and 1 (range folded)
    top = 255 if _MOMENTS[moment][2] == 8 else 1023
    return [(sweep * 37 + ray * 11 + g * 7) % (top + 1) for g in range(n_gates)]


def _radial(sweep, ray, n_rays, el_num, angle, moments, *, status=None, n_gates=6):
    if status is None:
        status = 0 if ray == 0 else 2 if ray == n_rays - 1 else 1
    blocks = [
        struct.pack(">1s3sHBBffhHfffffHH", b"R", b"VOL", 44, 1, 0, 37.65, -97.44,
                    400, 20, 0, 0, 0, 0, 0, 212, 0),
        struct.pack(">1s3sHHffHxx", b"R", b"RAD", 20, 4660, 0, 0, 2812),
    ]
    for name in moments:
        scale, offset, bits = _MOMENTS[name]
        codes = _gate_codes(name, sweep, ray, n_gates)
        gates = bytes(codes) if bits == 8 else struct.pack(f">{n_gates}H", *codes)
        blocks.append(struct.pack(">1s3sLHHHHhBBff", b"D", name.ljust(3), 0, n_gates, 2125, 250,
                                  0, 0, 0, bits, scale, offset) + gates + bytes(len(gates) % 2))
    head_size = 32 + 4 * len(blocks)
    ptrs, at = [], head_size
    for block in blocks:
        ptrs.append(at)
        at += len(block)
    head = struct.pack(">4sLHHfBxHBBBBfBBH", b"KICT", 0, 20000, ray + 1, _AZIMUTHS[ray % 4],
                       0, at, 1, status, el_num, 1, angle, 0, 0, len(blocks))
    return _message(31, head + struct.pack(f">{len(blocks)}L", *ptrs) + b"".join(blocks))


def _sweep_msgs(index, el_num, angle, moments, n_rays=4):
    return [_radial(index, r, n_rays, el_num, angle, moments) for r in range(n_rays)]


def _volume(sweeps, cuts=None, *, last_status=4):
    """sweeps: (angle, moments) per sweep, one bz2 record each."""
    cuts = [a for a, _ in sweeps] if cuts is None else cuts
    records = [_vcp_message(cuts)]
    for i, (angle, moments) in enumerate(sweeps):
        msgs = _sweep_msgs(i, i + 1, angle, moments)
        if i == 0:
            msgs[0] = _radial(0, 0, 4, 1, angle, moments, status=3)
        if i == len(sweeps) - 1:
            msgs[-1] = _radial(i, 3, 4, i + 1, angle, moments, status=last_status)
        records.append(b"".join(msgs))
    out = struct.pack(">9s3sLL4s", b"AR2V0006.", b"001", 20000, 0, b"KICT")
    for record in records:
        packed = bz2.compress(record)
        out += struct.pack(">l", len(packed)) + packed
    return out


_SPLIT_CUTS = [
    (0.5, [b"REF", b"ZDR", b"PHI"]), (0.5, [b"REF", b"VEL", b"SW"]),
    (0.9, [b"REF", b"ZDR", b"PHI"]), (0.9, [b"REF", b"VEL", b"SW"]),
    (1.3, [b"REF", b"VEL", b"SW", b"ZDR", b"PHI"]), (1.8, [b"REF", b"VEL", b"SW", b"ZDR", b"PHI"]),
]


def _metpy(data):
    from metpy.io import Level2File
    return Level2File(io.BytesIO(data))


# codes to values

def test_codes_convert_to_the_values_metpy_gives():
    data = _volume(_SPLIT_CUTS)
    parsed = _metpy(data)
    volume = Level2Volume(data)
    volume.read_all()
    assert len(volume.sweeps) == len(parsed.sweeps)
    for ours, theirs in zip(volume.sweeps, parsed.sweeps):
        for a, b in zip(ours, theirs):
            assert a.header.el_num == b.header.el_num and a.header.az_angle == b.header.az_angle
            assert a.radial_consts.nyq_vel == b.radial_consts.nyq_vel
            assert (a.vol_consts.lat, a.vol_consts.lon) == (b.vol_consts.lat, b.vol_consts.lon)
            assert set(a.moments) == set(b.moments)
            for name, (hdr, values) in b.moments.items():
                our_hdr, codes = a.moments[name]
                assert codes.dtype.kind == "u"                     # kept as raw codes
                assert (our_hdr.first_gate, our_hdr.gate_width) == (hdr.first_gate, hdr.gate_width)
                np.testing.assert_array_equal(
                    codes_to_values(codes, our_hdr.scale, our_hdr.offset),
                    values.astype(np.float32),
                )
    assert [c.el_angle for c in volume.vcp_info.els] == [e.el_angle for e in parsed.vcp_info.els]


def test_codes_below_threshold_and_range_folded_are_nan():
    codes = np.array([[0, 1, 2, 255]], dtype=np.uint8)
    values = codes_to_values(codes, [2.0], [66.0])
    assert np.isnan(values[0, :2]).all()
    np.testing.assert_allclose(values[0, 2:], [-32.0, 94.5])


# reading only the first sweeps

def _decode_both(fetcher, monkeypatch, data, product, tilt):
    volume = Level2Volume(data)
    monkeypatch.setattr(fetcher, "_get_parsed", lambda *args: volume)
    ours = fetcher._decode(_SCAN_TIME, data, product=product, tilt_idx=tilt)
    parsed = _metpy(data)
    monkeypatch.setattr(fetcher, "_get_parsed", lambda *args: parsed)
    theirs = fetcher._decode(_SCAN_TIME, data, product=product, tilt_idx=tilt)
    for attr in ("available_tilts", "available_products", "tilt_index", "tilt_deg",
                 "first_gate_m", "gate_width_m", "radar_lat", "radar_lon"):
        assert getattr(ours, attr) == getattr(theirs, attr), attr
    np.testing.assert_array_equal(ours.azimuths_deg, theirs.azimuths_deg)
    np.testing.assert_array_equal(ours.raw, theirs.raw)
    return volume, ours


@pytest.mark.parametrize("product, tilt, shown", [
    ("reflectivity", 0, 0), ("velocity", 0, 1), ("differential_reflectivity", 1, 0),
    ("velocity", 2, 3), ("spectrum_width", 3, 3),
])
def test_low_tilts_decode_from_the_first_records_only(fetcher, monkeypatch, product, tilt, shown):
    volume, scan = _decode_both(fetcher, monkeypatch, _volume(_SPLIT_CUTS), product, tilt)
    assert not volume.complete
    assert len(volume.sweeps) <= tilt + 3
    assert scan.tilt_index == shown
    assert scan.available_tilts == [0.5, 0.5, 0.9, 0.9, 1.3, 1.8]
    assert set(scan.available_products) == {
        "reflectivity", "velocity", "spectrum_width",
        "differential_reflectivity", "differential_phase",
    }


def test_a_kept_volume_reads_on_for_a_higher_tilt(fetcher, monkeypatch):
    data = _volume(_SPLIT_CUTS)
    volume = Level2Volume(data)
    monkeypatch.setattr(fetcher, "_get_parsed", lambda *args: volume)
    fetcher._decode(_SCAN_TIME, data, product="reflectivity", tilt_idx=0)
    before = len(volume.sweeps)
    scan = fetcher._decode(_SCAN_TIME, data, product="reflectivity", tilt_idx=4)
    assert scan.tilt_index == 4 and len(volume.sweeps) > before


def test_dealiasing_reads_the_nyquist_from_a_partial_read(fetcher, monkeypatch):
    data = _volume(_SPLIT_CUTS)
    volume = Level2Volume(data)
    monkeypatch.setattr(fetcher, "_get_parsed", lambda *args: volume)
    monkeypatch.setattr("core.velocity_processing.dealias", lambda vel, nyquist: vel)
    scan = fetcher._decode(_SCAN_TIME, data, product="velocity", tilt_idx=0,
                           velocity=raf.VelocityOptions(dealias=True))
    assert not volume.complete
    assert scan.velocity_processing == "dealiased (region-based, Nyquist 28.1 m/s)"


def test_the_displayed_scan_keeps_its_volume(fetcher):
    data = _volume(_SPLIT_CUTS)
    fetcher._target_scan = _SCAN_TIME
    fetcher._decode(_SCAN_TIME, data, product="reflectivity", tilt_idx=0)
    assert isinstance(fetcher._parsed_cache[_SCAN_TIME], Level2Volume)


# falling back to the whole volume

def test_a_shortened_volume_lists_only_the_scanned_tilts(fetcher, monkeypatch):
    # the scan strategy has two more cuts than were scanned (AVSET)
    data = _volume(_SPLIT_CUTS, cuts=[a for a, _ in _SPLIT_CUTS] + [2.4, 3.1])
    volume, scan = _decode_both(fetcher, monkeypatch, data, "reflectivity", 0)
    assert not volume.complete
    assert scan.available_tilts == [0.5, 0.5, 0.9, 0.9, 1.3, 1.8]


def test_a_volume_without_its_end_is_read_whole(fetcher, monkeypatch):
    data = _volume(_SPLIT_CUTS, last_status=2)
    volume, scan = _decode_both(fetcher, monkeypatch, data, "reflectivity", 0)
    assert volume.complete


def test_a_product_only_in_a_far_sweep_is_read_whole(fetcher, monkeypatch):
    sweeps = [(0.5, [b"REF"]), (0.5, [b"REF"]), (0.9, [b"REF"]), (1.3, [b"REF", b"VEL"])]
    volume, scan = _decode_both(fetcher, monkeypatch, _volume(sweeps), "velocity", 0)
    assert volume.complete and scan.tilt_index == 3


def test_a_later_sweep_nearer_the_requested_angle_is_read_whole(fetcher, monkeypatch):
    # SAILS: velocity at 0.5 only in the rescan at the end of the volume
    sweeps = [(0.5, [b"REF"]), (0.9, [b"REF", b"VEL"]), (1.3, [b"REF"]), (0.5, [b"REF", b"VEL"])]
    volume, scan = _decode_both(fetcher, monkeypatch, _volume(sweeps), "velocity", 0)
    assert volume.complete and scan.tilt_index == 3


def test_a_missed_cut_is_read_whole(fetcher, monkeypatch):
    data = _volume(_SPLIT_CUTS)
    # renumber sweep 1's radials as cut 3, leaving cut 2 empty
    head = struct.calcsize(">9s3sLL4s")
    out, off, n = data[:head], head, 0
    while off < len(data):
        size = struct.unpack_from(">l", data, off)[0]
        record = bz2.decompress(data[off + 4:off + 4 + size])
        if n == 2:
            record = b"".join(_radial(1, r, 4, 3, 0.5, _SPLIT_CUTS[1][1]) for r in range(4))
        packed = bz2.compress(record)
        out += struct.pack(">l", len(packed)) + packed
        off += 4 + size
        n += 1
    volume, scan = _decode_both(fetcher, monkeypatch, out, "reflectivity", 0)
    assert volume.complete


def test_legacy_message_1_volumes_go_to_metpy(fetcher, monkeypatch):
    data = (struct.pack(">9s3sLL4s", b"AR2V0001.", b"001", 13000, 0, b"KDDC")
            + _vcp_message([0.5]) + _message(1, bytes(100), fixed=True))
    with pytest.raises(UnsupportedLevel2):
        Level2Volume(data)
    sentinel = object()
    monkeypatch.setattr(raf, "_metpy_level2", lambda file_bytes: sentinel)
    assert fetcher._get_parsed(_SCAN_TIME, data) is sentinel


def test_plain_streams_are_read_like_records(fetcher, monkeypatch):
    # gunzipped pre-2016 archive files carry the messages without bz2
    head = struct.calcsize(">9s3sLL4s")
    data, off, plain = _volume(_SPLIT_CUTS), head, b""
    while off < len(data):
        size = struct.unpack_from(">l", data, off)[0]
        plain += bz2.decompress(data[off + 4:off + 4 + size])
        off += 4 + size
    volume, scan = _decode_both(fetcher, monkeypatch, data[:head] + plain, "velocity", 2)
    assert scan.tilt_index == 3
