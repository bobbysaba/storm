"""From the headless core to the hub: hazards as they arrive, vehicles with
their age, and the team's shared map items until they expire."""
import json
import logging
import threading
from bisect import bisect_right
from datetime import datetime, timedelta, timezone

import numpy as np

from core import live_vehicles, units
from core.annotation import ANNOTATION_TYPE_MAP
from core.drawing import DRAWING_TYPE_MAP, FRONT_TYPE_KEYS
from core.live_vehicles import LiveVehicles
from core.scan_sector import ScanSector, feature_collection
from core.vehicle_history import VehicleHistoryStore
from network.expiry import seconds_until_reset
from ui import palette as P
from web.hub import Hub
from web.plots import vehicle_plot

log = logging.getLogger(__name__)

# by age tier (core/live_vehicles.py): fresh, caution, aging, stale
AGE_COLORS = (P.OK, P.WARN, P.WARN_5, P.ERROR)

# how far back a vehicle's timeseries goes
HISTORY_S = 12 * 3600
# how far back a loop frame can show a vehicle's plot, as long as its track
PAST_PLOTS_S = 90 * 60

# which feed event sets which page function, and the key it is kept under
HAZARD_CALLS = {
    "spc_received": ("stormSetSpcGeoJSON", "spc"),
    "nws_received": ("stormSetNwsWarningsGeoJSON", "nws"),
    "spc_watches_received": ("stormSetSpcWatchesGeoJSON", "watches"),
    "spc_mds_received": ("stormSetSpcMdsGeoJSON", "mds"),
}


def relay_hazards(feed, hub: Hub, texts=None) -> None:
    """Fetch every hazard layer, for Day 1, and send what arrives. Which layers
    a visitor sees is theirs to choose in the page, so the feed doesn't depend
    on who is looking."""
    for key in ("MRGL", "SLGHT", "ENH", "MDT", "HIGH"):
        feed.set_spc_category_enabled(key, True)
    for key in ("tor", "wind", "hail", "prob", "sig"):
        feed.set_spc_product_enabled(key, True)
    feed.set_spc_watches_enabled(True)
    feed.set_spc_mds_enabled(True)
    feed.set_nws_enabled(True)
    for event, (fn, key) in HAZARD_CALLS.items():
        def send(*args, fn=fn, key=key):
            args = texts.tag(key, list(args)) if texts else list(args)
            hub.publish(fn, args, key=key)
        getattr(feed, event).connect(send)
    feed.fetch_error.connect(lambda msg: log.warning("hazards: %s", msg))


def relay_broker(client, hub: Hub, configured: bool) -> None:
    """The server's own broker connection, for the status pill: "ok",
    "offline", or "none" without a [mqtt] host. Never why: that can name the
    broker."""
    hub.status("broker", "offline" if configured else "none")
    client.connected.connect(lambda: hub.status("broker", "ok"))
    client.disconnected.connect(lambda _code: hub.status("broker", "offline"))
    client.connect_failed.connect(lambda _why: hub.status("broker", "offline"))


def describe(v, age_min: float) -> dict:
    """What the vehicle panel shows for one vehicle, worded and in the units the
    desktop uses (ui/app/main_window_vehicles.py)."""
    obs = v.latest_obs
    temp = lambda c: "--" if c is None else f"{units.temp(c):.0f}{units.temp_label()}"
    wind = (f"{obs.wind_speed_ms * 1.94384:.0f}kt @ {obs.wind_dir_deg:.0f}°"
            if obs.wind_speed_ms is not None and obs.wind_dir_deg is not None else "--")
    tier = live_vehicles.age_tier(age_min)
    return {"id": v.id, "type": v.icon_type, "tier": tier, "color": AGE_COLORS[tier],
            "age": live_vehicles.age_label(age_min), "lat": v.lat, "lon": v.lon,
            "time": obs.timestamp.astimezone(timezone.utc).strftime("%d %b %Y %H%M UTC"),
            "temp": temp(obs.temperature_c), "dew": temp(obs.dewpoint_c), "wind": wind,
            "pres": "--" if obs.pressure_mb is None else f"{obs.pressure_mb:.1f}mb",
            "met": live_vehicles.has_met_data(obs)}


