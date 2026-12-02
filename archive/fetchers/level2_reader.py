"""Lean NEXRAD Level-2 (Message 31) reader for archive replay.

MetPy's Level2File decompresses and decodes a whole volume and turns every
gate of every moment into float64: ~1 s and ~470 MB for a 14-sweep volume,
when replay draws one moment of one sweep. This reader

- decompresses the volume's LDM records only as far as the sweeps asked for
  (low tilts come first in the file), and can carry on later, and
- keeps each moment as its raw uint8/uint16 codes (views into the
  decompressed record) plus scale/offset, so only the drawn sweep is
  converted (codes_to_values).

It hands back the parts of MetPy's structure the fetcher reads: .sweeps (lists
of Radial(header, vol_consts, elev_consts, radial_consts, moments), moments
keyed b"REF" → (header, codes)) and .vcp_info.els[i].el_angle. Sweeps are
split as MetPy splits them (a new one at each start-of-elevation radial,
padded with empty ones up to the radial's cut number).

It reads the ICD formats directly instead of overriding MetPy internals,
which MetPy can change in any release. Files it doesn't handle (legacy
Message 1 volumes, compressed radials) raise UnsupportedLevel2, for MetPy.
"""

import bz2
import struct
from collections import namedtuple

import numpy as np


class UnsupportedLevel2(ValueError):
    """Not a volume this reader handles; parse it with MetPy instead."""


_VOL_HDR = struct.Struct(">9s3sLL4s")                   # 24 bytes
_CTM = 12
_MSG_HDR = struct.Struct(">HBBHHIHH")                    # 16 bytes
_BLOCK = 2432                                            # legacy fixed-size message slot
_MSG31_HDR = struct.Struct(">4sLHHfBxHBBBBfBBH")         # 32 bytes
_DATA_BLOCK = struct.Struct(">4sLHHHHhBBff")             # 28 bytes
_VOL_LATLON = struct.Struct(">ff")                       # RVOL, at byte 8
_VOL_VCP = struct.Struct(">H")                           # RVOL, at byte 40
_RAD_CONSTS = struct.Struct(">HffH")                     # RRAD, at byte 6
_VCP_HDR = struct.Struct(">HHHHBBBB4xHH2x")              # 22 bytes
_VCP_EL = 46

# raw radial status (ICD): 0 start of elevation, 2 end of elevation,
# 3 start of volume, 4 end of volume, 5 start of the last elevation
_STARTS_SWEEP = (0, 3, 5)
_ENDS_SWEEP = (2, 4)
_UNSET = object()

Radial = namedtuple("Radial", "header vol_consts elev_consts radial_consts moments")
RadialHeader = namedtuple("RadialHeader", "az_num az_angle rad_status el_num el_angle")
VolConsts = namedtuple("VolConsts", "lat lon vcp")
RadConsts = namedtuple("RadConsts", "unamb_range nyq_vel")
# first_gate and gate_width in km, as MetPy gives them
MomentHeader = namedtuple(
    "MomentHeader", "name num_gates first_gate gate_width data_size scale offset"
)
VCPInfo = namedtuple("VCPInfo", "num els")
VCPCut = namedtuple("VCPCut", "el_angle waveform")


def codes_to_values(codes: np.ndarray, scale, offset) -> np.ndarray:
    """Physical values (float32) of raw moment codes, as MetPy computes them:
    (code - offset) / scale, NaN for 0 (below threshold) and 1 (range folded).

    scale and offset are scalars, or one per row of a 2-D codes array.
    """
    scale = np.asarray(scale, dtype=np.float64)
    offset = np.asarray(offset, dtype=np.float64)
    if codes.ndim == 2 and scale.ndim == 1:
        scale, offset = scale[:, None], offset[:, None]
    values = (codes.astype(np.float64) - offset) / scale
    values[codes <= 1] = np.nan
    return values.astype(np.float32)


def _messages(buf: bytes, off: int = 0):
    """(message type, offset of its body) for each non-padding message, with
    the framing of MetPy's Level2File._read_data."""
    end = len(buf)
    while off + _CTM + _MSG_HDR.size <= end:
        size_hw, _chan, msg_type, _seq, _date, _time, nseg, segnum = \
            _MSG_HDR.unpack_from(buf, off + _CTM)
        msg_bytes = _BLOCK
        if size_hw:
            if size_hw == 65535:
                msg_bytes = (nseg << 16 | segnum) + _CTM
            elif msg_type in (29, 31):
                msg_bytes = _CTM + 2 * size_hw
            yield msg_type, off + _CTM + _MSG_HDR.size
        off += msg_bytes


