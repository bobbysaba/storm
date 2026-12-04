"""ARCHIVE for browsers: the replay's day, prepared once so that each visitor
can run their own clock over it.

At startup the server plays the whole day through the same boards the mock-live
replay uses, writing down what a browser would have been told and when. The day
is cut into pieces of a few minutes, each holding the picture at its start and
the changes after it. A browser fetches the pieces around its clock and applies
them itself; nothing is worked out per visitor.

Things appear at their own times here, without the delay a live viewer has.
"""
import gzip
import json
import logging
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

import numpy as np

from core.observation import Observation
from web.hazard_text import HazardText
from web.hub import Hub
from web.replay.play import Day, Replay, utc

log = logging.getLogger(__name__)

STEP_S = 2              # as often as a replay's vehicles report
CHUNK_S = 300
# trail quantities that need no storm track (there is no TRACK in a browser)
TRAIL_DEFAULT = "theta_e"
TRAIL_WINDOWS_MIN = (5, 10, 15, 30, 60)


class _Recorder:
    """Stands where the replay has its hub, keeping what would have been sent."""

    def __init__(self, skip: tuple = ()):
        self.skip = skip                    # statuses ARCHIVE gets another way
        self.state: dict[str, str] = {}
        self.changes: list = []             # (time, key, message or None to forget it)
        self.now = 0

    def publish(self, fn: str, args: list, key: str | None = None) -> None:
        self._set(key, Hub.message(fn, args))

    def status(self, name: str, value, key: str | None = None) -> None:
        if name != "broker" and name not in self.skip:   # no broker on a recorded day
            self._set(key or f"status:{name}", json.dumps({name: value}, separators=(",", ":")))

    def forget(self, key: str) -> None:
        if self.state.pop(key, None) is not None:
            self.changes.append((self.now, key, None))

    def drop(self, key: str, fn: str, args: list) -> None:
        self.forget(key)                    # a browser knows how to take a key off

    @contextmanager
    def rebuild(self):
        yield

    def _set(self, key: str, message: str) -> None:
        if self.state.get(key) != message:
            self.state[key] = message
            self.changes.append((self.now, key, message))


class _AllTexts(HazardText):
    """Remembers every product any hazard of the day has had."""

    def __init__(self):
        super().__init__(fetch=lambda kind, identifier: "")
        self.products: dict[str, object] = {}

    def tag(self, layer: str, collections: list[str]) -> list[str]:
        tagged = super().tag(layer, collections)
        self.products.update(self._layers[layer])
        return tagged


def _pack(text: str) -> bytes:
    return gzip.compress(text.encode("utf-8"), compresslevel=6, mtime=0)


def _piece(state: dict[str, str], changes: list) -> bytes:
    # the messages are JSON already: put together as text, not parsed again
    kept = ",".join(f"{json.dumps(key)}:{message}" for key, message in state.items())
    after = ",".join(f"[{t},{json.dumps(key)},{message or 'null'}]" for t, key, message in changes)
    return _pack(f'{{"state":{{{kept}}},"changes":[{after}]}}')


