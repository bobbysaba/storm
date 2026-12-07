"""Server-side runtime for VIEWER, MONITOR and VEHICLE: starts feeds and sessions, pushes map calls and state
over the ``Hub``, answers browser commands, and serves dynamic radar/satellite/
plot/hazard assets."""
from __future__ import annotations

import json
import logging
import threading
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path

from archive.recorder import Recorder
from archive.vehicle_speed import calculate_vehicle_speed, format_vehicle_speed
import config
import runtime_flags
from core.annotation import Annotation
from core.drawing import DRAWING_TYPE_MAP, DrawingAnnotation
from core.geo import haversine_km
from core.live_vehicles import LiveVehicles
from core.scan_sector import ScanSector, feature_collection as scan_sector_feature_collection
from core.storm_cone import StormCone
from core.storm_track import TABLE_TIME_FORMAT
from core.vehicle_history import VehicleHistoryStore
from core.timers import RepeatingTimer
from data import deployment_locations
from data.fetchers.contour_fetcher import ContourFeed
from data.fetchers.obs_sounding_fetcher import ObsSoundingFeed
from data.fetchers.overlay_fetcher import publish_overlays
from data.fetchers.routing_fetcher import RoutingFeed, fmt_distance, fmt_duration
from data.fetchers.satellite_fetcher import SatelliteFeed
from data.satellite.frames import MESO_RADAR_TOLERANCE_S
from data.fetchers.sounding_fetcher import SoundingFeed
from data.fetchers.source_sounding_fetcher import SourceSoundingFeed
from data.fetchers.surface_fetcher import SurfaceFeed
from data.hazards.feed import HazardFeed
from data.ingest.gps_reader import GPSFeed
from data.ingest.obs_file_watcher import ObsFileFeed
from data.radar.feed import RadarFeed, normalize_site, site_has_product
from data.radar.stations import NEXRAD_SITES, NOT_NEAREST_SITES
from data.stations.sounding_stations import STATIONS as RAOB_STATIONS, build_stations_geojson
from network import shared_items as net_shared_items
from network.annotation_sync import AnnotationSync
from network.broker import BrokerClient
from network.drawing_sync import DrawingSync
from network.scan_sector_sync import ScanSectorSync
from network.storm_cone_sync import StormConeSync
from network.vehicle_sync import VehicleSync
from session.base_layers import BaseLayersSession
from session.contour import ContourSession
from session.hazards import SPC_DAY_PRODUCTS, HazardSession
from session.loop import LoopSession, Playback
from session.map_tools import (
    MapToolsSession,
    drawing_points_prompt,
    drawing_short_prompt,
    fix_prompt,
    tool_mode,
)
from session.radar import FRAMES, LIVE_MAX_AGE, PRODUCTS as RADAR_PRODUCTS, RadarBoard, RadarSession
from session.satellite import SatelliteSession
from session.shared_items import SharedItemSession
from session.sounding import SoundingSession
from session.status import StatusSession
from session.surface import SurfaceSession
from session.track import TrackSession
from session.trails import TrailSession
from session.vehicles import VehicleSession
from settings import code_providers
from ui.layers.surface_plot_layer import _surface_obs_fingerprint, set_fresh_minutes, thin_stations
from web.hazard_text import HazardText
from web.hub import Hub, SessionPublisher
from web.plots import RenderedPlots, drop_vehicle_plot, publish_vehicle_plot
from web.relay import AGE_COLORS
from webapp.soundings import SoundingPlots
from webapp.store import SettingsStore
from webapp.vehicle_history import series_payload
from webapp.tiles import Tiles
from webapp.track_commands import TrackCommands

log = logging.getLogger(__name__)

MAX_SAT_FRAMES = 24
LIVE_SPEEDS = [(250, "4x"), (500, "2x"), (800, "1.2x"), (1200, "0.8x")]
RADAR_LABELS = {
    "N0B": "REFLECTIVITY (SR)",
    "N0U": "VELOCITY",
    "N0C": "CORR COEFF",
    "N0K": "SPEC DIFF PHASE",
}
_NWS_FILTER_KEY = "hazards/nws_filter"


class _HazardFilterStore:
    def __init__(self, store: SettingsStore):
        self._store = store

    def load(self) -> set[str] | None:
        val = self._store.get(_NWS_FILTER_KEY, None)
        return set(val) if isinstance(val, list) else None

    def save(self, codes: set[str] | None) -> None:
        if codes is None:
            self._store.remove(_NWS_FILTER_KEY)
        else:
            self._store.set(_NWS_FILTER_KEY, sorted(codes))


class LiveMenuInputs:
    """Right-click context menu inputs backed by the live sessions."""

    def __init__(self, runtime: LiveRuntime):
        self._rt = runtime

    def mode(self): return self._rt.mode
    def hrrr(self): return True
    def annotations(self): return True
    def cones(self): return True
    def radar_sites(self): return self._rt.radar_sites
    def radar_excluded(self): return NOT_NEAREST_SITES
    def provider_sounding(self): return self._rt.sounding.last_provider
    def annotation_type(self, annotation_id):
        ann = self._rt.shared_items.annotations.get(annotation_id)
        return None if ann is None else ann.type_key
    def drawing_title(self, drawing_id):
        drw = self._rt.shared_items.drawings.get(drawing_id)
        return None if drw is None else drw.title
    def vehicle_followable(self, vehicle_id): return vehicle_id in self._rt.live_vehicles.vehicles
    def vehicle_timeseries(self, vehicle_id): return bool(self._rt.live_vehicles.history.get(vehicle_id))


class _LoopInputs:
    def __init__(self, rt: LiveRuntime):
        self._rt = rt

    def radar_enabled(self):
        radar = self._rt.radar
        return radar.enabled and bool(radar.scans())
    def radar_playback(self):
        scans = self._rt.radar.scans()
        return Playback([s.scan_time for s in scans], self._rt.radar.frame,
                        self._rt.radar.looping, self._rt.radar.at_latest)

    def satellite_mode(self): return self._rt.satellite.mode
    def satellite_frames(self, mode): return self._rt.satellite.frames(mode)
    def satellite_playback(self):
        frames = self._rt.satellite.frames()
        return Playback([f.timestamp for f in frames], self._rt.satellite.frame,
                        self._rt.satellite.looping, self._rt.satellite.at_latest)

    def vehicles(self):
        return [v for vid, v in self._rt.live_vehicles.vehicles.items()
                if vid not in self._rt.hidden_vehicles]


def _lite_thin(items: list) -> list:
    """Lite mode keeps one surface station per grid cell."""
    if runtime_flags.FLAGS.lite_mode:
        return thin_stations(items, runtime_flags.LITE_STATION_CELL_DEG)
    return items


def _num(value):
    """A JSON-safe float: None for missing or NaN (the history store keeps NaN)."""
    if value is None:
        return None
    value = float(value)
    return None if value != value else round(value, 2)


def _nearest_site(lat: float, lon: float) -> str:
    candidates = [s for s in NEXRAD_SITES if s[0] not in NOT_NEAREST_SITES]
    return min(candidates, key=lambda s: haversine_km(lat, lon, s[2], s[3]))[0]


def _load_deploy_locs_geojson(where: str) -> str | None:
    """PREV LOCS' points as GeoJSON, from ``[map] deployment_locations`` (a
    CSV file or URL); None when unset or unreadable."""
    if not where:
        return None
    try:
        points = deployment_locations.read(where)
    except (OSError, ValueError) as exc:     # URLError is an OSError
        log.warning("PREV LOCS: can't read %s: %s", where, exc)
        return None
    return json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [p["lon"], p["lat"]]},
         "properties": {k: v for k, v in p.items() if k not in ("lat", "lon")}}
        for p in points]})