class Level2Volume:
    """One Message 31 volume, decoded on demand, sweep by sweep."""

    def __init__(self, data: bytes):
        if len(data) < _VOL_HDR.size or data[:4] not in (b"AR2V", b"ARCH"):
            raise UnsupportedLevel2("no Level-2 volume header")
        self._data = data
        self._offset = _VOL_HDR.size
        # bz2 LDM records (2008+), or one plain stream (gunzipped .gz files)
        self._bz2 = data[self._offset + 4:self._offset + 7] == b"BZh"
        self._sweeps: list[list] = []
        self._closed = 0          # leading entries of _sweeps that are finished
        self._trust_partial = True
        self._last_sweep = _UNSET
        self.vcp_info = None
        self.complete = False
        # the metadata record (scan strategy), and for a plain stream the
        # whole file: a legacy volume is caught here
        self._read_record()

    @property
    def sweeps(self) -> list[list]:
        """The finished sweeps (all of them once the whole file is read)."""
        return self._sweeps if self.complete else self._sweeps[:self._closed]

    def read_through(self, n_sweeps: int) -> None:
        """Decode records until n_sweeps non-empty sweeps are finished, or
        the file ends."""
        while not self.complete and (
            not self._trust_partial
            or sum(1 for s in self._sweeps[:self._closed] if s) < n_sweeps
        ):
            self._read_record()

    def read_all(self) -> None:
        while not self.complete:
            self._read_record()

    def last_sweep_number(self) -> int | None:
        """The cut number of the volume's final radial, if it ends the volume.

        The scan strategy lists cuts that a shortened volume (AVSET, or a
        VCP change) never scans, so this is what bounds the sweep count
        without decoding the whole file: it decompresses only the last
        record.
        """
        if self._last_sweep is _UNSET:
            self._last_sweep = self._find_last_sweep_number()
        return self._last_sweep

    def _find_last_sweep_number(self) -> int | None:
        data = self._data
        if self._bz2:
            off, last = _VOL_HDR.size, None
            while off + 4 <= len(data):
                last = off
                off += 4 + abs(int.from_bytes(data[off:off + 4], "big", signed=True))
            if last is None or off != len(data) or last == _VOL_HDR.size:
                return None
            size = abs(int.from_bytes(data[last:last + 4], "big", signed=True))
            try:
                buf = bz2.decompress(data[last + 4:last + 4 + size])
            except (OSError, ValueError):
                return None
            start = 0
        else:
            buf, start = data, _VOL_HDR.size
        final = None
        for msg_type, body in _messages(buf, start):
            if msg_type == 31:
                final = body
        if final is None:
            return None
        status, el_num = struct.unpack_from(">B B", buf, final + 21)
        return el_num if status & 0x0F == 4 else None

    def _read_record(self) -> None:
        data, off = self._data, self._offset
        if off >= len(data):
            self._finish()
            return
        if self._bz2:
            size = abs(int.from_bytes(data[off:off + 4], "big", signed=True))
            try:
                record = bz2.decompress(data[off + 4:off + 4 + size])
            except (OSError, ValueError):
                # MetPy keeps what came before a bad block too
                self._finish()
                return
            self._offset = off + 4 + size
        else:
            record = data
            self._offset = len(data)
        self._read_messages(record, 0 if self._bz2 else off)
        if self._offset >= len(data):
            self._finish()

    def _finish(self) -> None:
        self.complete = True
        self._closed = len(self._sweeps)

    def _read_messages(self, buf: bytes, start: int) -> None:
        for msg_type, body in _messages(buf, start):
            if msg_type == 31:
                self._read_msg31(buf, body)
            elif msg_type == 5:
                self._read_msg5(buf, body)
            elif msg_type == 1:
                raise UnsupportedLevel2("legacy Message 1 volume")

    def _read_msg5(self, buf: bytes, at: int) -> None:
        size_hw, _ptype, num, n_cuts, *_ = _VCP_HDR.unpack_from(buf, at)
        if not size_hw:
            return
        at += _VCP_HDR.size
        els = []
        for i in range(n_cuts):
            raw_angle, _chan, waveform = struct.unpack_from(">HBB", buf, at + i * _VCP_EL)
            els.append(VCPCut(raw_angle * 360.0 / 2 ** 16, waveform))
        self.vcp_info = VCPInfo(num, els)

    def _read_msg31(self, buf: bytes, start: int) -> None:
        (_stid, _ms, _date, az_num, az_angle, compression, _rad_len, _spacing,
         status, el_num, _sector, el_angle, _blank, _az_mode, n_blocks) = \
            _MSG31_HDR.unpack_from(buf, start)
        if compression:
            raise UnsupportedLevel2("compressed Message 31 radial")
        status &= 0x0F
        vol = rad = None
        moments = {}
        for ptr in struct.unpack_from(f">{n_blocks}L", buf, start + _MSG31_HDR.size):
            if not ptr:
                continue
            at = start + ptr
            kind = buf[at:at + 4]
            if kind[:1] == b"D":
                (_t, _r, n_gates, first, width, _tover, _snr, _rec, bits, scale, offset) = \
                    _DATA_BLOCK.unpack_from(buf, at)
                codes = np.frombuffer(
                    buf, dtype=">u1" if bits == 8 else ">u2",
                    count=n_gates, offset=at + _DATA_BLOCK.size,
                )
                name = kind[1:].strip()
                moments[name] = (
                    MomentHeader(name, n_gates, first * 0.001, width * 0.001, bits, scale, offset),
                    codes,
                )
            elif kind == b"RVOL":
                lat, lon = _VOL_LATLON.unpack_from(buf, at + 8)
                vol = VolConsts(lat, lon, _VOL_VCP.unpack_from(buf, at + 40)[0])
            elif kind == b"RRAD":
                unamb, _nh, _nv, nyq = _RAD_CONSTS.unpack_from(buf, at + 6)
                rad = RadConsts(unamb * 0.1, nyq * 0.01)

        # sweep split as MetPy's Level2File._add_sweep
        sweeps = self._sweeps
        if status in _STARTS_SWEEP:
            sweeps.append([])
        while len(sweeps) < el_num:
            sweeps.append([])
        if not sweeps:
            sweeps.append([])
        if len(sweeps) - 1 < self._closed:
            # more for a sweep already taken as finished: trust nothing
            # short of the whole file
            self._trust_partial = False
        # every sweep before the newest one is finished
        self._closed = max(self._closed, len(sweeps) - 1)
        sweeps[-1].append(Radial(
            RadialHeader(az_num, az_angle, status, el_num, el_angle), vol, None, rad, moments,
        ))
        if status in _ENDS_SWEEP:
            self._closed = len(sweeps)