class Archive:
    """What the HTTP server asks for on an ARCHIVE visitor's behalf. ``ready``
    is False until the day has been gone through (``build``)."""

    def __init__(self, day: Day, icon_for=lambda vid: None):
        self.day = day
        self._icon_for = icon_for
        self.ready = False
        self.index = b""
        self._chunks: list[bytes] = []
        self._trails: dict[str, bytes] = {}
        self._vehicles = None
        self._texts: _AllTexts | None = None
        self._radar = {scan["token"] for scan in day.radar}
        self._level2 = {scan["token"] for volume in day.level2
                        for scans in volume["scans"].values() for scan in scans.values()}
        self._volumes = [_pack(json.dumps(volume, separators=(",", ":"))) for volume in day.level2]
        self._satellite = {frame["token"] for frame in day.satellite}
        pack = lambda value: None if value is None else _pack(json.dumps(value, separators=(",", ":")))
        self._winds, self._soundings = pack(day.winds), pack(day.soundings)
        self._lidar = pack(day.lidar)
        self._sweeps = {scan["token"] for place in (day.lidar or {}).get("locations", [])
                        for scan in place["scans"]}
        self._launches = {f"{station}-{launch['t']}"
                          for station, found in (day.soundings or {}).get("stations", {}).items()
                          for launch in found}

    def start(self) -> None:
        """Build in the background, so the mock-live viewer is up at once."""
        def run():
            try:
                self.build()
            except Exception:
                log.exception("couldn't prepare ARCHIVE")
        threading.Thread(target=run, daemon=True).start()

    def build(self) -> None:
        day = self.day
        start, end = int(day.start), int(day.data_end)
        # with Level 2 volumes ARCHIVE shows those, as the desktop's does
        recorder = _Recorder(skip=("radar",) if day.level2 else ())
        replay = Replay(day, recorder, icon_for=self._icon_for, delayed=False)
        replay.texts = self._texts = _AllTexts()
        replay._rewind()

        def advance(t: int) -> None:
            recorder.now = replay._now = t
            replay._advance(t)

        advance(start)
        recorder.changes = []
        chunks, state, t = [], dict(recorder.state), start
        while t < end:
            boundary = min(t + CHUNK_S, end)
            while t < boundary:
                t = min(t + STEP_S, boundary)
                advance(t)
            chunks.append(_piece(state, recorder.changes))
            state, recorder.changes = dict(recorder.state), []
        self._chunks = chunks
        self._vehicles = replay._vehicles
        trails = self._build_trails()
        self.index = _pack(json.dumps({
            "start": start, "end": end, "chunk": CHUNK_S, "chunks": len(chunks),
            # the radar station's scans, for the time bar's ticks and scan buttons
            "scans": [v["t"] for v in day.level2 if start <= v["t"] <= end] if day.level2 else
                     sorted(s["t"] for s in day.radar
                            if s["product"] == "N0B" and start <= s["t"] <= end),
            # every volume's time, for picking the one at the clock
            "volumes": [v["t"] for v in day.level2],
            # with one-second vehicle observations the desktop plays at 1x
            "precision": bool(day.vehicles),
            "vehicles": len({vehicle for _, vehicle, _ in day.vehicles}),
            "trails": trails,
        }, separators=(",", ":")))
        self.ready = True
        log.info("ARCHIVE ready: %d pieces, %.1f MB", len(chunks), sum(map(len, chunks)) / 1e6)

    # -- trails ----------------------------------------------------------------
    def _build_trails(self) -> dict | None:
        """Each vehicle's values of each quantity, for the browser to draw the
        trails from. Returns what the controls need, or None without vehicles."""
        from core import derived, trails

        found: dict[str, list] = {}
        for t, vehicle, row in self.day.vehicles:
            _, lat, lon, temp, dew, speed, direction, pressure, _heading = row
            found.setdefault(vehicle, []).append(Observation(
                vehicle_id=vehicle, timestamp=utc(t), lat=lat, lon=lon, temperature_c=temp,
                dewpoint_c=dew, wind_speed_ms=speed, wind_dir_deg=direction, pressure_mb=pressure))
        if not found:
            return None
        quantities = [q for q in derived.QUANTITIES.values() if not q.needs_track]
        prepared = {}
        for vehicle, observations in found.items():
            columns = derived.observation_arrays(observations)
            prepared[vehicle] = (columns, derived.compute(columns))

        def listed(values: np.ndarray, places: int) -> list:
            return [None if v != v else round(v, places) for v in values.tolist()]

        for q in quantities:
            vehicles = {}
            for vehicle, (c, values) in prepared.items():
                vehicles[vehicle] = list(zip(
                    c["time"].astype(np.int64).tolist(), listed(c["lat"], 6), listed(c["lon"], 6),
                    listed(values[q.key], 3), listed(c["wind_speed"], 5), listed(c["wind_dir"], 1)))
            self._trails[q.key] = _pack(json.dumps(vehicles, separators=(",", ":")))
        colors = {kind: [trails.palette(kind)(i / 100) for i in range(101)] for kind in trails.PALETTES}
        return {"quantities": [[q.key, q.label, q.units, q.colormap] for q in quantities],
                "colors": colors, "default": TRAIL_DEFAULT, "windows": list(TRAIL_WINDOWS_MIN)}

    # -- what the HTTP server asks for ------------------------------------------
    def chunk(self, number: str) -> bytes | None:
        if not (number.isascii() and number.isdigit() and len(number) < 6):
            return None
        i = int(number)
        return self._chunks[i] if i < len(self._chunks) else None

    def volume(self, number: str) -> bytes | None:
        if not (number.isascii() and number.isdigit() and len(number) < 6):
            return None
        i = int(number)
        return self._volumes[i] if i < len(self._volumes) else None

    def trails(self, quantity: str) -> bytes | None:
        return self._trails.get(quantity)

    def winds(self) -> bytes | None:
        return self._winds

    def soundings(self) -> bytes | None:
        return self._soundings

    def lidar(self) -> bytes | None:
        return self._lidar

    # only names in the day's own lists reach a file
    def sweep(self, token: str) -> bytes | None:
        """One lidar sweep's gates, gzipped as the build wrote them."""
        if token not in self._sweeps:
            return None
        return (self.day.folder / "lidar" / f"{token}.json.gz").read_bytes()

    def sounding(self, token: str, kind: str) -> bytes | None:
        """A sounding's picture ("webp") or what its cursor line reads ("json")."""
        if token not in self._launches or kind not in ("webp", "json"):
            return None
        return (self.day.folder / "soundings" / f"{token}.{kind}").read_bytes()

    def texture(self, token: str, name: str) -> bytes | None:
        folder = "level2" if token in self._level2 else "radar" if token in self._radar else None
        if folder is None or name not in ("data", "az", "lut"):
            return None
        return (self.day.folder / folder / f"{token}.{name}.png").read_bytes()

    def image(self, token: str) -> bytes | None:
        if token not in self._satellite:
            return None
        return (self.day.folder / "satellite" / f"{token}.webp").read_bytes()

    def history(self, vehicle_id: str, since: float, until: float) -> dict | None:
        return self._vehicles.history(vehicle_id, since, until) if self._vehicles else None

    def text(self, key: str, when: float) -> dict | None:
        """The product a hazard had at ``when``."""
        from data.hazards import discussion

        product = self._texts.products.get(key) if self._texts else None
        if product is None:
            return None
        sent = [text for t, text in self.day.texts.get(f"{product.kind}|{product.identifier}", []) if t <= when]
        text = sent[-1] if sent else "(No discussion text found)"
        return {"title": product.title, "text": discussion.reflow(text)}


def at(archive: Archive, when: datetime) -> dict:
    """The picture at ``when``, as a browser would have it: {key: message}."""
    t = int(when.astimezone(timezone.utc).timestamp())
    index = json.loads(gzip.decompress(archive.index))
    i = max(0, min(index["chunks"] - 1, (t - index["start"]) // index["chunk"]))
    piece = json.loads(gzip.decompress(archive.chunk(str(i))))
    state = piece["state"]
    for changed, key, message in piece["changes"]:
        if changed > t:
            break
        if message is None:
            state.pop(key, None)
        else:
            state[key] = message
    return state