class LiveRuntime(TrackCommands):
    """Owns all live feeds and sessions for a launched browser session."""

    _SCAN_KEY_PREFIX = "scan_sector"
    _RECORD_KEY = "monitor/record"

    def __init__(self, hub: Hub | SessionPublisher, store: SettingsStore, settings, tiles: Tiles,
                 mode: str = "viewer", admin: bool = False, vehicle_id: str = "",
                 data_dir: str = "", obs_layout: str = "", vehicle_icon: str = "car",
                 status: StatusSession | None = None,
                 launch_layers: frozenset = frozenset(),
                 launch_satellite: str = "",
                 launch_obs: frozenset = frozenset(),
                 radar_resolution: int = -1,
                 explicit_layers: bool = False):
        self.hub = hub
        self.store = store
        self.settings = settings
        self.tiles = tiles
        self.mode = mode
        self.admin = admin
        self.vehicle_id = vehicle_id or ""
        self.data_dir = data_dir or ""
        self.obs_layout = obs_layout or ""
        self.vehicle_icon = vehicle_icon or getattr(getattr(settings, "archive", None), "vehicle_icon", "car") or "car"
        self.status = status
        self._launch_layers = frozenset(launch_layers)
        self._launch_satellite = str(launch_satellite or "")
        self._launch_obs = frozenset(launch_obs)
        self._radar_resolution = int(radar_resolution)
        self._has_explicit_layers = bool(explicit_layers)
        self._gps_reader: GPSFeed | None = None
        self._obs_watcher: ObsFileFeed | None = None
        self._lock = threading.Lock()
        self._started = False
        self._click_mode = ""
        self._pending_fix = None

        # Radar
        self.radar_sites = [{"site_id": s, "name": n, "lat": lat, "lon": lon}
                            for s, n, lat, lon in NEXRAD_SITES]
        self._radar_gl_failed = bool(
            runtime_flags.FLAGS.no_webgl
            or store.get("map/no_webgl", False)
        )
        self._radar_stations_visible = False
        self._radar_opacity = 0.75
        self._radar_speed_ms = 500
        self.radar = RadarSession(feed=RadarFeed(backfill=FRAMES))
        self.radar_board = RadarBoard(hub, positions_at=self._positions_at)
        self.radar_board.attach(self.radar)
        self._radar_timer = RepeatingTimer(self._advance_radar, self._radar_speed_ms)
        default_site = _nearest_site(config.HOME_LAT, config.HOME_LON)
        self.radar.configure(default_site, RADAR_PRODUCTS[0])
        self._radar_product_probe: dict[tuple[str, str], bool] = {}

        # Satellite
        self._sat_speed_ms = 500
        self._sat_opacity = 0.75
        self._sat_dimmed = False
        self._sat_shown_time = ""
        self._sat_frames: OrderedDict[str, tuple[bytes, str]] = OrderedDict()
        self._meso_available: dict[int, bool] = {1: False, 2: False}
        self.satellite = SatelliteSession(feed=SatelliteFeed(aws_meso=True))
        self._sat_timer = RepeatingTimer(self._advance_satellite, self._sat_speed_ms)

        # Hazards
        self.hazard_text = HazardText()
        self.hazards = HazardSession(feed=HazardFeed(), store=_HazardFilterStore(store))
        self._cwa_visible = False

        # Surface
        self.surface_plots = RenderedPlots()
        self._surface_drawn: dict[str, tuple] = {}
        self.surface_feed = SurfaceFeed(settings.sources_of("station_obs"))
        for source in self.surface_feed.sources.values():
            set_fresh_minutes(source.id, source.fresh_min)
        self.surface = SurfaceSession(feed=self.surface_feed, thin=_lite_thin)

        # Contours
        contour_sources = settings.sources_of("contours") if hasattr(settings, "sources_of") else ()
        self.contour_source = contour_sources[0] if contour_sources else None
        self.contour: ContourSession | None = None
        self._contour_time = ""
        if self.contour_source is not None:
            self.contour = ContourSession(ContourFeed(self.contour_source), label=self.contour_source.short,
                                          current_time=lambda: self._contour_time)

        # Sounding
        src_soundings = settings.sources_of("sounding") if hasattr(settings, "sources_of") else ()
        provider = code_providers.first_hook(settings, "live_sounding_fetcher") if hasattr(settings, "code_providers") else None
        provider_snd = provider[1] if provider else None
        self.sounding_provider_label = code_providers.label(provider[0]) if provider else ""
        comp_provider = code_providers.first_hook(settings, "live_sounding_fetcher") if provider else None
        self._sounding_id = None
        self._sounding_available = {}
        self._sounding_request = None
        self._sounding_lock = threading.Lock()
        self.sounding_plots = SoundingPlots()
        comp_hrrr, comp_obs = SoundingFeed(), ObsSoundingFeed()
        self.sounding = SoundingSession(
            hrrr=SoundingFeed(),
            obs=ObsSoundingFeed(),
            provider=provider_snd,
            comp_hrrr=comp_hrrr,
            comp_obs=comp_obs,
            comp_provider=comp_provider[1] if comp_provider else None,
            provider_label=lambda: self.sounding_provider_label or "Provider",
        )
        comparison_feeds = [comp_hrrr, comp_obs]
        if comp_provider:
            comparison_feeds.append(comp_provider[1])
        if src_soundings:
            comp_sources = SourceSoundingFeed(tuple(src_soundings))
            self.sounding.attach_sources(SourceSoundingFeed(tuple(src_soundings)), comp_sources)
            comparison_feeds.append(comp_sources)
        for feed in comparison_feeds:
            feed.fetch_error.connect(self._on_comparison_error)

        # Vehicles & Trails & Shared Items
        icon_for = (
            settings.archive.vehicle_icon
            if hasattr(getattr(settings, "archive", None), "vehicle_icon")
            and callable(getattr(settings.archive, "vehicle_icon", None))
            else (lambda _vid: None)
        )
        self.live_vehicles = LiveVehicles(VehicleHistoryStore(), icon_for=icon_for)
        self.hidden_vehicles: set[str] = set()   # switched off in the vehicle panel
        self.vehicle_plots = RenderedPlots()
        self._vehicle_plot_tokens: dict[str, tuple[str, tuple[float, float]]] = {}
        self.vehicles = VehicleSession(
            self.live_vehicles, own_id=self.vehicle_id,
            own_icon=self.vehicle_icon,
            home=(config.HOME_LAT, config.HOME_LON),
            publish_interval_s=config.OBS_MQTT_PUBLISH_S,
            viewer=(mode == "viewer"),
            monitor=(mode == "monitor"),
            hidden=lambda vid: vid in self.hidden_vehicles,
        )
        self.trails = TrailSession(
            now=lambda: datetime.now(timezone.utc),
            observations=self._trail_observations,
            selected=lambda: self.vehicles.selected,
            hidden=lambda vid: vid in self.hidden_vehicles,
        )

        # Broker (read-only in VIEWER; bidirectional in MONITOR / VEHICLE)
        read_only = (mode == "viewer")
        if hasattr(settings, "mqtt_for"):
            broker_cfg = settings.mqtt_for(viewer=read_only)
        else:
            from types import SimpleNamespace
            broker_cfg = SimpleNamespace(
                configured=False, topic_root="storm", daily_reset_utc=0,
                shared_items_url="", client_id=lambda p: f"{p}-test",
            )
        if runtime_flags.FLAGS.mqtt_no_tls and getattr(broker_cfg, "configured", False):
            from dataclasses import replace as _dc_replace
            try:
                broker_cfg = _dc_replace(broker_cfg, tls=False)
            except Exception:
                pass
        self.broker = BrokerClient(
            client_id=broker_cfg.client_id(f"webapp-{mode}"),
            read_only=read_only,
            topic_root=broker_cfg.topic_root,
            daily_reset_utc=broker_cfg.daily_reset_utc,
        )
        self._broker_cfg = broker_cfg
        self._recorder: Recorder | None = None
        self._recording_enabled = bool(mode == "monitor" and store.get(self._RECORD_KEY, False))
        self._vehicle_sync = VehicleSync(self.broker, default_icon=self.vehicle_icon)
        self._ann_sync = AnnotationSync(self.broker, read_only=read_only)
        self._draw_sync = DrawingSync(self.broker, read_only=read_only)
        self._cone_sync = StormConeSync(self.broker, read_only=read_only)
        self._sector_sync = ScanSectorSync(self.broker, read_only=read_only)
        self._shared_items_url = getattr(broker_cfg, "shared_items_url", "") or ""
        self.shared_items = SharedItemSession(
            self.vehicle_id or mode,
            annotation_sync=self._ann_sync,
            drawing_sync=self._draw_sync,
            cone_sync=self._cone_sync,
        )

        # Track & Routing
        self._track_line = True
        self._track_points = True
        self._track_keep = False
        self.track = TrackSession(
            day=lambda: datetime.now(timezone.utc).date(),
            now=lambda: datetime.now(timezone.utc),
            radar_context=self._track_radar_context,
        )
        self.routing_feed = RoutingFeed()
        self._route = self._blank_route_state()

        # Map tools & Base layers & Loop
        self.base_layers = BaseLayersSession()
        self.map_tools = MapToolsSession()
        self.loop = LoopSession(_LoopInputs(self))
        self._annotations_visible = True
        self._station_plots_visible = True
        self._deploy_locs_visible = False
        self._deploy_locs_metric = "rank_abi"
        self._deploy_locs_threshold = 1
        self._deploy_locs_size = 6
        self._deploy_locs_geojson = _load_deploy_locs_geojson(
            getattr(settings.map, "deployment_locations", "")
        )

        self._wire_events()

    # -- lifecycle ------------------------------------------------------------

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        if self._radar_resolution > 0:
            from ui.map.radar_overlay import set_render_grid_size  # noqa: PLC0415
            set_render_grid_size(self._radar_resolution)
        self._start_radar_probe()
        saved_filter = self.hazards.saved_filter()
        if saved_filter:
            self.hazards.feed.set_nws_filter(saved_filter)
        self.hazards.start()
        if self._launch_layers:
            if "spc" in self._launch_layers:
                self.hazards.set_spc_mode("outlook")
            if "nws" in self._launch_layers:
                self.hazards.set_nws(True)
        self._push_hazards_state()
        self.satellite.start()
        if self._launch_satellite:
            sat_mode = "meso1" if self._launch_satellite == "auto_meso" else self._launch_satellite
            self.satellite.set_mode(sat_mode)
        for sid in self._launch_obs:
            self.surface.source_toggled(sid, True)
        if self.contour is not None:
            self.contour.start()
        self.shared_items.start()
        radar_on = ("radar" in self._launch_layers) if self._has_explicit_layers else True
        if radar_on and not runtime_flags.FLAGS.disable_radar:
            self.radar.set_enabled(True)
        if self._broker_cfg.configured and not runtime_flags.FLAGS.disable_mqtt:
            if self._recording_enabled:
                self._apply_recording(True)
            if self.status is None:
                self.hub.status("status_broker", ["● MQTT OFFLINE", "error", ""])
            else:
                self.status.broker.emit("● MQTT OFFLINE", "error", None)
            self.broker.connect_to_broker(self._broker_cfg)
        elif runtime_flags.FLAGS.disable_mqtt:
            if self.status is not None:
                self.status.broker.emit("● MQTT OFF", "off", "Disabled by debug flag")
            else:
                self.hub.status("status_broker", ["● MQTT OFF", "off", "Disabled by debug flag"])
        else:
            if self.status is not None:
                self.status.broker_unconfigured()
            else:
                self.hub.status("status_broker", ["● NO BROKER", "off", ""])
        if (self.mode == "vehicle" and not runtime_flags.FLAGS.disable_data_inputs
                and not runtime_flags.FLAGS.disable_mqtt):
            self._start_vehicle_inputs()
        if self._shared_items_url and not runtime_flags.FLAGS.disable_annotations:
            threading.Thread(target=self._fetch_shared_items, daemon=True).start()
        self.hub.publish("stormSetRadarStations", [json.dumps(self.radar_sites)], key="radar:stations")
        if self._deploy_locs_geojson and not runtime_flags.FLAGS.disable_deploy_locs:
            self.hub.publish("stormLoadDeployLocs", [self._deploy_locs_geojson], key="deploy_locs:data")
            self.cmd_deploy_locs("metric")
        self._push_overlay_sources()

    def stop(self) -> None:
        if not self._started:
            return
        self._started = False
        self._radar_timer.stop()
        self._sat_timer.stop()
        self._apply_recording(False)
        self.radar.stop()
        self.satellite.stop()
        self.hazards.stop()
        self.surface_feed.stop()
        self.sounding.stop()
        self.trails.stop()
        self.shared_items.stop()
        if self._gps_reader is not None:
            self._gps_reader.stop()
            self._gps_reader = None
        if self._obs_watcher is not None:
            self._obs_watcher.stop()
            self._obs_watcher = None
        self.broker.disconnect()

    def _positions_at(self, when: datetime) -> dict:
        """Where each vehicle was at ``when``, {id: [lat, lon]}, for the radar loop."""
        t = when.timestamp()
        found = {}
        for v in list(self.live_vehicles.vehicles.values()):
            pos = v.track.position_at(t)
            if pos:
                found[v.id] = list(pos)
        return found

    def _trail_observations(self) -> dict:
        return {vid: list(h) for vid, h in self.live_vehicles.history.items()}

    def _push_overlay_sources(self) -> None:
        overlays = self.settings.sources_of("overlay") if hasattr(self.settings, "sources_of") else ()
        if overlays:
            threading.Thread(target=publish_overlays, args=(self.hub, overlays), daemon=True).start()

    # -- wiring sessions to Hub -----------------------------------------------

    def _wire_events(self) -> None:
        self._wire_radar()
        self._wire_satellite()
        self._wire_hazards()
        self._wire_surface()
        self._wire_contour()
        self._wire_sounding()
        self._wire_vehicles()
        self._wire_shared_items()
        self._wire_track()
        self._wire_routing()
        self._wire_base_and_tools()
        self._wire_loop()

    def _wire_radar(self) -> None:
        r = self.radar
        r.layer_active.connect(lambda on: self._push_radar_state())
        r.layer_restart.connect(lambda: self._layer_status("radar", "warn", "Fetching"))
        r.layer_success.connect(lambda dt: self._layer_status("radar", "ok", dt.strftime("%H:%MZ")))
        r.layer_error.connect(lambda msg: self._layer_status("radar", "error", msg))
        r.status.connect(lambda text: self.hub.status("radar_status", text))
        r.reset.connect(self._on_radar_reset)
        r.disabled.connect(self._on_radar_disabled)
        r.loop.connect(self._on_radar_loop)
        r.cache_size.connect(lambda n: self._push_radar_frames())
        r.frame_moved.connect(lambda idx: self._push_radar_frames())
        r.hide_scan.connect(self._on_radar_hide_scan)
        r.render.connect(self._show_radar_scan)
        r.show_scan.connect(self._show_radar_scan)

    def _on_radar_reset(self, site_changed: bool) -> None:
        self._push_radar_state()
        if site_changed:
            self._start_radar_probe()

    def _start_radar_probe(self) -> None:
        threading.Thread(target=self._probe_radar_products, args=(self.radar.site,),
                         name="radar-products", daemon=True).start()

    def _probe_radar_products(self, site: str) -> None:
        """Grey out the optional products (CC, KDP) the site's catalog lacks;
        reflectivity and velocity are always offered."""
        found = {}
        for product in RADAR_PRODUCTS:
            if product not in ("N0B", "N0U"):
                key = (site, product)
                if key not in self._radar_product_probe:
                    self._radar_product_probe[key] = site_has_product(site, product)
                found[product] = self._radar_product_probe[key]
        if site == self.radar.site:          # unless the site changed meanwhile
            self.radar.set_availability(found)
            self._push_radar_state()

    def _on_radar_hide_scan(self) -> None:
        self.hub.publish("stormHideRadarGL", [], key="radar:frame")
        self.hub.publish("stormHideRadarPNG", [])

    def _on_radar_disabled(self) -> None:
        self.hub.publish("stormHideRadarGL", [], key="radar:frame")
        self.hub.publish("stormHideRadarPNG", [])
        self._push_radar_state()
        self._layer_status("radar", "off", "")

    def _on_radar_loop(self, running: bool) -> None:
        if running:
            self._radar_timer.interval_ms = self._radar_speed_ms
            self._radar_timer.start()
        else:
            self._radar_timer.stop()
        self.hub.status("radar_loop", {"running": running, "frame": self.radar.frame,
                                       "count": len(self.radar.scans())})
        self._push_timeline()

    def _show_radar_scan(self, scan) -> None:
        if not self.radar.enabled or scan is None:
            return
        token = f"{scan.site}-{scan.product}-{int(scan.scan_time.timestamp())}"
        if self._radar_gl_failed or runtime_flags.FLAGS.lite_mode:
            res = self.radar_board.png(token)
            if res is not None:
                _, bounds = res
                self.hub.publish("stormHideRadarGL", [])
                self.hub.publish("stormSetRadarPNG", [f"/radar/png?t={token}", *bounds], key="radar:frame")
        else:
            with self.radar_board._lock:
                frames = self.radar_board._frames.get(scan.product, [])
                meta = next((f["meta"] for _, f in frames if f["token"] == token), None)
            if meta is not None:
                self.hub.publish("stormHideRadarPNG", [])
                self.hub.publish("stormSetRadarGL", [meta, token], key="radar:frame")
        self._push_radar_frames()

    def _push_radar_state(self) -> None:
        self._set_satellite_radar_times(self.radar.scans())
        self.hub.status("radar_state", {
            "enabled": self.radar.enabled,
            "site": self.radar.site,
            "product": self.radar.product,
            "opacity": self._radar_opacity,
            "stations": self._radar_stations_visible,
            "gl": not (self._radar_gl_failed or runtime_flags.FLAGS.lite_mode),
            "products": [{"code": c, "label": RADAR_LABELS.get(c, c),
                          "available": self.radar.availability.get(c, True)}
                         for c in RADAR_PRODUCTS],
        })

    def _set_satellite_radar_times(self, scans) -> None:
        self.satellite.feed.set_radar_times(
            (s.scan_time for s in scans) if self.radar.enabled else (),
            history_seconds=LIVE_MAX_AGE.total_seconds() + MESO_RADAR_TOLERANCE_S,
        )

    def _push_radar_frames(self) -> None:
        self.loop.radar_toggled()
        scans = self.radar.scans()
        self._set_satellite_radar_times(scans)
        self.hub.status("radar_frames", {
            "frame": self.radar.frame,
            "looping": self.radar.looping,
            "times": [s.scan_time.isoformat() for s in scans],
            "labels": [s.label for s in scans],
        })
        self._push_timeline()

    def _wire_satellite(self) -> None:
        s = self.satellite
        s.layer_restart.connect(lambda: self._layer_status("satellite", "warn", "Fetching"))
        s.layer_success.connect(lambda dt: self._layer_status("satellite", "ok", dt.strftime("%H:%MZ")))
        s.layer_error.connect(lambda msg: self._layer_status("satellite", "error", msg))
        s.status.connect(lambda text: self.hub.status("satellite_status", text))
        s.sector.connect(lambda mode: self.hub.publish("stormSetSatelliteMode", [mode], key="sat:mode"))
        s.visible.connect(lambda on: self.hub.publish("stormSetSatelliteVisible", [on], key="sat:vis"))
        s.clear_frame.connect(lambda: self.hub.publish("stormClearSatelliteFrame", [], key="sat:frame"))
        s.loop.connect(self._on_sat_loop)
        s.show_frame.connect(self._on_satellite_session_frame)
        s.meso_sectors_updated.connect(self._on_meso_sectors_updated)
        s.frames_updated.connect(self._on_satellite_frames)
        s.reset.connect(self._reset_satellite_frame)
        s.visible.connect(lambda _on: self._push_sat_state())

    def _reset_satellite_frame(self) -> None:
        self._sat_shown_time = ""
        self.loop.mark_tiles_idle()

    def _advance_radar(self) -> None:
        if self.radar.looping and self.loop.ready_to_step():
            self.radar.advance()

    def _advance_satellite(self) -> None:
        if self.satellite.looping and self.loop.ready_to_step():
            self.satellite.advance()

    def _on_satellite_session_frame(self, frame) -> None:
        if not (self.loop.driver() == "radar" and self.loop.loop_time is not None):
            if not frame.png:
                self.loop.mark_tiles_pending()
            self._show_sat_frame(frame)
        self.loop.publish_satellite()

    def _on_satellite_frames(self, mode, _frames) -> None:
        self.loop.satellite_changed(mode)
        self._push_sat_state()

    def _on_meso_sectors_updated(self, secs) -> None:
        if isinstance(secs, dict):
            self._meso_available = {1: bool(secs.get(1)), 2: bool(secs.get(2))}
            payload = [
                {"label": f"MESO-{idx}", **bbox}
                for idx, bbox in sorted(secs.items())
                if isinstance(bbox, dict)
            ]
        else:
            payload = list(secs or ())
        self.hub.publish("stormSetMesoSectors", [json.dumps(payload)], key="sat:meso")
        self._push_sat_state()

    def _on_sat_loop(self, running: bool) -> None:
        if running:
            self._sat_timer.interval_ms = self._sat_speed_ms
            self._sat_timer.start()
        else:
            self._sat_timer.stop()
        self.loop.publish_satellite()
        self._push_sat_state()

    def _show_sat_frame(self, frame) -> None:
        band = frame.band
        if band != self.satellite.feed.band:
            return
        self._sat_shown_time = frame.timestamp.isoformat()
        token = f"{self.satellite.mode}-{band}-{frame.frame_id}"
        data = frame.png
        if data:
            with self._lock:
                self._sat_frames[token] = (data, frame.content_type)
                while len(self._sat_frames) > MAX_SAT_FRAMES:
                    self._sat_frames.popitem(last=False)
            west, south, east, north = frame.bbox
            extension = "webp" if frame.content_type == "image/webp" else "png"
            self.hub.publish("stormSetSatelliteFrame",
                             [f"/satellite/frame.{extension}?t={token}", west, south, east, north],
                             key="sat:frame")
        else:
            self.hub.publish("stormSetSatelliteTime", [frame.time_iso, band], key="sat:frame")
        self._push_sat_state()

    def _push_sat_state(self) -> None:
        frames = self.satellite.frames()
        self.hub.status("satellite_state", {
            "mode": self.satellite.mode,
            "band": self.satellite.feed.band,
            "opacity": self._sat_opacity,
            "frame": self.satellite.frame,
            "looping": self.satellite.looping,
            "mesoAvailable": {"1": self._meso_available.get(1, False), "2": self._meso_available.get(2, False)},
            "times": [f.timestamp.isoformat() for f in frames],
            "shownTime": self._sat_shown_time if not self._sat_dimmed else "",
        })
        self._push_timeline()

    def _wire_loop(self) -> None:
        lp = self.loop
        lp.time_changed.connect(lp.on_time_changed)
        self.radar.layer_active.connect(lambda _on: lp.radar_toggled())
        lp.satellite_frame.connect(lambda _i, frame, render: self._show_sat_frame(frame) if render else None)
        lp.satellite_live.connect(lambda _i, frame: self._show_sat_frame(frame))
        lp.satellite_dim.connect(self._set_satellite_dimmed)
        lp.satellite_synced.connect(lambda synced: self.satellite.set_looping(False)
                                    if synced and self.satellite.looping else None)
        lp.update_satellite_sync()

    def _set_satellite_dimmed(self, dimmed: bool) -> None:
        self._sat_dimmed = dimmed
        self._push_satellite_opacity()
        self._push_sat_state()

    def _push_satellite_opacity(self) -> None:
        self.hub.publish("stormSetSatelliteOpacity", [0 if self._sat_dimmed else self._sat_opacity],
                         key="sat:opacity")

    def _push_timeline(self) -> None:
        radar_ms = [int(s.scan_time.timestamp() * 1000) for s in self.radar.scans()]
        sat_frames = self.satellite.frames()
        sat_ms = [int(f.timestamp.timestamp() * 1000) for f in sat_frames]
        all_ms = radar_ms + sat_ms
        if not all_ms:
            self.hub.status("timeline", None)
            return
        driver = self.loop.driver() or "radar"
        pb = self.loop.playback(driver)
        speed_ms = self._radar_speed_ms if driver == "radar" else self._sat_speed_ms
        speed_vals = [ms for ms, _ in LIVE_SPEEDS]
        speed_idx = speed_vals.index(speed_ms) if speed_ms in speed_vals else 1
        t0, t1 = min(all_ms), max(all_ms)
        if t1 <= t0:
            t1 = t0 + 60_000
        self.hub.status("timeline", {
            "frameTime": int(pb.shown_time.timestamp() * 1000) if pb.shown_time else None,
            "now": int(datetime.now(timezone.utc).timestamp() * 1000),
            "looping": bool(pb.looping),
            "live": not pb.looping and bool(pb.at_latest),
            "span": [t0, t1],
            "radar": radar_ms,
            "satellite": sat_ms,
            "hollow": [not bool(getattr(f, "png", None)) for f in sat_frames],
            "speeds": [lbl for _, lbl in LIVE_SPEEDS],
            "speedIndex": speed_idx,
        })

    def _wire_hazards(self) -> None:
        h = self.hazards
        # each feature with text gets a text_key the page asks /hazard/text for
        tag = self.hazard_text.tag
        h.spc.connect(lambda *args: self.hub.publish("stormSetSpcGeoJSON", tag("spc", list(args), h.spc_day), key="hazards:spc"))
        h.nws.connect(lambda gj: self.hub.publish("stormSetNwsWarningsGeoJSON", tag("nws", [gj]), key="hazards:nws"))
        h.watches.connect(lambda gj: self.hub.publish("stormSetSpcWatchesGeoJSON", tag("watches", [gj]), key="hazards:watches"))
        h.mds.connect(lambda gj: self.hub.publish("stormSetSpcMdsGeoJSON", tag("mds", [gj]), key="hazards:mds"))
        h.visibility.connect(self._on_hazard_visibility)
        h.legend.connect(self._on_hazard_legend)
        h.error.connect(lambda msg: self._layer_status("hazards", "error", msg))
        h.data_received.connect(lambda: self._layer_status("hazards", "ok", "Live"))

    def _on_hazard_legend(self, active, phenoms) -> None:
        self.hub.status("hazards_legend", {
            "active": sorted(active), "phenoms": sorted(phenoms),
        })
        self._push_hazards_state()

    def _push_hazards_state(self) -> None:
        feed = self.hazards.feed
        flt = getattr(feed, "_nws_filter", None)
        self.hub.status("hazards_state", {
            "day": self.hazards.spc_day,
            "mode": self.hazards.spc_mode,
            "watches": bool(getattr(feed, "_spc_watches_enabled", False)),
            "mds": bool(getattr(feed, "_spc_mds_enabled", False)),
            "nws": bool(getattr(feed, "_nws_enabled", False)),
            "cwa": self._cwa_visible,
            "filter": sorted(flt) if flt else None,
            "active": sorted(feed.active_layers()),
            "phenoms": sorted(self.hazards.nws_phenoms),
        })

    def _on_hazard_visibility(self, kind: str, key: str | None, enabled: bool) -> None:
        if kind == "category":
            self.hub.publish("stormSetSpcCategoryVisible", [key, enabled], key=f"haz:cat:{key}")
        elif kind == "product":
            self.hub.publish("stormSetSpcProductVisible", [key, enabled], key=f"haz:prod:{key}")
        elif kind == "watches":
            self.hub.publish("stormSetSpcWatchesVisible", [enabled], key="haz:watches")
        elif kind == "mds":
            self.hub.publish("stormSetSpcMdsVisible", [enabled], key="haz:mds")
        elif kind == "nws":
            self.hub.publish("stormSetNwsWarningsVisible", [enabled], key="haz:nws")
        elif kind == "cwa":
            self._cwa_visible = bool(enabled)
            self.hub.publish("stormSetCwaVisible", [enabled], key="haz:cwa")

    def _wire_surface(self) -> None:
        sf = self.surface
        sf.observations.connect(self._on_surface_obs)
        sf.removed.connect(lambda ids, _g: self.hub.publish("stormRemoveSurfaceStationPlotBatch", [list(ids)]))
        sf.box.connect(lambda on: self.hub.publish("stormSetAsosBoxMode", [on]))
        sf.asos_switch.connect(lambda on: self.hub.status("surface_asos", on))
        sf.status.connect(lambda text: self.hub.status("surface_status", text))
        sf.notice.connect(lambda text: self.hub.status("status_message", text))
        sf.error.connect(lambda msg: self._layer_status("surface", "error", msg))

    def _on_surface_obs(self, items: list, gone: list, _gen: int) -> None:
        if gone:
            for sid in gone:
                self._surface_drawn.pop(sid, None)
            self.hub.publish("stormRemoveSurfaceStationPlotBatch", [list(gone)])
        batch = []
        for item in items:
            sid = item.get("station_id") or item.get("id", "")
            obs = item.get("obs")
            lat = obs.lat if obs is not None else item.get("lat")
            lon = obs.lon if obs is not None else item.get("lon")
            if not sid or lat is None or lon is None:
                continue
            entry = {"id": sid, "lat": lat, "lon": lon, "name": item.get("name", sid)}
            if obs is not None:
                fp = _surface_obs_fingerprint(obs, sid)
                if self._surface_drawn.get(sid) == fp:
                    continue
                self._surface_drawn[sid] = fp
                entry["token"] = self.surface_plots.add(fp[0], fp[3])
            batch.append(entry)
        if batch:
            self.hub.publish("stormAddSurfaceStationPlotBatch", [batch])

    def _wire_contour(self) -> None:
        if self.contour is None:
            return
        c = self.contour
        c.overlay.connect(self._on_contour_overlay)
        c.cleared.connect(lambda pid: self.hub.publish("stormClearContourOverlay", [pid]))
        c.visible.connect(lambda on: self.hub.publish("stormSetContourVisible", [on], key="contour:vis"))
        c.times.connect(self._on_contour_times)
        c.products.connect(lambda products: self.hub.status("contour_products", [
            {"id": v.variable_id, "label": v.label, "long_name": v.long_name,
             "units": v.units, "group": v.group} for v in products]))
        c.status.connect(lambda text: self.hub.status("contour_status", text))
        c.layer_active.connect(lambda _on: self._push_contour_active())

    def _on_contour_times(self, runs) -> None:
        """The source's runs; the drawer starts on the latest."""
        ids = [run.time_id for run in runs]
        if self._contour_time not in ids:
            self._contour_time = ids[-1] if ids else ""
        self.hub.status("contour_state", {
            "times": [{"id": run.time_id, "label": run.label} for run in runs],
            "current": self._contour_time, "label": self.contour_source.short,
        })

    def _push_contour_active(self) -> None:
        if self.contour is not None:
            self.hub.status("contour_active", sorted(self.contour.active))

    def _on_contour_overlay(self, spec: dict) -> None:
        url = spec["tile_url"]
        if spec["tile_key"] and spec["tile_path"]:
            # local tiles are served by this server, as on the desktop
            self.tiles.set_contour_tiles(spec["tile_key"], spec["tile_path"])
            url = f"/contourtiles/{spec['tile_key']}/{{z}}/{{x}}/{{y}}.pbf"
        w, s, e, n = spec["bounds"]
        self.hub.publish("stormSetContourOverlay",
                         [spec["product"], url, spec["source_layer"], w, s, e, n,
                          spec["minzoom"], spec["maxzoom"], spec["units"]])

    def _set_sounding_map_mode(self, mode: str) -> None:
        stations = [build_stations_geojson()] if mode == "obs" else []
        fn = "stormSetSoundingStations" if stations else "stormClearSoundingStations"
        self.hub.publish(fn, stations, key="sounding:stations")
        self.hub.publish("stormSetSoundingPointMode", [mode == "hrrr"], key="sounding:point")

    def _wire_sounding(self) -> None:
        snd = self.sounding
        snd.map_mode.connect(self._set_sounding_map_mode)
        snd.prompt.connect(lambda text, *_: self.hub.status("status_message", text))
        snd.notice.connect(lambda text: self.hub.status("status_message", text))
        snd.loaded.connect(lambda sset, available: self._push_sounding(sset, compare=False, available=available))
        snd.compared.connect(lambda sset: self._push_sounding(sset, compare=True))

    def _on_comparison_error(self, message: str) -> None:
        with self._sounding_lock:
            request, self._sounding_request = self._sounding_request, None
        if request:
            self.hub.notify("sounding_error", {"primary": request[0], "message": message})

    def _push_sounding(self, sset, compare: bool, available=None) -> None:
        if compare:
            with self._sounding_lock:
                request, self._sounding_request = self._sounding_request, None
                if request != (self._sounding_id, sset.source):
                    return
            payload = self.sounding_plots.add(sset, compare=True, primary=request[0])
            self.hub.notify("sounding_data", payload)
        else:
            payload = self.sounding_plots.add(sset, available=available)
            with self._sounding_lock:
                self._sounding_available = available or {}
                self._sounding_id = payload["id"]
                self.hub.status("sounding_data", payload)

    def _wire_vehicles(self) -> None:
        self._vehicle_sync.vehicle_received.connect(self._on_remote_vehicle_obs)
        if self.status is not None:
            self.broker.connected.connect(self.status.broker_up)
            self.broker.connect_failed.connect(self.status.broker_failed)
            self.broker.disconnected.connect(self.status.broker_down)
            self.broker.subscribe_refused.connect(
                lambda topic, reason: self.status.broker_refused(topic, reason, self.broker.topic_root)
            )
        else:
            self.broker.connected.connect(lambda: self.hub.status("status_broker", ["● MQTT OK", "ok", None]))
            self.broker.connect_failed.connect(lambda why: self.hub.status("status_broker", ["● MQTT OFFLINE", "error", why]))
            self.broker.disconnected.connect(lambda code: self.hub.status("status_broker", ["● MQTT OFFLINE", "error", None]))
        v = self.vehicles
        v.vehicle_shown.connect(self._on_vehicle_shown)
        v.vehicle_hidden.connect(self._on_vehicle_hidden)
        v.follow.connect(lambda on: self.hub.publish("stormSetFollow", [on]))
        v.follow_move.connect(lambda lat, lon: self.hub.publish("stormFollowMove", [lat, lon]))
        v.publish_obs.connect(self._publish_vehicle_obs)
        v.publish_scan.connect(self._sector_sync.publish)
        v.scans_changed.connect(self._on_scans_changed)
        v.local_scan_changed.connect(self._push_local_scan)
        v.notice.connect(lambda text: self.hub.status("status_message", text))
        self.trails.built.connect(
            lambda gj, stops, units, label: self.hub.publish("stormSetTrails", [gj, stops, units, label])
        )
        self.trails.cleared.connect(lambda: self.hub.publish("stormSetTrails", ["", [], "", ""]))

    def _start_vehicle_inputs(self) -> None:
        if not self.data_dir:
            self._gps_reader = GPSFeed(vehicle_id=self.vehicle_id, port="", baud=config.GPS_BAUD)
            self._gps_reader.obs_ready.connect(self._on_local_vehicle_obs)
            self._gps_reader.start()
            log.info("GPS reader started in auto-detect mode (vehicle_id=%s)", self.vehicle_id)
        else:
            field_map = (self.settings.obs_layout(self.obs_layout)
                         if hasattr(self.settings, "obs_layout") else None)
            self._obs_watcher = ObsFileFeed(
                data_dir=self.data_dir,
                vehicle_id=self.vehicle_id,
                field_map=field_map,
                poll_interval_s=config.OBS_FILE_POLL_S,
            )
            self._obs_watcher.obs_ready.connect(self._on_local_vehicle_obs)
            self._obs_watcher.start()
            log.info("Obs file watcher started: dir=%s layout=%s", self.data_dir, self.obs_layout)

    def _on_remote_vehicle_obs(self, obs) -> None:
        if self.vehicles.accepts_remote(obs):
            self._on_vehicle_obs(obs)

    def _on_local_vehicle_obs(self, obs) -> None:
        if self.status is not None and obs.vehicle_id == self.vehicle_id and obs.lat is not None:
            self.status.local_obs()
            self.status.check_gps()
        self._on_vehicle_obs(obs)
        self.vehicles.publish_local(obs)

    def _publish_vehicle_obs(self, obs) -> None:
        if self._vehicle_sync is not None and self.mode != "viewer":
            self._vehicle_sync.publish_obs(obs)

    def _push_local_scan(self) -> None:
        scan = self.vehicles.local_scan
        self.hub.status("local_scan", scan.to_dict() if scan and scan.active else None)

    def _on_scans_changed(self, scans: list) -> None:
        self.hub.publish("stormSetScanSectors", [json.dumps(scan_sector_feature_collection(scans))],
                         key="scan_sectors")
        self._layer_status("scan_sectors", "ok" if scans else "off", f"{len(scans)}" if scans else "")

    def _vehicle_speed_label(self, vid: str) -> str:
        if not self.admin:
            return ""
        history = self.live_vehicles.history.get(vid)
        if not history:
            return ""
        now = datetime.now(tz=timezone.utc)
        speed = calculate_vehicle_speed(history.recent(30, now), now, short_seconds=10, average_seconds=30)
        return format_vehicle_speed(speed)

    def _on_vehicle_obs(self, obs) -> None:
        self.vehicles.update(obs)
        if self.vehicle_id and obs.vehicle_id == self.vehicle_id and obs.lat is not None and obs.lon is not None:
            self._update_route_own_pos(obs.lat, obs.lon)
        self._push_vehicle_list()

    def _on_vehicle_shown(self, v, _history) -> None:
        obs = v.latest_obs
        color = AGE_COLORS[self.vehicles.age_tier(obs)]
        speed_text = self._vehicle_speed_label(v.id)
        hover = f"{v.id}\n{speed_text}" if speed_text else v.id
        self.hub.publish("stormAddVehicle", [v.id, v.lat, v.lon, color, v.icon_type, hover, False],
                         key=f"veh:{v.id}")
        publish_vehicle_plot(self.hub, self.vehicle_plots, self._vehicle_plot_tokens, v)

    def _on_vehicle_hidden(self, vid: str) -> None:
        self.hub.drop(f"veh:{vid}", "stormRemoveVehicle", [vid])
        drop_vehicle_plot(self.hub, self._vehicle_plot_tokens, vid)

    def _push_vehicle_list(self) -> None:
        rows = []
        following = self.vehicles.follow_target() if self.vehicles.follow_mode else None
        for vid, v in list(self.live_vehicles.vehicles.items()):
            obs = v.latest_obs
            age_tier = self.vehicles.age_tier(obs) if obs else 4
            scan = self.vehicles.scans.get(vid)
            rows.append({
                "id": vid, "lat": v.lat, "lon": v.lon,
                "time": obs.timestamp.isoformat() if obs and obs.timestamp else "",
                "icon": v.icon_type,
                "ageTier": age_tier,
                "ageColor": AGE_COLORS[age_tier] if obs else "",
                "age": self.vehicles.age_label(obs) if obs else "",
                "speed": self._vehicle_speed_label(vid),
                "scanActive": bool(scan and scan.active),
                "hidden": vid in self.hidden_vehicles,
                "following": following == vid,
                "selected": vid in self.vehicles.selected,
            })
        self.hub.status("vehicles_list", rows)
        if self._route is not None:
            self._push_routing_state()

    def _wire_shared_items(self) -> None:
        si = self.shared_items
        self._ann_sync.annotation_received.connect(si.receive_annotation)
        self._ann_sync.annotation_deleted.connect(si.receive_annotation_deleted)
        self._draw_sync.drawing_received.connect(si.receive_drawing)
        self._draw_sync.drawing_deleted.connect(si.receive_drawing_deleted)
        self._cone_sync.cone_received.connect(si.receive_cone)
        self._cone_sync.cone_deleted.connect(si.receive_cone_deleted)
        self._sector_sync.scan_received.connect(self.vehicles.receive_scan)
        si.annotation_set.connect(lambda a, redraw=False: a.type_key != "storm_motion" and self.hub.publish(
            "stormAddAnnotation", [a.id, a.lat, a.lon, a.type_key, a.label], key=f"ann:{a.id}"))
        si.annotation_removed.connect(lambda aid: self.hub.drop(f"ann:{aid}", "stormRemoveAnnotation", [aid]))
        si.drawing_set.connect(lambda d, redraw=False: self.hub.publish(
            "stormAddDrawing", [d.id, json.dumps(d.to_dict())], key=f"draw:{d.id}"))
        si.drawing_removed.connect(lambda did: self.hub.drop(f"draw:{did}", "stormRemoveDrawing", [did]))
        si.cone_set.connect(lambda c, redraw=False: self.hub.publish(
            "stormAddStormCone", [c.id, json.dumps(c.build_geojson()), c.lat, c.lon], key=f"cone:{c.id}"))
        si.cone_removed.connect(lambda cid: self.hub.drop(f"cone:{cid}", "stormRemoveStormCone", [cid]))
        si.draggable.connect(self._on_item_draggable)
        si.annotation_reverted.connect(lambda aid, lat, lon: self.hub.publish("stormMoveAnnotation", [aid, lat, lon]))
        si.prompt.connect(lambda text, needs_click: self.hub.status(
            "status_message", f"{text} — click map to place" if needs_click and text else text))

    def _on_item_draggable(self, kind: str, item_id: str, on: bool) -> None:
        fn = {
            "annotation": "stormSetAnnotationDraggable",
            "drawing": "stormSetDrawingDraggable",
            "cone": "stormSetStormConeDraggable",
        }.get(kind)
        if fn:
            self.hub.publish(fn, [item_id, bool(on)])

    def _fetch_shared_items(self) -> None:
        if not self._shared_items_url:
            return
        try:
            data = net_shared_items.fetch(self._shared_items_url)
        except Exception as exc:
            log.warning("shared items snapshot fetch failed: %s", exc)
            return
        for item in data.values():
            if not isinstance(item, dict) or item.get("deleted"):
                continue
            if "type_key" in item:
                try:
                    self.shared_items.receive_annotation(Annotation.from_dict(item))
                except Exception as exc:
                    log.warning("shared annotation parse error: %s", exc)
            elif "drawing_type" in item:
                try:
                    self.shared_items.receive_drawing(DrawingAnnotation.from_dict(item))
                except Exception as exc:
                    log.warning("shared drawing parse error: %s", exc)
            elif "speed_kts" in item or "heading" in item:
                try:
                    self.shared_items.receive_cone(StormCone.from_dict(item))
                except Exception as exc:
                    log.warning("shared cone parse error: %s", exc)

    # -- Track (TrackSession + table) ----------------------------------------

    def _track_radar_context(self) -> dict:
        scans = self.radar.scans()
        scan = scans[self.radar.frame] if scans and 0 <= self.radar.frame < len(scans) else None
        return {
            "radar_site": self.radar.site,
            "product": self.radar.product,
            "product_label": RADAR_LABELS.get(self.radar.product, self.radar.product),
            "tilt_deg": getattr(scan, "tilt_deg", None),
        }

    def _wire_track(self) -> None:
        t = self.track
        t.changed.connect(self._on_track_changed)
        t.selection.connect(lambda _pid: self._on_track_changed())
        t.marker.connect(lambda m: self.hub.publish(
            "stormSetTrackMarker", [json.dumps(m) if m is not None else ""], key="track:marker"))
        t.notice.connect(lambda text: self.hub.status("status_message", text))

    def _on_track_changed(self) -> None:
        self.hub.publish("stormSetTrackGeoJSON", [json.dumps(self.track.geojson())], key="track:geojson")
        self._apply_track_visibility()
        self._push_track_state()

    def _notice(self, text: str) -> None:
        self.hub.status("status_message", text)

    def _track_state_payload(self) -> dict:
        mean = self.track.mean_motion()
        now = self.track.motion_now()
        path = self.track.file()
        return {
            "editing": self.track.editing,
            "count": len(self.track),
            "selectedId": self.track.selected_id,
            "canUndo": self.track.track.can_undo(),
            "canRedo": self.track.track.can_redo(),
            "line": self._track_line,
            "pointsVisible": self._track_points,
            "keep": self._track_keep,
            "marker": self.track.marker_pos,
            "meanMotion": mean.short() if mean else None,
            "nowMotion": now.short() if now else None,
            "file": f"Saved to {path.parent.name}/{path.name}" if self.track.saved else "New track — saves with the first point",
            "filePath": str(path),
            "sessionDay": self.track._day().isoformat(),
            "defaultTime": self.track._now().astimezone(timezone.utc).strftime(TABLE_TIME_FORMAT),
            "points": [
                {
                    "point_id": p.point_id,
                    "time": p.time.astimezone(timezone.utc).strftime(TABLE_TIME_FORMAT),
                    "lat": round(p.lat, 5),
                    "lon": round(p.lon, 5),
                    "source": p.source,
                    "radar": " ".join(x for x in (p.radar_site, p.product_label or p.product) if x),
                }
                for p in sorted(self.track.points, key=lambda x: x.time)
            ],
        }

    def _push_track_state(self) -> None:
        self.hub.status("track_state", self._track_state_payload())

    # -- Routing (RoutingFeed + turn-by-turn) ---------------------------------

    def _blank_route_state(self) -> dict:
        return {
            "originLat": None, "originLon": None, "originText": "", "originGps": False,
            "destLat": None, "destLon": None, "destText": "", "destGps": False,
            "gpsLat": None, "gpsLon": None,
            "pickMode": "", "status": "", "summary": "",
            "steps": [], "firstUnfinished": 0, "minManeuverDist": float("inf"),
            "offRouteCount": 0, "rerouting": False, "fetching": False,
            "geocodingOrigin": False, "geocodingDest": False, "geometry": None,
        }

    def _wire_routing(self) -> None:
        self.routing_feed.route_ready.connect(self._on_route_ready)
        self.routing_feed.geocode_ready.connect(self._on_geocode_ready)
        self.routing_feed.fetch_error.connect(self._on_route_error)

    def _routing_payload(self) -> dict:
        r = self._route
        return {
            "originLat": r["originLat"], "originLon": r["originLon"], "originText": r["originText"],
            "originGps": r["originGps"],
            "destLat": r["destLat"], "destLon": r["destLon"], "destText": r["destText"],
            "destGps": r["destGps"],
            "hasGps": r["gpsLat"] is not None and r["gpsLon"] is not None,
            "pickMode": r["pickMode"], "status": r["status"], "summary": r["summary"],
            "steps": r["steps"][r["firstUnfinished"]:],
            "hasRoute": r["geometry"] is not None,
            "vehicles": [
                {"id": vid, "lat": v.lat, "lon": v.lon}
                for vid, v in sorted(self.live_vehicles.vehicles.items())
                if v.lat is not None and v.lon is not None
            ],
        }

    def _push_routing_state(self) -> None:
        self.hub.status("routing_state", self._routing_payload())

    def _update_route_own_pos(self, lat: float, lon: float) -> None:
        r = self._route
        r["gpsLat"], r["gpsLon"] = lat, lon
        self.hub.publish("stormSetPrivatePinOwnLocation", [lat, lon])
        steps = r["steps"]
        if not steps:
            return
        idx = r["firstUnfinished"]
        remaining = len(steps) - idx
        if remaining <= 0:
            return
        if remaining == 1:
            loc = steps[-1]["location"]
            dist = haversine_km(lat, lon, loc[0], loc[1]) * 1000.0
            self.hub.status("status_nav", {"step": f"{steps[idx]['icon']} {steps[idx]['instruction']} — {fmt_distance(dist)}",
                                           "summary": r["summary"]})
            if dist < 30.0:
                r["firstUnfinished"] = len(steps)
                r["status"] = "Arrived!"
                self.hub.status("status_nav", {"step": "You have arrived.", "summary": ""})
                self._push_routing_state()
            return
        next_loc = steps[idx + 1]["location"]
        dist = haversine_km(lat, lon, next_loc[0], next_loc[1]) * 1000.0
        self.hub.status("status_nav", {"step": f"{steps[idx]['icon']} {steps[idx]['instruction']} — {fmt_distance(dist)}",
                                       "summary": r["summary"]})
        if not r["rerouting"] and r["geometry"]:
            coords = r["geometry"].get("coordinates", [])
            if coords:
                off = min(haversine_km(lat, lon, c[1], c[0]) * 1000.0 for c in coords)
                if off > 100.0:
                    r["offRouteCount"] += 1
                    if r["offRouteCount"] >= 3:
                        r["offRouteCount"] = 0
                        r["rerouting"] = True
                        r["originLat"], r["originLon"] = lat, lon
                        r["originText"] = f"{lat:.5f}, {lon:.5f}"
                        r["originGps"] = True
                        r["status"] = "Off route — recalculating…"
                        self._start_route_fetch()
                        return
                else:
                    r["offRouteCount"] = 0
        if dist < r["minManeuverDist"]:
            r["minManeuverDist"] = dist
        if r["minManeuverDist"] < 40.0 and dist > r["minManeuverDist"] + 20.0:
            r["firstUnfinished"] += 1
            r["minManeuverDist"] = float("inf")
            r["offRouteCount"] = 0
            self._push_routing_state()

    def _on_geocode_ready(self, name: str, lat: float, lon: float, is_origin: bool) -> None:
        r = self._route
        if is_origin and r["geocodingOrigin"]:
            r["geocodingOrigin"] = False
            r["originLat"], r["originLon"] = lat, lon
            r["originText"] = (name[:50] + "…") if len(name) > 50 else name
            r["originGps"] = False
            r["status"] = ""
            if r["destLat"] is not None and r["destLon"] is not None:
                self._start_route_fetch()
            elif r["destText"].strip():
                r["status"] = "Geocoding destination…"
                r["geocodingDest"] = True
                self._push_routing_state()
                self.routing_feed.geocode(r["destText"].strip(), is_origin=False)
            else:
                self._push_routing_state()
        elif not is_origin and r["geocodingDest"]:
            r["geocodingDest"] = False
            r["destLat"], r["destLon"] = lat, lon
            r["destText"] = (name[:60] + "…") if len(name) > 60 else name
            r["destGps"] = False
            self._start_route_fetch()

    def _on_route_ready(self, result) -> None:
        r = self._route
        r["fetching"] = False
        r["rerouting"] = False
        r["geometry"] = result.geometry
        r["status"] = ""
        r["firstUnfinished"] = 0
        r["minManeuverDist"] = float("inf")
        r["offRouteCount"] = 0
        r["summary"] = f"{fmt_distance(result.distance_m)}  ·  {fmt_duration(result.duration_s)}"
        r["steps"] = [
            {
                "icon": s.icon,
                "instruction": s.instruction,
                "distance_m": s.distance_m,
                "duration_s": s.duration_s,
                "distance_text": fmt_distance(s.distance_m) if s.distance_m > 0 else "",
                "location": list(s.location),
            }
            for s in result.steps
        ]
        self.hub.publish("stormSetRoute", [json.dumps(result.geometry)], key="route:line")
        dlat, dlon = result.dest_latlon
        self.hub.publish("stormSetDestinationMarker", [dlon, dlat], key="route:dest")
        self._layer_status("route", "ok", r["summary"])
        if r["steps"]:
            s0 = r["steps"][0]
            txt = f"{s0['icon']} {s0['instruction']}" + (f" — {s0['distance_text']}" if s0["distance_text"] else "")
            self.hub.status("status_nav", {"step": txt, "summary": r["summary"]})
        self._push_routing_state()

    def _on_route_error(self, msg: str) -> None:
        r = self._route
        r["geocodingOrigin"] = False
        r["geocodingDest"] = False
        r["fetching"] = False
        r["rerouting"] = False
        r["status"] = msg[:60]
        self._push_routing_state()

    def _start_route_fetch(self) -> None:
        r = self._route
        if r["fetching"] or r["originLat"] is None or r["destLat"] is None:
            return
        r["fetching"] = True
        r["status"] = "Fetching route…"
        self._push_routing_state()
        self.routing_feed.fetch_route(r["originLat"], r["originLon"], r["destLat"], r["destLon"])

    @staticmethod
    def _parse_latlon(text: str) -> tuple[float, float] | None:
        parts = [p.strip() for p in text.split(",")]
        if len(parts) != 2:
            return None
        try:
            lat, lon = float(parts[0]), float(parts[1])
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                return lat, lon
        except ValueError:
            pass
        return None

    # -- MONITOR broker traffic recording ------------------------------------

    def _apply_recording(self, on: bool) -> None:
        if on and self._recorder is None:
            folder = getattr(getattr(self.settings, "archive", None), "recordings", None)
            if not folder:
                return
            self._recorder = Recorder(folder, self.broker.topic_root)
            self.broker.add_tap(self._recorder.handle)
            self.hub.status("status_message", f"Recording broker traffic to {folder}")
        elif not on and self._recorder is not None:
            rec, self._recorder = self._recorder, None
            self.broker.remove_tap(rec.handle)
            rec.close()
            self.hub.status("status_message", "Stopped recording broker traffic")
        self._recording_enabled = on
        self.hub.status("recording_state", {
            "recording": self._recorder is not None,
            "enabled": self._recording_enabled,
            "count": self._recorder.count if self._recorder else 0,
        })

    def _enter_click_mode(self, mode: str) -> None:
        """Switch active map click mode cleanly, leaving prior mode first."""
        prev, self._click_mode = self._click_mode, mode
        if prev == mode:
            return
        if prev == "measure":
            self.map_tools.exit()
        elif prev == "sounding":
            self.sounding.deactivate()
        elif prev == "route_pick":
            self._route["pickMode"] = ""
            self.hub.publish("stormSetRoutePickMode", [False])
            self._push_routing_state()
        elif prev in ("annotation", "storm_motion_fix", "storm_cone_place"):
            self.shared_items.leave_annotation_mode()
            self._pending_fix = None
            self.hub.publish("stormSetStormConePlacementMode", [False])
        elif prev == "drawing":
            self.shared_items.cancel_drawing()
            self.hub.publish("stormDrawingModeSet", [False, ""])
        elif prev == "track":
            self.track.editing = False
            self.hub.publish("stormSetTrackEditMode", [False])
            self._apply_track_visibility()
            self._push_track_state()
        if not mode:
            self.hub.status("status_message", "")

    def _wire_base_and_tools(self) -> None:
        b = self.base_layers
        b.nlcd_visible.connect(lambda on: self.hub.publish("stormSetNlcdVisible", [on], key="base:nlcd"))
        b.nlcd_opacity.connect(lambda op: self.hub.publish("stormSetNlcdOpacity", [op], key="base:nlcd_opacity"))
        b.basemap_visible.connect(lambda on: self.hub.publish("stormSetSatelliteBasemapVisible", [on], key="base:sat"))
        mt = self.map_tools
        mt.mode.connect(lambda mode: self.hub.publish("stormMeasureActivate", [mode == "measure"]))
        mt.point.connect(lambda lat, lon: self.hub.publish("stormMeasureClick", [lat, lon]))
        mt.clear.connect(lambda: self.hub.publish("stormMeasureClear", []))
        mt.prompt.connect(lambda text: self.hub.status("status_message", text))

    def _layer_status(self, name: str, level: str, text: str) -> None:
        self.hub.status("status_layer", {"name": name, "level": level, "text": text}, key=f"layer:{name}")

    # -- HTTP GET endpoints ---------------------------------------------------

    def get(self, path: str, query):
        if path in ("/sounding/plot.png", "/sounding/plot.json"):
            return self.sounding_plots.get(query, metadata=path.endswith(".json"))
        if path in ("/radar/gl/data.png", "/radar/gl/az.png", "/radar/gl/lut.png"):
            token = query("t")
            part = path.rsplit("/", 1)[1][:-4]
            data = self.radar_board.texture(token, part) if token else None
            if data is None:
                return 404, b"not found", "text/plain", "no-store"
            return 200, data, "image/png", "public, max-age=31536000, immutable"
        if path == "/radar/png":
            token = query("t")
            res = self.radar_board.png(token) if token else None
            if res is None:
                return 404, b"not found", "text/plain", "no-store"
            return 200, res[0], "image/png", "public, max-age=31536000, immutable"
        if path in ("/satellite/frame.png", "/satellite/frame.webp"):
            token = query("t")
            with self._lock:
                image = self._sat_frames.get(token)
            if image is None:
                return 404, b"not found", "text/plain", "no-store"
            return 200, image[0], image[1], "public, max-age=31536000, immutable"
        if path.startswith("/plots/") and path.endswith(".png"):
            token = query("t")
            data = (self.surface_plots.image(token) or self.vehicle_plots.image(token)) if token else None
            if data is None:
                return 404, b"not found", "text/plain", "no-store"
            return 200, data, "image/png", "public, max-age=31536000, immutable"
        if path == "/hazard/text":
            token = query("t") or query("k")
            found = self.hazard_text.get(token) if token else None
            if found is None:
                return 404, b"not found", "text/plain", "no-store"
            return 200, json.dumps(found).encode("utf-8"), "application/json", "no-store"
        if path == "/vehicle/history":
            vid = query("id")
            kept = self.live_vehicles.history.get(vid) if vid else None
            if query("format") == "series":
                payload = series_payload(kept or (), query)
                return 200, json.dumps(payload).encode(), "application/json", "no-store"
            body = json.dumps([{"t": o.timestamp.isoformat(), "lat": o.lat, "lon": o.lon,
                                "temp_c": _num(o.temperature_c),
                                "dewpoint_c": _num(o.dewpoint_c),
                                "pressure_hpa": _num(o.pressure_mb),
                                "wind_speed_kt": _num(o.wind_speed_ms * 1.94384 if o.wind_speed_ms is not None else None),
                                "wind_dir_deg": _num(o.wind_dir_deg)}
                               for o in (kept or [])]).encode("utf-8")
            return 200, body, "application/json", "no-store"
        return None

    # -- last session (session/state.py) -------------------------------------

    def session_state(self) -> dict:
        """This launch's view, to bring back at the next one in the same mode.
        The keys are the ones the Qt desktop saved, so its saved views still load."""
        feed = self.hazards.feed
        state = {
            "radar": {"data": self.radar.enabled, "product": self.radar.product,
                      "opacity": round(self._radar_opacity * 100)},
            "radar_site": self.radar.site,
            "satellite": {"mode": self.satellite.mode, "band": self.satellite.feed.band,
                          "opacity": round(self._sat_opacity * 100)},
            "hazards": {"day": self.hazards.spc_day, "spc_mode": self.hazards.spc_mode,
                        "watches": bool(getattr(feed, "_spc_watches_enabled", False)),
                        "mds": bool(getattr(feed, "_spc_mds_enabled", False)),
                        "nws_warnings": bool(getattr(feed, "_nws_enabled", False)),
                        "cwa": self._cwa_visible},
            "surface": {"sources": [sid for sid in self.surface_feed.sources
                                    if self.surface.source_enabled(sid)],
                        "plots": self._station_plots_visible},
        }
        if self.contour is not None:
            state["contours"] = {"products": sorted(self.contour.active)}
        return state

    def restore_session(self, state: dict) -> None:
        """Bring back the last session's view. Layers only turn on, so what the
        launch form turned on stays on, and its satellite sector and SPC
        product win over the saved ones."""
        radar = state.get("radar") or {}
        site = normalize_site(str(state.get("radar_site") or ""))
        # the other live modes start on the site nearest home
        if self.mode == "monitor" and site and site != self.radar.site:
            self.cmd_radar("site", site)
        if isinstance(radar.get("opacity"), (int, float)):
            self.cmd_radar("opacity", radar["opacity"] / 100)
        if radar.get("product") in RADAR_PRODUCTS and radar["product"] != self.radar.product:
            self.cmd_radar("product", radar["product"])
        if radar.get("data") and not self.radar.enabled and not runtime_flags.FLAGS.disable_radar:
            self.cmd_radar("toggle", True)

        sat = state.get("satellite") or {}
        if isinstance(sat.get("opacity"), (int, float)):
            self.cmd_satellite("opacity", sat["opacity"] / 100)
        if sat.get("band") in ("vis", "ir"):
            self.cmd_satellite("band", sat["band"])
        if not self._launch_satellite and sat.get("mode") in ("conus", "meso1", "meso2"):
            self.cmd_satellite("mode", sat["mode"])

        haz = state.get("hazards") or {}
        if haz.get("day") in SPC_DAY_PRODUCTS and haz["day"] != self.hazards.spc_day:
            self.cmd_hazards("spc_day", haz["day"])
        if "spc" not in self._launch_layers and haz.get("spc_mode"):
            self.cmd_hazards("spc_mode", haz["spc_mode"])
        for key, action in (("watches", "watches"), ("mds", "mds"), ("nws_warnings", "nws"), ("cwa", "cwa")):
            if haz.get(key):
                self.cmd_hazards(action, True)

        surface = state.get("surface") or {}
        for sid in surface.get("sources") or ():
            if sid in self.surface_feed.sources and not self.surface.source_enabled(sid):
                self.cmd_surface("source", True, sid)
        if "plots" in surface:
            self.cmd_surface("plots", bool(surface["plots"]))

        # turned on now; fetched once the source lists the current run's fields
        for product in (state.get("contours") or {}).get("products") or ():
            if isinstance(product, str):
                self.cmd_contour("product", True, product)

    # -- map-bridge slots -----------------------------------------------------

    def attach_slots(self, app) -> None:
        app.on_slot("on_map_click", self._on_map_click)
        app.on_slot("on_map_dblclick", self._on_map_dblclick)
        app.on_slot("on_annotation_click", self._on_annotation_click)
        app.on_slot("on_annotation_drag_end", self._on_annotation_drag_end)
        app.on_slot("on_drawing_click", self._on_drawing_click)
        app.on_slot("on_drawing_drag_end", self._on_drawing_drag_end)
        app.on_slot("on_storm_cone_click", self._on_storm_cone_click)
        app.on_slot("on_storm_cone_drag_end", self._on_storm_cone_drag_end)
        app.on_slot("on_storm_cone_place_drag_end", self._on_storm_cone_place_drag_end)
        app.on_slot("on_map_pick_for_route", self._on_map_pick_for_route)
        app.on_slot("on_private_pin_route", self._on_private_pin_route)
        app.on_slot("on_private_pin_copy", lambda text: self.hub.status("status_message", f"Copied {text}"))
        app.on_slot("on_track_point_add", lambda lat, lon: self.track.add_point(float(lat), float(lon)))
        app.on_slot("on_track_point_select", lambda pid: self.track.select(pid))
        app.on_slot("on_track_point_move",
                    lambda pid, lat, lon, keep=False: self.track.move_point(pid, float(lat), float(lon), bool(keep)))
        app.on_slot("on_radar_station_click", self._on_radar_station_click)
        app.on_slot("on_sounding_click", self.sounding.click_map)
        app.on_slot("on_obs_station_click", self.sounding.click_station)
        app.on_slot("on_satellite_idle", self.loop.mark_tiles_idle)
        app.on_slot("on_asos_bbox", self.surface.box_drawn)
        app.on_slot("on_asos_box_cancelled", self.surface.box_cancelled)
        app.on_slot("on_radar_gl_failed", self._on_radar_gl_failed)
        app.on_slot("on_map_loaded", lambda: self._on_map_loaded())
        app.on_slot("on_user_drag", self._on_user_drag)

    def _on_user_drag(self) -> None:
        """The map was dragged by hand while following: the page stopped, so
        the server stops too."""
        self.vehicles.user_dragged()
        self._push_vehicle_list()

    def _on_map_click(self, lat: float, lon: float) -> None:
        if self._click_mode == "measure" or self.map_tools.mode_name == "measure":
            self.map_tools.map_clicked(lat, lon)
        elif self._click_mode == "track" or self.track.editing:
            self.track.add_point(lat, lon)
        elif self._click_mode == "drawing" and self.shared_items.drawing_type:
            pts = self.shared_items.add_drawing_point(lat, lon)
            self.hub.publish("stormDrawingUpdatePreview", [json.dumps(pts)])
            self.hub.status("status_message", drawing_points_prompt(self.shared_items.drawing_type, len(pts)))
        elif self._click_mode == "annotation" and self.shared_items.annotation_type:
            type_key = self.shared_items.annotation_type
            if type_key == "fork":
                self._enter_click_mode("")
                self.shared_items.place_fork(lat, lon)
                self.hub.status("annotate_tool", "")
            else:
                self.hub.status("annotate_place_dialog", {"type_key": type_key, "lat": lat, "lon": lon})
        elif self._click_mode == "storm_motion_fix":
            scans = self.radar.scans()
            scan = scans[self.radar.frame] if scans and 0 <= self.radar.frame < len(scans) else None
            fix = self.shared_items.storm_motion_click(lat, lon, scan)
            if fix.kind == "confirm":
                self._pending_fix = fix
                self.hub.status("cone_motion_confirm", {
                    "lat": lat, "lon": lon,
                    "speed_kts": fix.motion["speed_kts"], "heading": fix.motion["heading"],
                    "first_time": fix.first_label, "second_time": fix.time_label,
                    "distance_nm": fix.motion["distance_nm"],
                })
            else:
                self.hub.status("status_message", fix_prompt(fix))
        elif self.sounding.active:
            self.sounding.click_map(lat, lon)

    def _on_map_dblclick(self, lat: float, lon: float) -> None:
        if self._click_mode != "drawing" or not self.shared_items.drawing_type:
            return
        dtype = self.shared_items.drawing_type
        outcome = self.shared_items.finish_drawing(lat, lon)
        pts = list(self.shared_items.drawing_points)
        if outcome != "ok":
            self.hub.publish("stormDrawingUpdatePreview", [json.dumps(pts)])
            self.hub.status("status_message", drawing_short_prompt(dtype, outcome))
            return
        self._enter_click_mode("")
        self.hub.status("annotate_tool", "")
        self.hub.status("drawing_finish_dialog", {"drawing_type": dtype, "coordinates": pts})

    def _on_annotation_click(self, aid: str) -> None:
        ann = self.shared_items.annotations.get(aid)
        if ann is not None:
            self.hub.status("annotation_edit_dialog", ann.to_dict())

    def _on_annotation_drag_end(self, aid: str, lat: float, lon: float) -> None:
        ann = self.shared_items.annotation_dropped(aid)
        if ann is not None:
            self.hub.status("annotation_move_confirm", {
                "id": aid, "type_key": ann.type_key, "label": ann.label,
                "old_lat": ann.lat, "old_lon": ann.lon, "lat": lat, "lon": lon,
            })

    def _on_drawing_click(self, did: str) -> None:
        if self._click_mode:
            return
        drw = self.shared_items.drawings.get(did)
        if drw is not None:
            self.hub.status("drawing_edit_dialog", drw.to_dict())

    def _on_drawing_drag_end(self, did: str, coords_json: str) -> None:
        dropped = self.shared_items.drawing_dropped(did, coords_json)
        if dropped is not None:
            drw, coords = dropped
            self.hub.status("drawing_move_confirm", {
                "id": did, "drawing_type": drw.drawing_type, "title": drw.title,
                "old_coordinates": drw.coordinates, "coordinates": coords,
            })

    def _on_storm_cone_click(self, cid: str) -> None:
        cone = self.shared_items.cones.get(cid)
        if cone is not None:
            self.hub.status("cone_edit_dialog", cone.to_dict())

    def _on_storm_cone_drag_end(self, cid: str, lat: float, lon: float) -> None:
        dropped = self.shared_items.cone_dropped(cid)
        if dropped is not None:
            cone, (was_lat, was_lon) = dropped
            self.hub.status("cone_move_confirm", {
                "id": cid, "old_lat": was_lat, "old_lon": was_lon, "lat": lat, "lon": lon,
            })

    def _on_storm_cone_place_drag_end(self, lat: float, lon: float) -> None:
        params = self.shared_items.pending_cone
        if params is None:
            return
        self.hub.status("cone_place_confirm", {
            "lat": lat, "lon": lon, "speed_kts": params["speed_kts"], "heading": params["heading"],
        })

    def _on_map_pick_for_route(self, lat: float, lon: float) -> None:
        which = self._route["pickMode"]
        if which in ("origin", "dest"):
            self.cmd_routing("set_point", which=which, lat=lat, lon=lon)

    def _on_private_pin_route(self, lat: float, lon: float, label: str = "") -> None:
        if self.mode == "viewer":
            return
        clean = (label or "").strip()
        if not clean or clean == "Private pin":
            clean = f"{lat:.5f}, {lon:.5f}"
        self.cmd_routing("set_point", which="dest", lat=lat, lon=lon, text=clean)
        if self._route["gpsLat"] is not None:
            self.cmd_routing("set_gps", which="origin")
            self.cmd_routing("go")
        self.hub.status("open_drawer", "route")

    def set_no_webgl(self, on: bool) -> None:
        self._radar_gl_failed = bool(on)
        self._push_radar_state()
        scans = self.radar.scans()
        if scans:
            self._show_radar_scan(scans[self.radar.frame])

    def debug_status_lines(self) -> list[str]:
        """Structured STATUS tab sections mirroring MainWindowDebugMixin."""
        lines = ["─── RADAR ───────────────────────────────"]
        if runtime_flags.FLAGS.disable_radar:
            lines.append("radar disabled by flag")
        else:
            feed = self.radar.feed
            mode_tag = "PNG (no-webgl)" if self._radar_gl_failed or runtime_flags.FLAGS.lite_mode else "WebGL"
            lines.append(
                f"enabled: {self.radar.enabled}  site: {self.radar.site}  "
                f"product: {self.radar.product}  render: {mode_tag}"
            )
            lines.append(
                f"running: {getattr(feed, '_running', '?')}  loop: {self.radar.looping}  "
                f"interval: {self._radar_speed_ms}ms"
            )
            for key, scans in list(self.radar.cache.items()):
                if scans:
                    ages = [f"{getattr(s, 'age_seconds', 0.0):.0f}s" for s in scans]
                    lines.append(f"  {key}: {len(scans)} frames  ages=[{', '.join(ages)}]")

        lines.append("─── MQTT ────────────────────────────────")
        if runtime_flags.FLAGS.disable_mqtt:
            lines.append("mqtt disabled by flag")
        elif getattr(self._broker_cfg, "configured", False):
            lines.append(
                f"host: {getattr(self._broker_cfg, 'host', '') or '(not configured)'}:"
                f"{getattr(self._broker_cfg, 'port', 0)}  tls: {getattr(self._broker_cfg, 'tls', True)}  "
                f"connected: {getattr(self.broker, 'connected', False)}"
            )
        else:
            lines.append("mqtt client not configured")

        lines.append("─── DATA INPUTS ─────────────────────────")
        gps = self._gps_reader
        if gps is not None:
            th = getattr(gps, "_thread", None)
            lines.append(f"GPS reader: port={getattr(gps, '_port', '?')}  alive={bool(th and th.is_alive())}")
        else:
            lines.append("GPS reader: not configured")
        watcher = self._obs_watcher
        if watcher is not None:
            cur = getattr(watcher, "_current_path", None)
            lines.append(f"obs watcher: dir={getattr(watcher, '_data_dir', '?')}  file={cur.name if cur else '?'}")
        else:
            lines.append("obs watcher: not configured")

        lines.append("─── VEHICLES ────────────────────────────")
        lines.append(f"tracked vehicles: {sorted(self.live_vehicles.vehicles.keys())}")
        lines.append(f"annotations: {len(self.shared_items.annotations)}  drawings: {len(self.shared_items.drawings)}")
        return lines

    def _on_radar_gl_failed(self, reason: str = "") -> None:
        log.warning("WebGL radar failed (%s); falling back to PNG", reason)
        self._radar_gl_failed = True
        self._push_radar_state()
        scans = self.radar.scans()
        if scans:
            self._show_radar_scan(scans[self.radar.frame])

    def _on_radar_station_click(self, site: str) -> None:
        self._radar_stations_visible = False
        self.hub.publish("stormSetRadarStationsVisible", [False], key="radar:stations_vis")
        self.radar.set_site(normalize_site(site) or site)
        self._push_radar_state()

    def _on_map_loaded(self) -> None:
        self._push_radar_state()
        self._push_sat_state()
        self._push_hazards_state()
        self._push_vehicle_list()
        self._push_local_scan()
        self._push_routing_state()
        self._push_track_state()
        self._push_timeline()

    # -- commands -------------------------------------------------------------

    def config(self) -> dict:
        overlays = self.settings.sources_of("overlay") if hasattr(self.settings, "sources_of") else ()
        stations = self.settings.sources_of("station_obs") if hasattr(self.settings, "sources_of") else ()
        tiles_dir = getattr(self.tiles, "dir", None)
        sounding_sources = self.settings.sources_of("sounding") if hasattr(self.settings, "sources_of") else ()
        return {
            "radar": {"site": self.radar.site, "product": self.radar.product,
                      "sites": self.radar_sites, "enabled": self.radar.enabled},
            "soundingProvider": self.sounding_provider_label,
            "soundingSources": [{"id": src.id, "label": src.short} for src in sounding_sources],
            "surfaceSources": [{"id": s.id, "label": s.short or s.name} for s in stations if s.where != "toolbar"],
            "launchObs": sorted(self._launch_obs),
            "launchHazards": {"spc": "outlook" if "spc" in self._launch_layers else "",
                              "nws": "nws" in self._launch_layers},
            "launchSatellite": self.satellite.mode,
            "contours": {"label": self.contour_source.short} if self.contour_source else None,
            "overlays": [{"id": s.id, "label": s.short or s.name} for s in overlays if s.where != "toolbar"],
            "deployLocs": bool(self._deploy_locs_geojson) and not runtime_flags.FLAGS.disable_deploy_locs,
            "nlcd": (tiles_dir / "storm_nlcd.mbtiles").is_file() if tiles_dir else False,
            "satBasemap": (tiles_dir / "satellite.mbtiles").is_file() if tiles_dir else False,
            "sharedItemsUrl": bool(self._shared_items_url),
            "routeAvailable": self.mode != "viewer",
            "recording": self._recording_enabled,
        }

    def cmd_radar(self, action: str, value=None) -> bool:
        if action == "toggle":
            self.radar.set_enabled(bool(value))
        elif action == "site":
            site = normalize_site(str(value or ""))
            if site:
                self.radar.set_site(site)
        elif action == "product":
            self.radar.set_product(str(value))
        elif action == "opacity":
            self._radar_opacity = max(0.1, min(1.0, float(value)))
            self.hub.publish("stormSetRadarOpacity", [self._radar_opacity], key="radar:opacity")
            self._push_radar_state()
        elif action == "stations":
            self._radar_stations_visible = bool(value)
            self.hub.publish("stormSetRadarStationsVisible", [self._radar_stations_visible], key="radar:stations_vis")
            self._push_radar_state()
        elif action == "loop":
            self.radar.set_looping(bool(value))
        elif action == "frame":
            self.radar.show_frame(int(value))
        elif action == "speed":
            self._radar_speed_ms = max(100, int(value))
            self._radar_timer.interval_ms = self._radar_speed_ms
            self._push_timeline()
        elif action == "fetch":
            self.radar.fetch()
        return True

    def cmd_satellite(self, action: str, value=None) -> bool:
        if action == "active":
            self.satellite.set_active(bool(value))
        elif action == "mode":
            if value not in ("", "conus", "meso1", "meso2"):
                return False
            self.satellite.set_mode(value)
            if not value:
                self._layer_status("satellite", "off", "")
            self.loop.satellite_changed(value)
            self.loop.publish_satellite()
            self._push_sat_state()
        elif action == "band":
            if not self.satellite.feed.set_band(value):
                return False
            self._push_sat_state()
        elif action == "opacity":
            self._sat_opacity = max(0.1, min(1.0, float(value)))
            self._push_satellite_opacity()
            self._push_sat_state()
        elif action == "loop":
            if value and self.loop.driver() != "satellite":
                return False
            self.satellite.set_looping(bool(value))
        elif action == "frame":
            self.satellite.request_frame(int(value))
        elif action == "speed":
            self._sat_speed_ms = max(100, int(value))
            self._sat_timer.interval_ms = self._sat_speed_ms
            self._push_timeline()
        return True

    def cmd_timeline(self, action: str, value=None) -> bool:
        driver = self.loop.driver() or "radar"
        if action == "play":
            if driver == "satellite":
                self.satellite.set_looping(not self.satellite.looping)
            else:
                self.radar.set_looping(not self.radar.looping)
        elif action == "step":
            delta = int(value or 0)
            if driver == "satellite":
                frames = self.satellite.frames()
                if frames:
                    self.satellite.request_frame((self.satellite.frame + delta) % len(frames))
            else:
                scans = self.radar.scans()
                if scans:
                    self.radar.show_frame((self.radar.frame + delta) % len(scans))
        elif action == "scrub" and value is not None:
            when = datetime.fromtimestamp(float(value) / 1000.0, tz=timezone.utc)
            picked = self.loop.scrub_target(when)
            if picked is not None:
                drv, idx = picked
                if drv == "satellite":
                    if self.satellite.looping:
                        self.satellite.set_looping(False)
                    self.satellite.request_frame(idx)
                else:
                    if self.radar.looping:
                        self.radar.set_looping(False)
                    self.radar.show_frame(idx)
        elif action == "live":
            if driver == "satellite":
                self.satellite.set_looping(False)
                frames = self.satellite.frames()
                if frames:
                    self.satellite.request_frame(len(frames) - 1)
            else:
                self.radar.set_looping(False)
                scans = self.radar.scans()
                if scans:
                    self.radar.show_frame(len(scans) - 1)
        elif action == "speed" and value is not None:
            idx = int(value) % len(LIVE_SPEEDS)
            ms = LIVE_SPEEDS[idx][0]
            self._radar_speed_ms = self._sat_speed_ms = ms
            self._radar_timer.interval_ms = self._sat_timer.interval_ms = ms
        self._push_timeline()
        return True

    def cmd_hazards(self, action: str, value=None) -> bool:
        if action == "spc_day":
            day = int(value)
            if day not in SPC_DAY_PRODUCTS:
                return False
            self.hazards.set_spc_day(day)
            if self.hazards.spc_mode in SPC_DAY_PRODUCTS[day]:
                self.hazards.fetch()
            elif self.hazards.spc_mode:
                self.hazards.set_spc_mode("")
        elif action == "spc_mode":
            self.hazards.set_spc_mode(str(value or ""))
        elif action == "watches":
            self.hazards.set_watches(bool(value))
        elif action == "mds":
            self.hazards.set_mds(bool(value))
        elif action == "nws":
            self.hazards.set_nws(bool(value))
        elif action == "nws_filter":
            self.hazards.set_nws_filter(set(value) if value is not None else None)
        elif action == "cwa":
            self.hazards.set_cwa(bool(value))
        elif action == "fetch":
            self.hazards.fetch()
        self._push_hazards_state()
        return True

    def cmd_vad(self, action: str, **kw) -> dict | bool:
        if action != "fetch":
            return False
        site = self.radar.site or "KTLX"
        def _fetch():
            from core.vad import calculate_vad_parameters, time_height_grid  # noqa: PLC0415
            from data.fetchers.vad_fetcher import fetch_recent_vads  # noqa: PLC0415
            vset = fetch_recent_vads(site)
            if not len(vset):
                self.hub.status("vad_data", {"empty": True, "title": f"{site} VAD"})
                return
            profiles = []
            for p in vset.profiles:
                par = calculate_vad_parameters(p)
                profiles.append({
                    "time": p.timestamp.isoformat(),
                    "ts": p.timestamp.timestamp(),
                    "label": p.label,
                    "heightsM": [round(float(x), 1) for x in p.heights_m],
                    "uKt": [round(float(x), 2) for x in p.u_component()],
                    "vKt": [round(float(x), 2) for x in p.v_component()],
                    "wdir": [round(float(x), 1) for x in p.wind_dir],
                    "wspd": [round(float(x), 1) for x in p.wind_spd],
                    "params": {
                        "bwd_0_6": _num(par.bwd_0_6),
                        "shear_0_1": _num(par.shear_0_1),
                        "shear_0_3": _num(par.shear_0_3),
                        "bunkers_dir": _num(par.bunkers_dir),
                        "bunkers_spd": _num(par.bunkers_spd),
                        "bunkers_u_kt": _num(par.bunkers_u_ms * 1.94384 if par.bunkers_u_ms is not None else None),
                        "bunkers_v_kt": _num(par.bunkers_v_ms * 1.94384 if par.bunkers_v_ms is not None else None),
                        "srh_0_1": _num(par.srh_0_1),
                        "srh_0_3": _num(par.srh_0_3),
                        "grw_0_1": _num(par.grw_0_1),
                        "grw_0_3": _num(par.grw_0_3),
                        "grw_0_6": _num(par.grw_0_6),
                        "srw_0_1": _num(par.srw_0_1),
                        "srw_0_3": _num(par.srw_0_3),
                        "srw_0_6": _num(par.srw_0_6),
                    },
                })
            grid = time_height_grid(vset)
            th = None
            if grid is not None:
                edges, col = grid.column_edges()
                th = {
                    "heightsM": [round(float(x), 1) for x in grid.heights_m],
                    "edges": [float(x) for x in edges],
                    "columns": [int(x) for x in col],
                    "uKt": [[_num(x) for x in row] for row in grid.u_kt],
                    "vKt": [[_num(x) for x in row] for row in grid.v_kt],
                    "spdKt": [[_num(x) for x in row] for row in grid.speed_kt],
                }
            self.hub.status("vad_data", {
                "selected": site,
                "sources": [{"id": site, "label": f"{site} NEXRAD ({len(vset)})"}],
                "title": f"{site} VAD Wind Profile",
                "hasIntensity": False,
                "boundKt": vset.hodograph_bound_kt(),
                "activeIndex": 0,
                "profiles": profiles,
                "timeHeight": th,
            })
        threading.Thread(target=_fetch, daemon=True, name="live-vad").start()
        return {"loading": True}

    def cmd_surface(self, action: str, value=None, source: str = "") -> bool:
        if action == "source":
            self.surface.source_toggled(source, bool(value))
            self.hub.status("source_toggle", {"id": source, "enabled": self.surface.source_enabled(source)},
                            key=f"source_toggle:{source}")
        elif action == "asos":
            self.surface.asos_toggled(bool(value))
        elif action == "asos_box":
            self.surface.new_box()
        elif action == "plots":
            self._station_plots_visible = bool(value)
            self.hub.publish("stormSetSurfaceStationPlotsVisible", [self._station_plots_visible],
                             key="surface:plots_vis")
        return True

    def cmd_contour(self, action: str, value=None, product: str = "") -> bool:
        if self.contour is None:
            return False
        if action == "visible":
            self.contour.visible_toggled(bool(value))
        elif action == "product":
            self.contour.product_toggled(product, bool(value))
        elif action == "frame":
            self._contour_time = str(value)
            self.contour.frame_requested()
        elif action == "refresh":
            self.contour.refresh_requested()
        self._push_contour_active()
        return True

    def cmd_sounding(self, action: str, value=None) -> bool:
        if action == "activate":
            self._enter_click_mode("sounding")
            self.sounding.activate(str(value or "hrrr"))
        elif action == "deactivate":
            if self._click_mode == "sounding":
                self._enter_click_mode("")
        elif action == "mode":
            self.sounding.set_mode(str(value))
        elif action == "provider":
            self.sounding.fetch_provider()
        elif action == "compare" and isinstance(value, dict):
            source = value.get("source")
            primary = value.get("primary")
            with self._sounding_lock:
                if (self._sounding_request is not None or primary != self._sounding_id
                        or not isinstance(source, str) or source not in self._sounding_available):
                    return False
                self._sounding_request = (primary, source)
                meta = self._sounding_available[source]
            try:
                self.sounding.request_comparison(source, meta)
            except Exception:
                with self._sounding_lock:
                    if self._sounding_request == (primary, source):
                        self._sounding_request = None
                raise
        elif action == "hrrr" and isinstance(value, dict):
            self.sounding.set_mode("hrrr")
            self.sounding.click_map(float(value["lat"]), float(value["lon"]))
        elif action == "obs" and isinstance(value, dict):
            sid = str(value["id"])
            info = RAOB_STATIONS.get(sid, {})
            self.sounding.click_station(
                sid,
                str(value.get("name") or info.get("name") or sid),
                float(value.get("lat") or info.get("lat") or 0.0),
                float(value.get("lon") or info.get("lon") or 0.0),
                float(value.get("elev") or info.get("elev") or 0.0),
            )
        return True

    def cmd_vehicles(self, action: str, id: str = "", value=None) -> bool:
        if action == "follow":
            if value and id:
                self.vehicles.select_first(id)   # follow_target() is the first selected
            self.vehicles.set_follow(bool(value))
        elif action == "hide":
            if value:
                self.hidden_vehicles.add(id)
                self.vehicles.hide(id)
                self._on_vehicle_hidden(id)
            else:
                self.hidden_vehicles.discard(id)
        elif action == "focus":
            obs = self.live_vehicles.vehicles.get(id)
            if obs:
                self.hub.publish("stormFlyTo", [obs.lat, obs.lon, 11])
        elif action == "recenter":
            self.vehicles.recenter()
        elif action == "plots":
            self.hub.publish("stormSetStationPlotsVisible", [bool(value)], key="vehicles:plots_vis")
        elif action in ("select", "select_focus"):
            if bool(value) != (id in self.vehicles.selected):
                self.vehicles.toggle_selected(id)
            if action == "select_focus":
                vehicle = self.live_vehicles.vehicles.get(id)
                if vehicle:
                    self.hub.publish("stormFlyTo", [vehicle.lat, vehicle.lon, 13])
        self._push_vehicle_list()
        return True

    def cmd_trails(self, **kw) -> bool:
        remap = {
            "enabled": "on",
            "window_min": "minutes",
            "barbs": "wind_barbs",
            "sr_barbs": "storm_relative_barbs",
        }
        mapped = {remap.get(k, k): v for k, v in kw.items()}
        valid = {k: v for k, v in mapped.items() if k in self.trails.options._fields}
        self.trails.set_options(**self.trails.options._replace(**valid)._asdict())
        self.trails.request()
        return True

    def cmd_map(self, action: str, value=None, id: str = "") -> bool:
        if action == "measure":
            if value:
                self._enter_click_mode("measure")
                self.map_tools.enter("measure")
            else:
                if self._click_mode == "measure":
                    self._click_mode = ""
                self.map_tools.exit()
        elif action == "measure_from" and isinstance(value, (list, tuple)) and len(value) == 2:
            self._enter_click_mode("measure")
            self.map_tools.enter("measure")
            self.map_tools.map_clicked(float(value[0]), float(value[1]))
        elif action == "annotations":
            self._annotations_visible = bool(value)
            self.hub.publish("stormSetAnnotationsVisible", [self._annotations_visible], key="map:annotations_vis")
        elif action == "landcover":
            self.base_layers.nlcd_toggled(bool(value))
        elif action == "landcover_opacity":
            self.base_layers.nlcd_opacity_changed(float(value))
        elif action == "sat_basemap":
            self.base_layers.basemap_toggled(bool(value))
        elif action == "overlay":
            self.hub.publish("stormSetSourceOverlayVisible", [id, bool(value)], key=f"overlay_vis:{id}")
            self.hub.status("source_toggle", {"id": id, "enabled": bool(value)}, key=f"source_toggle:{id}")
        return True

    def cmd_deploy_locs(self, action: str, value=None, metric: str = "rank_abi") -> bool:
        defaults = {"rank_abi": 1, "rank_aoi": 1, "rqi": 0.8}
        if action == "visible":
            self._deploy_locs_visible = bool(value)
            self.hub.publish("stormSetDeployLocsVisible", [self._deploy_locs_visible], key="deploy_locs:vis")
        elif action == "metric" and metric in defaults:
            self._deploy_locs_metric = metric
            self._deploy_locs_threshold = defaults[metric]
            self.hub.publish("stormSetDeployLocsMetric", [metric], key="deploy_locs:metric")
        elif action == "filter" and metric == self._deploy_locs_metric:
            self._deploy_locs_threshold = float(value)
        elif action == "size":
            self._deploy_locs_size = max(2, min(20, int(value)))
            self.hub.publish("stormSetDeployLocsSize", [self._deploy_locs_size], key="deploy_locs:size")
        else:
            return False
        if action in ("metric", "filter"):
            self.hub.publish("stormSetDeployLocsFilter", [self._deploy_locs_metric, self._deploy_locs_threshold],
                             key="deploy_locs:filter")
        self.hub.status("deploy_locs_state", {
            "visible": self._deploy_locs_visible, "metric": self._deploy_locs_metric,
            "threshold": self._deploy_locs_threshold, "size": self._deploy_locs_size,
        })
        return True

    def cmd_annotate(self, action: str, **kw) -> bool | dict:
        si = self.shared_items
        creator = self.vehicle_id or self.mode
        if action == "tool":
            type_key = str(kw.get("type_key") or "")
            if not type_key:
                if self._click_mode == "storm_motion_fix" and si.motion_fix is not None and not kw.get("force"):
                    return True
                self._enter_click_mode("")
                self.hub.status("annotate_tool", "")
                return True
            click_mode, prompt, needs_click = tool_mode(type_key)
            if type_key in DRAWING_TYPE_MAP:
                self._enter_click_mode("drawing")
                si.begin_drawing(type_key)
                self.hub.publish("stormDrawingModeSet", [True, type_key])
            elif click_mode == "storm_motion_fix":
                self._enter_click_mode("storm_motion_fix")
            else:
                self._enter_click_mode("annotation")
                si.annotation_type = type_key
            text = f"{prompt}  —  click map to place" if needs_click else prompt
            self.hub.status("status_message", text)
            self.hub.status("annotate_tool", type_key)
            return True

        if action == "place":
            type_key = str(kw["type_key"])
            lat, lon = float(kw["lat"]), float(kw["lon"])
            if type_key == "fork":
                self._enter_click_mode("")
                si.place_fork(lat, lon)
                self.hub.status("annotate_tool", "")
            else:
                ann = Annotation.new(type_key=type_key, lat=lat, lon=lon,
                                     label=str(kw.get("label") or ""), creator=creator)
                si.place_annotation(ann)
            return True

        if action == "open_edit":
            self._on_annotation_click(str(kw["id"]))
            return True

        if action == "begin_move":
            if str(kw["id"]) in si.annotations:
                si.begin_annotation_move(str(kw["id"]))
            return True

        if action == "edit":
            aid = str(kw["id"])
            op = str(kw.get("op") or "")
            ann = si.annotations.get(aid)
            if ann is None:
                return False
            if op == "delete":
                si.delete_annotation(aid)
            elif op == "save":
                ann.label = str(kw.get("label") or "").strip() or ann.label
                si.update_annotation(ann)
            elif op == "move":
                si.begin_annotation_move(aid)
            return True

        if action == "move_resolve":
            ann = si.annotations.get(str(kw["id"]))
            if ann is None:
                return False
            si.annotation_move_resolved(ann, float(kw["lat"]), float(kw["lon"]), bool(kw.get("accepted")))
            return True

        if action == "draw_from":
            dtype = str(kw["type_key"])
            self.cmd_annotate("tool", type_key=dtype)
            self._on_map_click(float(kw["lat"]), float(kw["lon"]))
            return True

        if action == "cancel_drawing":
            self._enter_click_mode("")
            self.hub.status("annotate_tool", "")
            return True

        if action == "place_drawing":
            dtype = str(kw["drawing_type"])
            coords = [[float(p[0]), float(p[1])] for p in (kw.get("coordinates") or [])]
            if not coords:
                return False
            title = str(kw.get("title") or "").strip() or DRAWING_TYPE_MAP.get(dtype, {}).get("label", dtype)
            drw = DrawingAnnotation.new(
                drawing_type=dtype, coordinates=coords, title=title,
                color=kw.get("color"), line_style=str(kw.get("line_style") or "solid"),
                creator=creator,
            )
            si.place_drawing(drw)
            return True

        if action == "open_edit_drawing":
            did = str(kw["id"])
            drw = si.drawings.get(did)
            if drw is not None:
                self.hub.status("drawing_edit_dialog", drw.to_dict())
            return True

        if action == "begin_drawing_move":
            return si.begin_drawing_move(str(kw["id"]))

        if action == "edit_drawing":
            did = str(kw["id"])
            op = str(kw.get("op") or "")
            drw = si.drawings.get(did)
            if drw is None:
                return False
            if op == "delete":
                si.delete_drawing(did)
            elif op == "flip":
                drw.flipped = not drw.flipped
                si.update_drawing(drw)
            elif op == "move":
                si.begin_drawing_move(did)
            elif op == "save":
                drw.title = str(kw.get("title") or "").strip() or drw.title
                if kw.get("color"):
                    drw.color = str(kw["color"])
                if kw.get("line_style"):
                    drw.line_style = str(kw["line_style"])
                si.update_drawing(drw)
            return True

        if action == "move_drawing_resolve":
            drw = si.drawings.get(str(kw["id"]))
            if drw is None:
                return False
            si.drawing_move_resolved(drw, kw.get("coordinates") or drw.coordinates, bool(kw.get("accepted")))
            return True

        if action == "cone_from_fix":
            fix = self._pending_fix
            self._pending_fix = None
            if fix is None:
                return False
            self._enter_click_mode("")
            self.hub.status("annotate_tool", "")
            si.make_cone_from_fix(float(kw["lat"]), float(kw["lon"]), fix)
            return True

        if action == "cone_prepare_drag":
            self._enter_click_mode("storm_cone_place")
            si.pending_cone = {"heading": float(kw["heading"]), "speed_kts": float(kw["speed_kts"])}
            self.hub.publish("stormSetStormConePlacementMode", [True])
            self.hub.status("status_message", "storm cone — click and drag to place")
            return True

        if action == "cone_from_params":
            if si.pending_cone is None:
                si.pending_cone = {"heading": float(kw["heading"]), "speed_kts": float(kw["speed_kts"])}
            self._enter_click_mode("")
            self.hub.status("annotate_tool", "")
            si.make_cone_from_params(float(kw["lat"]), float(kw["lon"]))
            return True

        if action == "open_edit_cone":
            self._on_storm_cone_click(str(kw["id"]))
            return True

        if action == "begin_cone_move":
            if str(kw["id"]) in si.cones:
                si.begin_cone_move(str(kw["id"]))
            return True

        if action == "edit_cone":
            cid = str(kw["id"])
            op = str(kw.get("op") or "")
            cone = si.cones.get(cid)
            if cone is None:
                return False
            if op == "delete":
                si.delete_cone(cid)
            elif op == "save":
                si.edit_cone(cone, float(kw["speed_kts"]), float(kw["heading"]))
            elif op == "move":
                si.begin_cone_move(cid)
            return True

        if action == "move_cone_resolve":
            cone = si.cones.get(str(kw["id"]))
            if cone is None:
                return False
            si.cone_move_resolved(cone, float(kw["lat"]), float(kw["lon"]), bool(kw.get("accepted")))
            return True

        if action == "refresh":
            if self._shared_items_url:
                threading.Thread(target=self._fetch_shared_items, daemon=True).start()
            return True

        return False

    def cmd_scan_sector(self, action: str, vehicle_id: str = "", **kw) -> dict | bool:
        vid = vehicle_id or self.vehicle_id or "storm"
        if action == "get":
            active = self.vehicles.scans.get(vid)
            lat = kw.get("lat")
            lon = kw.get("lon")
            if lat is None or lon is None:
                lat, lon, fallback = self.vehicles.scan_origin(vid)
            else:
                lat, lon, fallback = float(lat), float(lon), False
            return {
                "vehicle_id": vid,
                "lat": lat, "lon": lon,
                "fallback": fallback,
                "active_scan": active.to_dict() if active and active.active else None,
                "saved": {
                    "mode": str(self.store.get(f"{self._SCAN_KEY_PREFIX}/mode", "sector")),
                    "range_m": float(self.store.get(f"{self._SCAN_KEY_PREFIX}/range_m", 8000.0)),
                    "inner_range_m": float(self.store.get(f"{self._SCAN_KEY_PREFIX}/inner_range_m", 0.0)),
                    "azimuth_deg": float(self.store.get(f"{self._SCAN_KEY_PREFIX}/azimuth_deg", 270.0)),
                    "beam_width_deg": float(self.store.get(f"{self._SCAN_KEY_PREFIX}/beam_width_deg", 60.0)),
                    "follow_vehicle": bool(self.store.get(f"{self._SCAN_KEY_PREFIX}/follow_vehicle", False)),
                },
            }

        if self.mode == "viewer":
            return False

        if action == "apply":
            mode = str(kw.get("mode") or "sector")
            lat, lon = float(kw["lat"]), float(kw["lon"])
            range_m = float(kw.get("range_m", 8000.0)) if mode in ("circle", "sector") else None
            inner_range_m = float(kw.get("inner_range_m", 0.0)) if mode in ("circle", "sector") else 0.0
            azimuth_deg = float(kw.get("azimuth_deg", 270.0)) if mode == "sector" else None
            beam_width_deg = float(kw.get("beam_width_deg", 60.0)) if mode == "sector" else None
            follow_vehicle = bool(kw.get("follow_vehicle", mode == "point"))
            self.store.set(f"{self._SCAN_KEY_PREFIX}/mode", mode)
            if range_m is not None:
                self.store.set(f"{self._SCAN_KEY_PREFIX}/range_m", range_m)
            self.store.set(f"{self._SCAN_KEY_PREFIX}/inner_range_m", inner_range_m)
            if azimuth_deg is not None:
                self.store.set(f"{self._SCAN_KEY_PREFIX}/azimuth_deg", azimuth_deg)
            if beam_width_deg is not None:
                self.store.set(f"{self._SCAN_KEY_PREFIX}/beam_width_deg", beam_width_deg)
            self.store.set(f"{self._SCAN_KEY_PREFIX}/follow_vehicle", follow_vehicle)
            sector = ScanSector(
                vehicle_id=vid, active=True, mode=mode, lat=lat, lon=lon,
                range_m=range_m, inner_range_m=inner_range_m,
                azimuth_deg=azimuth_deg, beam_width_deg=beam_width_deg,
                follow_vehicle=follow_vehicle,
            )
            self.vehicles.start_scan(sector)
            return True

        if action == "stop":
            if vid == self.vehicle_id:
                self.vehicles.stop_scan()
            else:
                existing = self.vehicles.scans.pop(vid, None)
                if existing is not None:
                    self.vehicles.publish_scan.emit(ScanSector(
                        vehicle_id=vid, active=False, mode=existing.mode,
                        lat=existing.lat, lon=existing.lon,
                        range_m=existing.range_m, inner_range_m=existing.inner_range_m,
                        azimuth_deg=existing.azimuth_deg, beam_width_deg=existing.beam_width_deg,
                        follow_vehicle=existing.follow_vehicle,
                    ))
                    self.vehicles.scans_changed.emit(list(self.vehicles.scans.values()))
            return True
        return False

    def cmd_routing(self, action: str, **kw) -> dict | bool:
        r = self._route
        if self.mode == "viewer":
            return False

        if action == "state":
            return self._routing_payload()

        if action == "pick":
            which = str(kw.get("which") or "")
            if which == r["pickMode"] or not which:
                if self._click_mode == "route_pick":
                    self._enter_click_mode("")
                else:
                    r["pickMode"] = ""
                    self.hub.publish("stormSetRoutePickMode", [False])
            else:
                self._enter_click_mode("route_pick")
                r["pickMode"] = which
                self.hub.publish("stormSetRoutePickMode", [True])
                self.hub.status("status_message", "route — click map to pick the point")
            self._push_routing_state()
            return True

        if action == "set_point":
            which = str(kw["which"])
            lat, lon = float(kw["lat"]), float(kw["lon"])
            label = str(kw.get("text") or f"{lat:.5f}, {lon:.5f}")
            if self._click_mode == "route_pick":
                self._click_mode = ""
                self.hub.publish("stormSetRoutePickMode", [False])
                self.hub.status("status_message", "")
            r["pickMode"] = ""
            if which == "origin":
                r["originLat"], r["originLon"], r["originText"], r["originGps"] = lat, lon, label, False
            else:
                r["destLat"], r["destLon"], r["destText"], r["destGps"] = lat, lon, label, False
            self._push_routing_state()
            return True

        if action == "set_gps":
            if r["gpsLat"] is None:
                return False
            which = str(kw.get("which") or "origin")
            txt = f"{r['gpsLat']:.5f}, {r['gpsLon']:.5f}"
            if which == "origin":
                r["originLat"], r["originLon"], r["originText"], r["originGps"] = r["gpsLat"], r["gpsLon"], txt, True
            else:
                r["destLat"], r["destLon"], r["destText"], r["destGps"] = r["gpsLat"], r["gpsLon"], txt, True
            self._push_routing_state()
            return True

        if action == "set_vehicle":
            vid = str(kw["id"])
            v = self.live_vehicles.vehicles.get(vid)
            if v is None or v.lat is None or v.lon is None:
                return False
            which = str(kw.get("which") or "origin")
            if which == "origin":
                r["originLat"], r["originLon"], r["originText"], r["originGps"] = v.lat, v.lon, vid, True
            else:
                r["destLat"], r["destLon"], r["destText"], r["destGps"] = v.lat, v.lon, vid, True
            self._push_routing_state()
            return True

        if action == "go":
            if "origin_text" in kw and str(kw["origin_text"]).strip() != r["originText"]:
                r["originText"] = str(kw["origin_text"]).strip()
                r["originLat"] = r["originLon"] = None
                r["originGps"] = False
            if "dest_text" in kw and str(kw["dest_text"]).strip() != r["destText"]:
                r["destText"] = str(kw["dest_text"]).strip()
                r["destLat"] = r["destLon"] = None
                r["destGps"] = False

            if r["originLat"] is None:
                if not r["originText"].strip():
                    r["status"] = "Enter a starting point"
                    self._push_routing_state()
                    return False
                parsed = self._parse_latlon(r["originText"])
                if parsed is not None:
                    r["originLat"], r["originLon"] = parsed
                else:
                    r["status"] = "Geocoding start…"
                    r["geocodingOrigin"] = True
                    self._push_routing_state()
                    self.routing_feed.geocode(r["originText"].strip(), is_origin=True)
                    return True

            if r["destLat"] is None:
                if not r["destText"].strip():
                    r["status"] = "Enter a destination"
                    self._push_routing_state()
                    return False
                parsed = self._parse_latlon(r["destText"])
                if parsed is not None:
                    r["destLat"], r["destLon"] = parsed
                else:
                    r["status"] = "Geocoding destination…"
                    r["geocodingDest"] = True
                    self._push_routing_state()
                    self.routing_feed.geocode(r["destText"].strip(), is_origin=False)
                    return True

            self._start_route_fetch()
            return True

        if action == "clear":
            gps_lat, gps_lon = r["gpsLat"], r["gpsLon"]
            self._route = self._blank_route_state()
            self._route["gpsLat"], self._route["gpsLon"] = gps_lat, gps_lon
            if self._click_mode == "route_pick":
                self._click_mode = ""
                self.hub.publish("stormSetRoutePickMode", [False])
            self.hub.publish("stormClearRoute", [], key="route:line")
            self.hub.drop("route:dest", "stormClearRoute", [])
            self.hub.status("status_nav", None)
            self._layer_status("route", "off", "")
            self._push_routing_state()
            return True

        return False

    def cmd_recording(self, on=None) -> dict:
        if self.mode != "monitor":
            return {"recording": False, "enabled": False, "count": 0}
        next_on = (not self._recording_enabled) if on is None else bool(on)
        self.store.set(self._RECORD_KEY, next_on)
        self._apply_recording(next_on)
        return {
            "recording": self._recorder is not None,
            "enabled": self._recording_enabled,
            "count": self._recorder.count if self._recorder else 0,
        }