class VehicleBoard:
    """The team's vehicles, kept like the desktop's and sent to the hub: a
    marker, a panel entry and a station plot per vehicle, recolored as its data
    ages, gone after live_vehicles.HIDE_AFTER_MIN. Safe to call from any
    thread."""

    def __init__(self, hub: Hub, icon_for=lambda vid: None, plots=None):
        self._hub = hub
        self._plots = plots
        # what each vehicle's plot has shown: id -> (times, (key, color) of each)
        self._past: dict[str, tuple[list, list]] = {}
        self._lock = threading.Lock()
        self._live = LiveVehicles(VehicleHistoryStore(), icon_for=icon_for)
        self._shown: dict[str, str] = {}        # the age each one was last sent with
        self._sent_age: dict[str, float] = {}

    @staticmethod
    def _key(vehicle_id: str) -> str:
        return f"vehicle:{vehicle_id}"

    def on_obs(self, obs, now: datetime | None = None) -> None:
        if obs.lat is None or obs.lon is None or obs.timestamp is None:
            return
        age = live_vehicles.age_minutes(obs, now)
        with self._lock:
            if age > live_vehicles.HIDE_AFTER_MIN:
                self._forget(obs.vehicle_id)
                return
            v, _ = self._live.update(obs)
            self._marker(v, age)
            self._entry(v, age)
            self._plot(v, obs)

    def history(self, vehicle_id: str, since: float = 0.0, until: float | None = None) -> dict | None:
        """The vehicle's observations after ``since``, oldest first, as the
        desktop's timeseries plots them: [epoch, temperature, dewpoint, wind
        kt, wind direction, pressure mb]. None for a vehicle not on the map.
        ``until`` is an ARCHIVE visitor's clock: nothing later is given, and the
        vehicle needn't be on the map at the end of the day."""
        with self._lock:
            if until is None and vehicle_id not in self._live.vehicles:
                return None
            kept = self._live.history.get(vehicle_id)
            if kept is None:
                if vehicle_id not in self._live.vehicles:
                    return None
                return {"temp": units.temp_label(), "rows": []}
            times = kept.times
            end = len(times) if until is None else int(np.searchsorted(times, until, side="right"))
            first = max(since, (times[end - 1] - HISTORY_S) if end else 0.0)
            start = int(np.searchsorted(times, first, side="right"))
            columns = [units.temp(kept.column("temperature_c")[start:end].astype(np.float64)),
                       units.temp(kept.column("dewpoint_c")[start:end].astype(np.float64)),
                       kept.column("wind_speed_ms")[start:end].astype(np.float64) * 1.94384,
                       kept.column("wind_dir_deg")[start:end].astype(np.float64),
                       kept.column("pressure_mb")[start:end].astype(np.float64)]
            when = times[start:end].tolist()
        values = [[None if v != v else round(v, 2) for v in column.tolist()] for column in columns]
        return {"temp": units.temp_label(), "rows": [list(row) for row in zip(when, *values)]}

    def positions_at(self, when: datetime) -> dict:
        """Where each vehicle was at ``when``, {id: [lat, lon, plot token]},
        without the ones not heard from by then; no token without a plot. The
        radar and satellite loops show these."""
        t = when.timestamp()
        found = {}
        with self._lock:
            for v in self._live.vehicles.values():
                pos = v.track.position_at(t)
                if not pos:
                    continue
                found[v.id] = list(pos)
                times, shown = self._past.get(v.id, ((), ()))
                at = bisect_right(times, t) - 1
                if at >= 0:
                    # adding again keeps a live server able to render it
                    found[v.id].append(self._plots.add(*shown[at]))
        return found

    def tick(self, now: datetime | None = None) -> None:
        """Recolor the vehicles whose data has aged into another tier, and
        remove the ones that have gone quiet."""
        now = now or datetime.now(timezone.utc)
        with self._lock:
            for v in list(self._live.vehicles.values()):
                age = live_vehicles.age_minutes(v.latest_obs, now)
                if age > live_vehicles.HIDE_AFTER_MIN:
                    self._forget(v.id)
                    continue
                # the age text changes every minute, the marker's color less
                # often, and not on the same beat: "3m" spans the change at 3
                recolor = live_vehicles.age_tier(age) != live_vehicles.age_tier(self._sent_age[v.id])
                if recolor:
                    self._marker(v, age)
                if recolor or live_vehicles.age_label(age) != self._shown[v.id]:
                    self._entry(v, age)

    def _marker(self, v, age: float) -> None:
        self._hub.publish(
            "stormAddVehicle",
            [v.id, v.lat, v.lon, AGE_COLORS[live_vehicles.age_tier(age)], v.icon_type, v.id, False],
            key=self._key(v.id))

    def _plot(self, v, obs) -> None:
        if self._plots is None:
            return
        shows = vehicle_plot(obs)
        times, past = self._past.setdefault(v.id, ([], []))
        t = obs.timestamp.timestamp()
        if not times or t > times[-1]:
            times.append(t)
            past.append(shows)
            old = bisect_right(times, t - PAST_PLOTS_S)
            del times[:old], past[:old]
        self._hub.status("plot", {"id": v.id, "lat": v.lat, "lon": v.lon,
                                  "token": self._plots.add(*shows)}, key=f"plot:{v.id}")

    def _entry(self, v, age: float) -> None:
        self._shown[v.id] = live_vehicles.age_label(age)
        self._sent_age[v.id] = age
        self._hub.status("vehicle", describe(v, age), key=f"panel:{v.id}")

    def _forget(self, vehicle_id: str) -> None:
        self._live.vehicles.pop(vehicle_id, None)
        self._shown.pop(vehicle_id, None)
        self._sent_age.pop(vehicle_id, None)
        self._past.pop(vehicle_id, None)
        self._hub.forget(f"panel:{vehicle_id}")
        self._hub.forget(f"plot:{vehicle_id}")
        self._hub.drop(self._key(vehicle_id), "stormRemoveVehicle", [vehicle_id])


# the page functions each kind of shared item is drawn and removed with
ITEM_CALLS = {
    "annotation": ("stormAddAnnotation", "stormRemoveAnnotation"),
    "drawing": ("stormAddDrawing", "stormRemoveDrawing"),
    "cone": ("stormAddStormCone", "stormRemoveStormCone"),
}
CONE_LIFE = timedelta(hours=1)          # as on the desktop


# what a click on a shared item shows: what its dialog on the desktop does
def _annotation_details(a) -> dict:
    meta = ANNOTATION_TYPE_MAP.get(a.type_key, {"symbol": "?", "label": str(a.type_key), "color": P.ACCENT})
    return {"symbol": meta["symbol"], "color": meta["color"], "title": meta["label"],
            "place": f"LAT {float(a.lat):.4f}   LON {float(a.lon):.4f}",
            "fields": [["Note", str(a.label or "") or "--"]]}


def _drawing_details(d) -> dict:
    meta = DRAWING_TYPE_MAP.get(d.drawing_type, {"label": str(d.drawing_type), "color": P.ACCENT})
    fields = [] if d.drawing_type in FRONT_TYPE_KEYS else [["Title", str(d.title or "") or "--"]]
    return {"symbol": "", "color": meta["color"], "title": meta["label"], "fields": fields}


def _cone_details(c) -> dict:
    return {"symbol": "⟶", "color": P.ACCENT, "title": "Storm Motion Cone",
            "hint": "Heading is the direction the storm is coming from.",
            "fields": [["Speed", f"{float(c.speed_kts):.0f} kts"], ["Heading", f"{int(c.heading)}°"]]}


class ItemBoard:
    """The team's annotations, drawings, storm cones and scan sectors, read
    only.

    The desktop is started fresh each field day; this server isn't, so it
    expires items itself: annotations, drawings and scan sectors at the daily
    reset after they last arrived (when the broker drops them too), cones an hour after
    they were made. Safe to call from any thread."""

    def __init__(self, hub: Hub, daily_reset_utc: int):
        self._hub = hub
        self._reset_hour = daily_reset_utc
        self._lock = threading.Lock()
        self._expires: dict[tuple[str, str], datetime] = {}
        self._scans: dict[str, ScanSector] = {}     # by vehicle id

    def listen(self, annotations, drawings, cones, scans) -> None:
        """Take the items from the four syncs (network/*_sync.py)."""
        annotations.annotation_received.connect(self.on_annotation)
        annotations.annotation_deleted.connect(lambda item_id, _at: self.remove("annotation", item_id))
        drawings.drawing_received.connect(self.on_drawing)
        drawings.drawing_deleted.connect(lambda item_id: self.remove("drawing", item_id))
        cones.cone_received.connect(self.on_cone)
        cones.cone_deleted.connect(lambda item_id: self.remove("cone", item_id))
        scans.scan_received.connect(self.on_scan)

    def on_annotation(self, a, now: datetime | None = None) -> None:
        if a.type_key == "storm_motion":        # drawn as a cone, never a marker
            self.remove("annotation", a.id)
            return
        self._add("annotation", a.id, [a.id, float(a.lat), float(a.lon), str(a.type_key), str(a.label or "")],
                  _annotation_details(a), self._next_reset(now))

    def on_drawing(self, d, now: datetime | None = None) -> None:
        self._add("drawing", d.id, [d.id, json.dumps(d.to_dict())], _drawing_details(d), self._next_reset(now))

    def on_cone(self, c, now: datetime | None = None) -> None:
        made = c.created_at if c.created_at.tzinfo else c.created_at.replace(tzinfo=timezone.utc)
        if made + CONE_LIFE <= (now or datetime.now(timezone.utc)):
            self.remove("cone", c.id)
            return
        self._add("cone", c.id, [c.id, json.dumps(c.build_geojson()), float(c.lat), float(c.lon)],
                  _cone_details(c), made + CONE_LIFE)

    def on_scan(self, scan, now: datetime | None = None) -> None:
        """One vehicle's current scan sector; an inactive one takes it off."""
        if not scan.active:
            self.remove("scan", scan.vehicle_id)
            return
        with self._lock:
            self._expires["scan", scan.vehicle_id] = self._next_reset(now)
            self._scans[scan.vehicle_id] = scan
            self._send_scans()

    def tick(self, now: datetime | None = None) -> None:
        now = now or datetime.now(timezone.utc)
        with self._lock:
            for kind, item_id in [k for k, until in self._expires.items() if until <= now]:
                self._remove_locked(kind, item_id)

    def remove(self, kind: str, item_id: str) -> None:
        with self._lock:
            self._remove_locked(kind, item_id)

    def _send_scans(self) -> None:
        # the page takes them all at once, as the desktop sends them
        self._hub.publish("stormSetScanSectors", [json.dumps(feature_collection(list(self._scans.values())))],
                          key="scans")

    def _next_reset(self, now: datetime | None) -> datetime:
        now = now or datetime.now(timezone.utc)
        return now + timedelta(seconds=seconds_until_reset(self._reset_hour, now))

    def _add(self, kind: str, item_id: str, args: list, details: dict, until: datetime) -> None:
        with self._lock:
            self._expires[kind, item_id] = until
            self._hub.publish(ITEM_CALLS[kind][0], args, key=f"{kind}:{item_id}")
            self._hub.status("item", {"kind": kind, "id": item_id, **details}, key=f"info:{kind}:{item_id}")

    def _remove_locked(self, kind: str, item_id: str) -> None:
        self._expires.pop((kind, item_id), None)
        if kind == "scan":
            if self._scans.pop(item_id, None):
                self._send_scans()
            return
        self._hub.forget(f"info:{kind}:{item_id}")
        self._hub.drop(f"{kind}:{item_id}", ITEM_CALLS[kind][1], [item_id])
