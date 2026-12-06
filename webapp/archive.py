"""Server-side runtime for ARCHIVE mode: runs archive clock,
Level 2 radar, GOES satellite, SPC/NWS hazards, damage paths, ASOS replay,
soundings, Doppler lidar (scans & stares), VAD wind profiles, provider drawers,
vehicle playback + observation trails, storm track editing, and case packages.

Pure Python (no PyQt6 / qt_compat): mirrors ``ui/app/main_window_archive.py``
and sibling mixins directly onto ``session/`` and ``archive/`` over ``Hub``.
"""
from __future__ import annotations

import base64
import json
import logging
import math
import threading
import uuid
from collections import OrderedDict
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import numpy as np

import config
import runtime_flags
from archive import combined
from archive.fetchers.asos_archive_fetcher import ArchiveAsosFeed
from archive.fetchers.damage_paths_archive_fetcher import ArchiveDamagePathsFeed
from archive.fetchers.hazard_archive_fetcher import ArchiveHazardFeed
from archive.fetchers.mqtt_reader import ArchiveMQTTFeed
from archive.fetchers.radar_archive_fetcher import (
    ARCHIVE_UNAVAILABLE_STATIONS,
    ArchiveRadarFeed,
    VelocityOptions,
)
from archive.fetchers.satellite_archive_fetcher import ArchiveSatelliteFeed
from archive.fetchers.sounding_archive_fetcher import ArchiveSoundingFeed
from archive.fetchers.vehicle_obs_archive_fetcher import ArchiveVehicleObsFeed
from archive.session import ArchiveSession, activity_from, session_bounds
from archive.time_controller import SPEED_OPTIONS, TimeControllerFeed
from archive.vehicle_obs import nearest_fix
from core import case_package, package_sources, provenance
from core.derived import QUANTITIES
from core.geo import haversine_km
from core.level2_radar_scan import L2_PRODUCTS
from core.live_vehicles import LiveVehicles
from core.observation import Observation
from core.scan_sector import feature_collection as scan_sector_feature_collection
from core.storm_track import parse_track_csv, rows_to_points, track_csv_text
from core.timers import RepeatingTimer, call_later
from core.vad import calculate_vad_parameters, time_height_grid
from core.vehicle_history import VehicleHistoryStore
from data.radar.feed import normalize_site
from data.radar.stations import NEXRAD_SITES, NOT_NEAREST_SITES
from data.stations.sounding_stations import STATIONS as RAOB_STATIONS, build_stations_geojson
from session import case as case_session
from session.archive_clock import ArchiveClockSession
from session.archive_radar import ArchiveRadarSession, Playback, SHARP_WAIT_MS
from session.base_layers import BaseLayersSession
from session.case import CaseSession, ExportJob, iso as case_iso
from session.hazards import SPC_DAY_PRODUCTS
from session.lidar import LidarSession
from session.map_tools import MapToolsSession
from session.provider_drawer import ProviderDrawerSession
from session.sounding import SoundingSession
from session.surface import ASOS_BOX_PROMPT, ArchiveAsosSession
from session.track import TrackSession
from session.trails import TrailSession, merge_observations
from session.vehicles import VehicleSession
from settings import code_providers
from ui.app.archive_radar_renderer import ArchiveRadarRenderer
from ui.app.lidar_renderer import render_sweep
from ui.app.radar_superres_cache import RadarSuperresCache
from ui.layers.surface_plot_layer import _surface_obs_fingerprint
from ui.map import radar_overlay as ro
from webapp.soundings import SoundingPlots
from webapp.vehicle_history import series_payload
from web.hazard_text import HazardText
from web.hub import Hub, SessionPublisher
from web.plots import RenderedPlots, drop_vehicle_plot, publish_vehicle_plot
from webapp import files as file_browser
from webapp.commands import CommandError
from webapp.studio import StudioController

log = logging.getLogger(__name__)

AGE_COLORS = {0: "#2ECC71", 1: "#F5A623", 2: "#E74C3C", 3: "#8E9AAF"}
DAMAGE_BOX_PROMPT = "Damage paths — drag a box on the map"
RADAR_WAIT_FOR_VEHICLES_S = 10.0
MAX_GL_SCANS = 12
MAX_PNG_SCANS = 16
MAX_SAT_FRAMES = 8
MAX_LIDAR_IMAGES = 8
STARE_MAX_COLUMNS = 1500
STARE_CHUNK_RAYS = 5000
VAD_DEFAULT_INTENSITY = 1.002


def _num(v):
    if v is None:
        return None
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _velocity_tag(scan) -> str:
    notes = getattr(scan, "velocity_processing", "") or ""
    if notes.startswith("dealiased"):
        return " · dealiased"
    if notes.startswith("raw:"):
        return " · not dealiased"
    return ""


def _timezone_labels(settings) -> list[dict]:
    zones = tuple(getattr(getattr(settings, "map", None), "time_zones", ()) or ())
    out = [{"id": "UTC", "label": "UTC"}]
    for z in zones:
        try:
            ZoneInfo(z)
            out.append({"id": z, "label": z.rsplit("/", 1)[-1].replace("_", " ")})
        except Exception:
            pass
    if len(out) == 1:
        local = datetime.now().astimezone().tzname() or "LOCAL"
        out.append({"id": "LOCAL", "label": local})
    return out


class ArchiveMenuInputs:
    """``MenuInputs`` adapter for ARCHIVE's map right-click context menu."""

    def __init__(self, runtime: "ArchiveRuntime"):
        self._rt = runtime

    def mode(self): return "archive"
    def hrrr(self): return False
    def annotations(self): return False
    def cones(self): return False

    def radar_sites(self):
        return list(self._rt.radar_sites)

    def radar_excluded(self):
        return set(NOT_NEAREST_SITES) | set(ARCHIVE_UNAVAILABLE_STATIONS)

    def provider_sounding(self):
        label = self._rt.provider_sounding_label
        if not label:
            return None
        return (label, True)

    def annotation_type(self, _aid): return None
    def drawing_title(self, _did): return None

    def vehicle_followable(self, vid):
        return vid in self._rt.live_vehicles.vehicles

    def vehicle_timeseries(self, vid):
        if vid in self._rt.live_vehicles.history:
            return True
        return bool(self._rt.get_vehicle_history(vid))


class ArchiveRuntime:
    """Runs one ARCHIVE session inside the browser app server."""

    def __init__(self, hub: Hub | SessionPublisher, store, settings, tiles,
                 archive_start: datetime, *, case_package_path: str = "",
                 on_restart=None):
        self.hub = hub
        self.store = store
        self.settings = settings
        self.tiles = tiles
        self.mode = "archive"
        self.archive_time = _utc(archive_start)
        self.on_restart = on_restart
        self._lock = threading.RLock()
        self._started = False
        self._stopped = False
        self._click_mode = ""

        # Case package activation BEFORE starting archive fetchers
        provenance.reset(active=True)
        package_sources.deactivate()
        self._case_export: ExportJob | None = None
        self._case_export_timer: RepeatingTimer | None = None
        self._case_package_at_start: Path | None = None
        self._package_radar_station: str | None = None
        self._package_radar_view: dict | None = None
        if case_package_path:
            try:
                path = file_browser.resolve_allowed(
                    case_package_path, file_browser.allowed_roots(settings), must_exist=True
                )
                manifest, _ = case_package.read(path)
                package_sources.activate(path, manifest.get("data", []))
                self._case_package_at_start = path
            except Exception as exc:  # noqa: BLE001
                log.warning("Case package %s not usable at launch: %s", case_package_path, exc)

        self.archive_session = ArchiveSession(start_time=self.archive_time)
        self.clock = TimeControllerFeed(start_time=self.archive_time)
        self.clock_session = ArchiveClockSession(self.clock, opened=self.archive_time)
        self.tz_specs = _timezone_labels(settings)

        # Status & loading tracking
        self._status = {"radar": "Radar: waiting", "satellite": "Sat: off", "obs": "OBS: probing",
                        "radarError": False, "satError": False, "obsActive": False}
        self._loading = {"hazards": "pending", "vehicle tracks": "pending", "radar": "pending"}
        self._loading_status = ""
        self._activities: OrderedDict[str, str] = OrderedDict()

        # Radar caches & render session
        self.radar_sites = [
            {"site_id": s, "name": n, "lat": lat, "lon": lon}
            for s, n, lat, lon in NEXRAD_SITES
        ]
        self._radar_station_sites = list(self.radar_sites)
        self._radar_stations_visible = False
        self._radar_gl_failed = bool(
            runtime_flags.FLAGS.no_webgl
            or store.get("map/no_webgl", False)
        )
        self._radar_opacity = 0.75
        self._radar_on = not runtime_flags.FLAGS.disable_radar
        if not self._radar_on:
            self._status["radar"] = "Radar: off"
            self._loading["radar"] = "done"
        self._radar_product = "reflectivity"
        self._radar_tilt_idx = 0
        self._radar_dealias = False
        self._radar_products_list: list[dict] = []
        self._radar_tilts_list: list[float] = []
        self._radar_station_awaiting_dense = False
        self._radar_station_provisional = False
        self._radar_station_user_picked = False
        self._radar_feed: ArchiveRadarFeed | None = None
        self._current_radar_scan = None
        self._gl_cache: OrderedDict[str, dict] = OrderedDict()
        self._png_cache: OrderedDict[str, tuple[bytes, list]] = OrderedDict()

        grid = int(ro.RENDER_GRID_SIZE)
        self.radar_session = ArchiveRadarSession(
            ArchiveRadarRenderer(),
            RadarSuperresCache(capacity=12),
            playback=lambda: Playback(self.clock.current_time, self.clock.is_playing, self.clock.speed),
            station=lambda: self._radar_feed.station if self._radar_feed is not None else None,
            next_scan_after=lambda t: self._radar_feed.next_scan_after(t) if self._radar_feed else None,
            render_grid=grid,
            sharp_size=int(ro.ARCHIVE_SUPERRES_GRID_SIZE),
        )
        self._sharp_timer = RepeatingTimer(self._on_sharp_timer, SHARP_WAIT_MS)

        # Satellite
        self.satellite_feed = ArchiveSatelliteFeed(session_date=self.archive_time)
        self._sat_mode = ""
        self._sat_band = "vis"
        self._sat_visible = False
        self._sat_opacity = 0.75
        self._sat_unavailable = self.satellite_feed.unavailable_reason
        self._sat_frames: OrderedDict[str, bytes] = OrderedDict()

        # Hazards + damage paths
        self.hazard_text = HazardText()
        self.hazard_feed = ArchiveHazardFeed(session_date=self.archive_time)
        self._hazard_spc_day = 1
        self._hazard_spc_mode = "outlook"
        self._hazard_watches = False
        self._hazard_mds = False
        self._hazard_nws = False
        self._hazard_cwa = False
        self._nws_active_phenoms: set[str] = set()
        self.damage_paths_feed = ArchiveDamagePathsFeed(session_date=self.archive_time)
        self._damage_state = "none"   # none / loading / shown

        # Surface ASOS replay
        self.surface_plots = RenderedPlots()
        self.asos_feed = ArchiveAsosFeed(session_date=self.archive_time)
        self.asos_session = ArchiveAsosSession(self.asos_feed)
        self._asos_drawn: dict[str, tuple] = {}
        self._asos_plots_visible = True
        self._asos_status = "ASOS: turn on, then drag a box on the map"
        self._surface_surface_obs = self.settings.sources_of("station_obs") if hasattr(self.settings, "sources_of") else ()

        # Sounding & provider soundings
        self.sounding_stations_geojson = build_stations_geojson()
        has_cp = hasattr(settings, "code_providers")
        prov_found = code_providers.first_hook(settings, "archive_sounding_fetcher") if has_cp else None
        prov_sound = prov_found[1] if prov_found is not None else None
        self.provider_sounding_label = ""
        if prov_sound is not None:
            self.provider_sounding_label = str(
                getattr(prov_sound, "label", "") or code_providers.label(prov_found[0])
            )
        self.archive_sounding = prov_sound if prov_sound is not None else ArchiveSoundingFeed()
        self.sounding_plots = SoundingPlots()
        self.sounding = SoundingSession(
            archive=True,
            provider_label=lambda: self.provider_sounding_label or "Provider",
        )
        self.sounding.attach_archive(self.archive_sounding)

        # Vehicles & recorded MQTT + 1-s obs
        self.live_vehicles = LiveVehicles(VehicleHistoryStore(), icon_for=self._vehicle_icon_for)
        self.vehicles = VehicleSession(
            self.live_vehicles,
            own_id="",
            archive=True,
            now=lambda: self.clock.current_time,
            hidden=self._vehicle_hidden_by_drawer,
        )
        self.hidden_vehicles: set[str] = set()
        self.vehicle_plots = RenderedPlots()
        self._vehicle_plot_tokens: dict[str, tuple[str, tuple[float, float]]] = {}
        self._vehicle_plots_visible = True
        self.mqtt_feed = ArchiveMQTTFeed(
            session_date=self.archive_time,
            renames=code_providers.team_vehicle_renames(settings) if has_cp else {},
        )
        self.vehicle_obs_feed: ArchiveVehicleObsFeed | None = None
        self._vehicle_obs_started = False
        self._vehicle_obs_loaded = False
        self._vehicle_obs_from_catalog = False
        self._shown_scans: dict[str, object] = {}

        # Provider archive drawers (e.g. NSSL)
        self.provider_drawers: list[SimpleNamespace] = []
        self._drawer_by_key: dict[str, SimpleNamespace] = {}
        self._init_provider_drawers()

        # Combined Doppler lidar + VAD wind profiles + instrument surface playback
        self.raw_lidar_feed = None
        self.lidar_session: LidarSession | None = None
        self._lidar_drawer_open = False
        self._lidar_images: OrderedDict[str, bytes] = OrderedDict()
        self._lidar_draw_on_map = False
        self._lidar_scan_index = 0
        self._lidar_stare_cache: dict[str, object] = {}
        self.wind_profiles_feed = None
        self._wind_sets: dict | None = None
        self._wind_selected_id: str | None = None
        self._wind_min_intensity: float | None = VAD_DEFAULT_INTENSITY
        self.surface_playback = None
        self._init_instruments_and_lidar()
        self.studio = StudioController(self)

        # Track & trails
        self.track = TrackSession(
            day=self._session_day,
            now=lambda: self.clock.current_time,
            radar_context=self._track_radar_context,
        )
        self._track_line = True
        self._track_points = True
        self._track_keep = False
        self.trails = TrailSession(
            now=lambda: self.clock.current_time,
            observations=self._trail_observations,
            motion=lambda: self.track.mean_motion(),
            track_points=lambda: list(self.track.points),
            asos=lambda: self.asos_session.trail_observations(),
            selected=lambda: list(self.vehicles.selected),
            hidden=self._vehicle_hidden_by_drawer,
        )

        # Base layers & map tools
        self.base_layers = BaseLayersSession()
        self.map_tools = MapToolsSession()

        # Case session
        self.case = CaseSession(
            session_day=self._session_day,
            ask=self._auto_ask_case,
            track=lambda: self.track,
            track_changed=lambda: self._on_track_changed(),
        )

        self._wire_all()

    def _track_radar_context(self) -> dict:
        return {
            "radar_site": self._radar_feed.station if self._radar_feed is not None else "",
            "product": self._radar_product,
            "product_label": L2_PRODUCTS.get(self._radar_product, {}).get("label", self._radar_product),
            "tilt_deg": getattr(self._current_radar_scan, "tilt_deg", None),
        }

    def _vehicle_icon_for(self, vid: str) -> str | None:
        arch = getattr(self.settings, "archive", None)
        if arch is not None and callable(getattr(arch, "vehicle_icon", None)):
            return arch.vehicle_icon(vid)
        return None

    def _session_day(self) -> date:
        if hasattr(self, "mqtt_feed") and getattr(self.mqtt_feed, "_loaded", False):
            # recorded track/day anchors to archive_time's UTC date unless pre-12Z
            pass
        return self.archive_time.date()

    @staticmethod
    def _auto_ask_case(_title: str, _text: str, default_yes: bool, _cancel: bool) -> bool:
        return bool(default_yes)

    # -- provider drawers & instruments initialization ------------------------

    def _init_provider_drawers(self) -> None:
        if not hasattr(self.settings, "code_providers"):
            self._last_notice = ""
            return
        for provider, drawer in code_providers.every_hook(
            self.settings, "archive_drawer", archive_time=self.archive_time
        ):
            key = f"provider:{provider.name}"
            entry = SimpleNamespace(
                key=key,
                name=provider.name,
                provider=provider,
                drawer=drawer,
                team=bool(getattr(drawer, "team", False)),
                tag=str(getattr(drawer, "tag", "") or code_providers.label(provider)),
                availability={k: None for k, *_ in getattr(drawer, "items", ())},
                uas_sets={},
            )
            session = ProviderDrawerSession(
                drawer,
                team=entry.team,
                tag=entry.tag,
                current_time=lambda: self.clock.current_time,
                shown=lambda: list(self.live_vehicles.vehicles),
                hidden=self._vehicle_hidden_by_drawer,
                message_now=lambda: self._last_notice,
                resend_team=self._resend_team_vehicles,
                make_guest=lambda d=drawer: self._build_guest(d),
                start_guest=lambda guest, e=entry: self._start_guest(e, guest),
            )
            entry.session = session
            self.provider_drawers.append(entry)
            self._drawer_by_key[key] = entry
        self._last_notice = ""

    def _init_instruments_and_lidar(self) -> None:
        has_cp = hasattr(self.settings, "code_providers")
        shared_lidar = [
            found for _p, found in code_providers.every_hook(
                self.settings, "archive_raw_lidar", archive_time=self.archive_time
            )
        ] if has_cp else []
        drawer_lidars = []
        for entry in self.provider_drawers:
            l = getattr(entry.drawer, "lidar", None)
            if l is not None:
                drawer_lidars.append(l)
        parts = shared_lidar + drawer_lidars
        self.raw_lidar_feed = combined.lidar(parts)
        if self.raw_lidar_feed is not None:
            self.lidar_session = LidarSession(
                self.raw_lidar_feed,
                span=self._lidar_session_span,
                drawer_open=lambda: self._lidar_drawer_open,
                has_guests=lambda: bool(self._guest_lidar_entries()),
                waiting=self._lidar_waiting,
                schedule=lambda ms, fn: call_later(ms / 1000.0, fn),
                current_time=lambda: self.clock.current_time,
                pick_scan=self._lidar_pick_scan,
                radar_site=self._lidar_radar_site,
                renderer=render_sweep,
            )

        shared_winds = [
            found for _p, found in code_providers.every_hook(
                self.settings, "archive_wind_profiles", archive_time=self.archive_time
            )
        ] if has_cp else []
        drawer_winds = [
            entry.drawer.wind_profiles for entry in self.provider_drawers
            if getattr(entry.drawer, "wind_profiles", None) is not None
        ]
        self._vad_available = bool(shared_winds)
        self.wind_profiles_feed = combined.wind_profiles(shared_winds + drawer_winds)

        surf = code_providers.first_result(self.settings, "archive_surface_playback") if has_cp else None
        if surf is None:
            surf = next(
                (entry.drawer.surface for entry in self.provider_drawers
                 if entry.team and getattr(entry.drawer, "surface", None) is not None),
                None,
            )
        self.surface_playback = surf

    def toolbar_meta(self) -> dict:
        """Metadata ``Shell.config`` uses for LIDAR & provider drawer buttons."""
        return {
            "lidar_button": self.raw_lidar_feed is not None,
            "provider_drawers": [
                {"key": e.key, "label": e.drawer.label, "tip": f"{e.drawer.label}'s archive data"}
                for e in self.provider_drawers
            ],
        }

    # -- hub helper -----------------------------------------------------------

    def _notice(self, text: str) -> None:
        self._last_notice = text or ""
        self.hub.status("status_message", self._last_notice)

    def _layer_status(self, name: str, level: str, text: str) -> None:
        self.hub.status("status_layer", {"name": name, "level": level, "text": text})

    def _layer_active(self, name: str, on: bool) -> None:
        self._layer_status(name, "ok" if on else "off", "On" if on else "")

    def _push_status(self) -> None:
        self.hub.status("archive_status", dict(self._status))

    def _push_loading(self) -> None:
        tasks = [{"name": k, "state": v} for k, v in self._loading.items()]
        done = all(v != "pending" for v in self._loading.values())
        self.hub.status("archive_loading", {
            "tasks": tasks,
            "pending": not done,
            "status": self._loading_status,
            "activities": [{"key": k, "text": v} for k, v in self._activities.items()],
        })

    def _set_task(self, name: str, state: str) -> None:
        was_pending = any(v == "pending" for v in self._loading.values())
        self._loading[name] = state
        if name == "radar" and state != "pending":
            self._loading_status = ""
        self._push_loading()
        now_done = all(v != "pending" for v in self._loading.values())
        if was_pending and now_done:
            # Radar delivers callbacks under its signal lock. A clock seek in
            # that callback would invert the clock-to-radar lock order.
            call_later(0, self._renudge_after_loading)

    def _renudge_after_loading(self) -> None:
        if not self._stopped:
            self.clock_session.renudge()

    # -- event wiring ---------------------------------------------------------

    def _wire_all(self) -> None:
        # Clock
        self.clock.time_changed.connect(self._on_clock_changed)
        self.clock.playing_changed.connect(self._on_playing_changed)
        self.clock.window_changed.connect(lambda _s, _e: self._push_clock_state())
        self.clock_session.precision.connect(lambda _on: self._push_clock_state())
        self.clock_session.scan_index.connect(lambda _t: self._push_clock_state())
        self.clock_session.window_fitted.connect(lambda _e, _m: self._push_clock_state())

        # Radar render session
        rs = self.radar_session
        rs.wait_sharp.connect(self._schedule_sharp)
        rs.cancel_sharp.connect(self._cancel_sharp)
        rs.frame.connect(self._on_radar_frame)
        rs.render_error.connect(self._on_radar_render_error)
        rs.sharp.connect(self._on_radar_sharp)

        # Satellite
        sat = self.satellite_feed
        sat.frame_ready.connect(self._on_satellite_frame)
        sat.meso_sectors_updated.connect(
            lambda secs: self.hub.publish("stormSetMesoSectors", [json.dumps(secs)], key="sat:meso")
        )
        sat.unavailable.connect(self._on_satellite_unavailable)
        sat.error.connect(self._on_satellite_error)

        # Hazards & damage paths
        for sig, fn in (
            (self.hazard_feed.spc_received, self._on_hazard_spc),
            (self.hazard_feed.nws_received, self._on_hazard_nws),
            (self.hazard_feed.watches_received, self._on_hazard_watches),
            (self.hazard_feed.spc_mds_received, self._on_hazard_mds),
        ):
            sig.connect(fn)
        self.damage_paths_feed.paths_ready.connect(self._on_damage_paths_ready)
        self.damage_paths_feed.error.connect(self._on_damage_paths_error)

        # Surface ASOS
        sf = self.asos_session
        sf.layer_active.connect(lambda on: self._layer_active("asos", on))
        sf.plots.connect(self._flush_asos_plots)
        sf.cleared.connect(self._clear_asos_plots)
        sf.trails.connect(lambda: self.trails.request())
        sf.status.connect(self._on_asos_status)
        sf.notice.connect(self._notice)
        sf.pill.connect(self._set_asos_pill)
        sf.success.connect(lambda: self._layer_status("surface", "ok", "ASOS"))
        sf.error.connect(lambda msg: self._layer_status("surface", "error", msg))
        sf.box.connect(self._on_asos_box)
        sf.asos_switch.connect(lambda on: self.hub.status("archive_asos", {"on": bool(on), "status": self._asos_status}))

        # Sounding
        snd = self.sounding
        snd.map_mode.connect(self._set_sounding_map_mode)
        snd.prompt.connect(lambda text, *_: self._notice(text))
        snd.notice.connect(self._notice)
        snd.loaded.connect(lambda sset, avail: self._push_sounding(sset, compare=False, available=avail))
        snd.compared.connect(lambda sset: self._push_sounding(sset, compare=True))
        vehicle = getattr(self.archive_sounding, "track_vehicle", None)
        if vehicle and hasattr(self.archive_sounding, "set_truck_position"):
            self.archive_sounding.set_truck_position(lambda when, v=vehicle: self._archive_position(v, when))
        if hasattr(self.archive_sounding, "uas_ready"):
            self.archive_sounding.uas_ready.connect(self._on_uas_ready)

        # Vehicles & MQTT
        v = self.vehicles
        v.vehicle_shown.connect(self._on_vehicle_shown)
        v.vehicle_hidden.connect(self._on_vehicle_hidden)
        v.follow.connect(lambda on: self.hub.publish("stormSetFollow", [on]))
        v.follow_move.connect(lambda lat, lon: self.hub.publish("stormFollowMove", [lat, lon]))
        v.scans_changed.connect(self._on_scans_changed)
        v.notice.connect(self._notice)

        mq = self.mqtt_feed
        mq.vehicle_position.connect(self._on_mqtt_vehicle_position)
        mq.vehicles_cleared.connect(self._on_vehicles_cleared)
        mq.annotation_received.connect(self._on_annotation_received)
        mq.annotation_deleted.connect(lambda aid, _at: self.hub.drop(f"ann:{aid}", "stormRemoveAnnotation", [aid]))
        mq.cone_received.connect(self._on_cone_received)
        mq.cone_deleted.connect(lambda cid: self.hub.drop(f"cone:{cid}", "stormRemoveStormCone", [cid]))
        mq.drawing_received.connect(self._on_drawing_received)
        mq.drawing_deleted.connect(lambda did: self.hub.drop(f"drw:{did}", "stormRemoveDrawing", [did]))
        mq.scan_sector_received.connect(self.vehicles.receive_scan)
        mq.scan_sectors_cleared.connect(lambda: self.vehicles.drop_scans())
        mq.loaded.connect(self._on_mqtt_loaded)
        mq.error.connect(lambda err: log.warning("Archive MQTT: %s", err))

        # Provider drawers
        for entry in self.provider_drawers:
            self._wire_provider_drawer(entry)

        # Lidar & winds & surface playback
        if self.lidar_session is not None and self.raw_lidar_feed is not None:
            ls = self.lidar_session
            lf = self.raw_lidar_feed
            ls.button.connect(lambda en, tip: self.hub.status("lidar_button", {"enabled": en, "tooltip": tip}))
            ls.status.connect(lambda txt: self.hub.status("lidar_state", self._lidar_state_payload(status=txt)))
            ls.message.connect(self._notice)
            ls.uncheck.connect(lambda: self.cmd_lidar("drawer", value=False))
            ls.activity_begin.connect(self._lidar_activity_begin)
            ls.activity_end.connect(self._lidar_activity_end)
            ls.markers.connect(self._push_lidar_markers)
            ls.location_details.connect(self._on_lidar_location_details)
            ls.clock_to.connect(self._lidar_clock_to)
            ls.open_scans.connect(lambda: self.hub.status("lidar_open_scans", self._lidar_scans_payload()))
            ls.image.connect(self._on_lidar_image)
            ls.stares.connect(lambda avail, tip: self.hub.status("lidar_stares_button", {"enabled": avail, "tooltip": tip}))
            ls.load_guests.connect(self._load_lidar_guests)
            lf.set_truck_track(self._lidar_truck_track)
            lf.assets_ready.connect(ls.assets_ready)
            lf.sites_ready.connect(ls.sites_ready)
            lf.file_ready.connect(ls.file_ready)
            lf.large_file.connect(ls.large_file)
            lf.instrument_loaded.connect(ls.instrument_loaded)
            lf.survey_done.connect(ls.survey_finished)
            lf.error.connect(ls.error)
            stares = getattr(lf, "stares", None)
            if stares is not None:
                stares.found.connect(ls.stares_found)
                stares.ready.connect(self._on_stare_ready)
                stares.failed.connect(self._on_stare_failed)
                if hasattr(stares, "progress"):
                    stares.progress.connect(self._on_stare_progress)

        if self.wind_profiles_feed is not None:
            self.wind_profiles_feed.sets_ready.connect(self._on_winds_ready)
            self.wind_profiles_feed.error.connect(lambda msg: self._notice(f"Lidar wind profiles unavailable: {msg}"))

        if self.surface_playback is not None:
            self.surface_playback.loaded.connect(self._on_surface_playback_loaded)
            self.surface_playback.error.connect(lambda msg: log.warning("Instrument surface obs unavailable: %s", msg))

        # Track & trails
        self.track.changed.connect(self._on_track_changed)
        self.track.selection.connect(lambda _pid: self._push_track_state())
        self.track.marker.connect(self._on_track_marker)
        self.track.notice.connect(self._notice)

        self.trails.built.connect(self._on_trails_built)
        self.trails.cleared.connect(self._on_trails_cleared)
        self.trails.status.connect(lambda txt: self.hub.status("trails_status", txt))
        self.trails.track_available.connect(lambda _on: self._push_trails_state())

        # Base layers & tools
        self.base_layers.nlcd_visible.connect(lambda on: self.hub.publish("stormSetNlcdVisible", [on], key="base:nlcd"))
        self.base_layers.nlcd_opacity.connect(lambda op: self.hub.publish("stormSetNlcdOpacity", [op], key="base:nlcd_opacity"))
        self.base_layers.basemap_visible.connect(lambda on: self.hub.publish("stormSetSatelliteBasemapVisible", [on], key="base:sat"))
        self.map_tools.mode.connect(lambda mode: self.hub.publish("stormMeasureActivate", [mode == "measure"]))
        self.map_tools.point.connect(lambda lat, lon: self.hub.publish("stormMeasureClick", [lat, lon]))
        self.map_tools.clear.connect(lambda: self.hub.publish("stormMeasureClear", []))
        self.map_tools.prompt.connect(self._notice)

        # Case package
        self.case.message.connect(self._notice)
        self.case.warn.connect(lambda title, text: self.hub.status("case_warning", {"title": title, "text": text}))
        self.case.restart.connect(self._on_case_restart)
        self.case.clock_to.connect(self._on_case_clock_to)
        self.case.radar.connect(self._restore_case_radar)

    # -- lifecycle ------------------------------------------------------------

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._push_status()
        self._push_loading()
        self._push_clock_state()
        self.track.open_session_track()
        self.hub.publish("stormSetRadarStations", [json.dumps(self.radar_sites)], key="radar:stations")
        self._push_overlay_sources()
        self.cmd_hazards("spc_mode", self._hazard_spc_mode)

        # Background loads
        self.mqtt_feed.load()
        self._start_vehicle_obs()
        self.hazard_feed.load_day_data()
        call_later(0.4, self._poll_hazard_loaded)
        if self._sat_unavailable:
            self._on_satellite_unavailable(self._sat_unavailable)

        for entry in self.provider_drawers:
            soundings = getattr(entry.drawer, "soundings", None)
            if soundings is not None:
                soundings.on_time_changed(self.clock.current_time)
            entry.drawer.check_availability()

        if self.raw_lidar_feed is not None:
            stares = getattr(self.raw_lidar_feed, "stares", None)
            if stares is not None:
                stares.fetch()
            self.raw_lidar_feed.fetch()

        if self.surface_playback is not None:
            self.surface_playback.load(self.archive_time)

        call_later(0.2, lambda: self.clock.set_time(self.archive_time) if self._started else None)
        if self._case_package_at_start is not None:
            p = self._case_package_at_start
            call_later(0.05, lambda: self.case.open_package(p, at_start=True) if self._started else None)

    def stop(self) -> None:
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
            self._started = False
            radar_feed, self._radar_feed = self._radar_feed, None
        self.studio.discard_mp4_exports()
        self._sharp_timer.stop()
        if self._case_export_timer is not None:
            self._case_export_timer.stop()
            self._case_export_timer = None
        if self._case_export is not None:
            self._case_export.cancel.set()
        package_sources.deactivate()
        self.clock.pause()
        self.radar_session.shutdown()
        if radar_feed is not None:
            radar_feed.shutdown()
        self.satellite_feed.shutdown()
        if self.raw_lidar_feed is not None:
            self.raw_lidar_feed.cancel()
            stares = getattr(self.raw_lidar_feed, "stares", None)
            if stares is not None:
                stares.cancel()
        self.damage_paths_feed.cancel()
        self.asos_feed.clear()
        self.trails.stop()

    def _poll_hazard_loaded(self) -> None:
        if self._stopped or not self._started:
            return
        if getattr(self.hazard_feed, "_watches_loaded", False):
            self._set_task("hazards", "done")
        else:
            call_later(0.5, self._poll_hazard_loaded)

    def _push_overlay_sources(self) -> None:
        overlays = self.settings.sources_of("overlay") if hasattr(self.settings, "sources_of") else ()
        for src in overlays:
            path = Path(src.url).expanduser() if src.url else None
            if path and path.is_file():
                try:
                    geojson = path.read_text(encoding="utf-8")
                    style = json.dumps({"color": src.color or "#9B8FFF"})
                    self.hub.publish("stormSetSourceOverlay", [src.id, geojson, style], key=f"overlay:{src.id}")
                    self.hub.status("source_toggle", {"id": src.id, "enabled": True},
                                    key=f"source_toggle:{src.id}")
                except OSError:
                    pass

    # -- clock & timeline -----------------------------------------------------

    def _on_clock_changed(self, when: datetime) -> None:
        self.mqtt_feed.on_time_changed(when)
        if self.vehicle_obs_feed is not None:
            self.vehicle_obs_feed.on_time_changed(when)
        self.hazard_feed.on_time_changed(when)
        self.satellite_feed.on_time_changed(when)
        self.archive_sounding.on_time_changed(when)
        self.asos_session.clock_changed(when)
        if self._radar_feed is not None:
            self._radar_feed.on_time_changed(when)
        for entry in self.provider_drawers:
            soundings = getattr(entry.drawer, "soundings", None)
            if soundings is not None:
                soundings.on_time_changed(when)
            if entry.session.guest is not None:
                entry.session.guest.mqtt.on_time_changed(when)
                entry.session.guest.dense.on_time_changed(when)
                entry.session.update_surface(when)
        if self.surface_playback is not None:
            self._update_surface_playback(when)
        if self.lidar_session is not None and self.lidar_session.scans:
            self.lidar_session.render_sweep()
        self.trails.request()
        self.hub.publish("stormSetTrackGeoJSON", [json.dumps(self.track.geojson())])
        self._push_clock_state()

    def _on_playing_changed(self, playing: bool) -> None:
        self.radar_session.playing_changed(playing)
        self._push_clock_state()

    def _push_clock_state(self) -> None:
        start, end = self.clock.window
        now = self.clock.current_time
        coverage = None
        if self.lidar_session is not None and self.lidar_session.location is not None:
            from core import lidar_scans
            spans = lidar_scans.periods(self.lidar_session.scans)
            coverage = {
                "spans": [[int(a.timestamp() * 1000), int(b.timestamp() * 1000)] for a, b in spans],
                "color": "#9B8FFF",
                "label": self.lidar_session.location_text(self.lidar_session.location, False),
            }
        self.hub.status("archive_clock", {
            "time": int(now.timestamp() * 1000),
            "iso": now.isoformat(),
            "span": [int(start.timestamp() * 1000), int(end.timestamp() * 1000)],
            "playing": self.clock.is_playing,
            "speedIndex": self.clock._speed_idx,
            "speeds": [f"{s}x" for s in SPEED_OPTIONS],
            "precise": self.clock_session.precise,
            "scans": [int(t.timestamp() * 1000) for t in self.clock_session.scan_times],
            "coverage": coverage,
            "zones": self.tz_specs,
        })

    # -- vehicles & dense obs -------------------------------------------------

    def _start_vehicle_obs(self) -> None:
        if self._vehicle_obs_started:
            return
        fetcher = ArchiveVehicleObsFeed(session_date=self.archive_time)
        if not fetcher.has_sources:
            self._status["obs"] = "OBS: MQTT fallback"
            self._push_status()
            return
        self._vehicle_obs_started = True
        self.vehicle_obs_feed = fetcher
        fetcher.observation_ready.connect(self._on_dense_vehicle_position)
        fetcher.load_finished.connect(self._on_vehicle_obs_loaded)
        fetcher.error.connect(lambda msg: log.warning("One-second archive unavailable: %s", msg))
        fetcher.vehicle_loaded.connect(self._on_vehicle_track_loaded)
        fetcher.load()

    def _on_mqtt_loaded(self) -> None:
        if self._stopped:
            return
        self._set_task("vehicle tracks", "done")
        if self.vehicle_obs_feed is not None:
            vehicles = self.mqtt_feed.vehicle_metadata()
            self._vehicle_obs_from_catalog = not vehicles
            self.vehicle_obs_feed.set_roster(vehicles)
        self._try_auto_select_radar_station()
        self._update_session_end()
        self.trails.request()

    def _on_vehicle_obs_loaded(self, vehicle_ids: set[str]) -> None:
        if self._stopped:
            return
        self._vehicle_obs_loaded = True
        self._update_session_end()
        self.trails.request()
        if self._radar_station_awaiting_dense:
            self._radar_station_awaiting_dense = False
            self._try_auto_select_radar_station()
        total = self.vehicle_obs_feed.roster_size if self.vehicle_obs_feed else 0
        if not vehicle_ids:
            self._status["obs"] = (
                "OBS: no data for this date" if self._vehicle_obs_from_catalog else "OBS: MQTT fallback"
            )
            self._status["obsActive"] = False
        else:
            self.clock_session.set_precision(True)
            src = "catalog" if self._vehicle_obs_from_catalog else "1-second"
            self._status["obs"] = (
                f"OBS: {src} ({len(vehicle_ids)})" if len(vehicle_ids) == total
                else f"OBS: {src} partial {len(vehicle_ids)}/{total}"
            )
            self._status["obsActive"] = True
            self.vehicle_obs_feed.on_time_changed(self.clock.current_time)
        self._push_status()

    def _update_session_end(self) -> None:
        if not getattr(self.mqtt_feed, "_loaded", False):
            return
        dense = self.vehicle_obs_feed
        self.clock_session.fit_window(
            self.mqtt_feed.activity_times(),
            dense.activity_times() if dense is not None and self._vehicle_obs_loaded else None,
            waiting_for_vehicle_obs=self._vehicle_obs_started and not self._vehicle_obs_loaded,
        )

    def _on_mqtt_vehicle_position(self, obs: Observation) -> None:
        dense = self.vehicle_obs_feed
        if dense is not None and dense.has_fresh_observation(obs.vehicle_id, self.clock.current_time):
            return
        self._ingest_vehicle_obs(obs)

    def _on_dense_vehicle_position(self, obs: Observation) -> None:
        if self.vehicle_obs_feed is not None and not self.vehicle_obs_feed.has_fresh_observation(
            obs.vehicle_id, self.clock.current_time
        ):
            return
        self._ingest_vehicle_obs(obs)

    def _ingest_vehicle_obs(self, obs: Observation) -> None:
        if self._vehicle_hidden_by_drawer(obs.vehicle_id):
            return
        self.vehicles.update(obs)
        self._push_vehicle_list()

    def _on_vehicles_cleared(self) -> None:
        for vid in list(self.live_vehicles.vehicles):
            self.hub.drop(f"veh:{vid}", "stormRemoveVehicle", [vid])
        for vid in list(self._vehicle_plot_tokens):
            drop_vehicle_plot(self.hub, self._vehicle_plot_tokens, vid)
        self.live_vehicles.vehicles.clear()
        self._push_vehicle_list()

    def _on_vehicle_shown(self, v, _history) -> None:
        if v.id in self.hidden_vehicles or self._vehicle_hidden_by_drawer(v.id):
            return
        obs = v.latest_obs
        color = AGE_COLORS[self.vehicles.age_tier(obs)]
        hover = v.id
        self.hub.publish("stormAddVehicle", [v.id, v.lat, v.lon, color, v.icon_type, hover, False],
                         key=f"veh:{v.id}")
        publish_vehicle_plot(self.hub, self.vehicle_plots, self._vehicle_plot_tokens, v)

    def _on_vehicle_hidden(self, vid: str) -> None:
        self.hub.drop(f"veh:{vid}", "stormRemoveVehicle", [vid])
        drop_vehicle_plot(self.hub, self._vehicle_plot_tokens, vid)

    def _on_scans_changed(self, scans: list) -> None:
        self._shown_scans = {s.vehicle_id: s for s in scans}
        self.hub.publish("stormSetScanSectors", [json.dumps(scan_sector_feature_collection(scans))],
                         key="scan_sectors")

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
                "speed": "",
                "scanActive": bool(scan and scan.active),
                "hidden": vid in self.hidden_vehicles,
                "following": following == vid,
                "selected": vid in self.vehicles.selected,
            })
        self.hub.status("vehicles_list", rows)

    def get_vehicle_history(self, vid: str) -> list:
        if self.vehicle_obs_feed is not None:
            hist = self.vehicle_obs_feed.observations_by_vehicle().get(vid)
            if hist:
                return list(hist)
        mqtt_hist = self.mqtt_feed.vehicle_histories().get(vid)
        if mqtt_hist:
            return list(mqtt_hist)
        return list(self.live_vehicles.history.get(vid) or ())

    # -- shared items recorded in MQTT archive --------------------------------

    def _on_annotation_received(self, ann) -> None:
        self.hub.publish("stormAddAnnotation", [ann.id, ann.lat, ann.lon, ann.type_key, ann.label],
                         key=f"ann:{ann.id}")
        self.hub.publish("stormSetAnnotationDraggable", [ann.id, False])

    def _on_cone_received(self, cone) -> None:
        self.hub.publish("stormAddStormCone", [cone.id, json.dumps(cone.build_geojson()), cone.lat, cone.lon],
                         key=f"cone:{cone.id}")
        self.hub.publish("stormSetStormConeDraggable", [cone.id, False])

    def _on_drawing_received(self, drw) -> None:
        self.hub.publish("stormAddDrawing", [drw.id, json.dumps(drw.to_dict())], key=f"drw:{drw.id}")
        self.hub.publish("stormSetDrawingDraggable", [drw.id, False])

    # -- archive radar --------------------------------------------------------

    def _nearest_nexrad(self, lat: float, lon: float) -> str | None:
        best_site, best_dist = None, float("inf")
        for info in self._radar_station_sites:
            sid = info.get("site_id", "")
            if sid in NOT_NEAREST_SITES or sid in ARCHIVE_UNAVAILABLE_STATIONS:
                continue
            d = haversine_km(lat, lon, info["lat"], info["lon"])
            if d < best_dist:
                best_dist = d
                best_site = sid
        return best_site

    def _on_vehicle_track_loaded(self, vid: str, lat: float, lon: float) -> None:
        if self._stopped or self._package_radar_station or self._radar_station_user_picked:
            return
        if self._radar_feed is not None and not self._radar_station_provisional:
            return
        self._radar_station_awaiting_dense = False
        self._finish_radar_selection([(vid, lat, lon)])

    def _try_auto_select_radar_station(self) -> None:
        if self._stopped:
            return
        if self._package_radar_station:
            self._apply_radar_station(None)
            return
        if self._radar_feed is not None and not self._radar_station_provisional:
            return
        positions = self.mqtt_feed.vehicle_positions_near(self.archive_time)
        if positions:
            self._finish_radar_selection(positions)
            return
        if self.vehicle_obs_feed is not None and not self._vehicle_obs_loaded:
            self._radar_station_awaiting_dense = True
            call_later(RADAR_WAIT_FOR_VEHICLES_S, self._radar_wait_timed_out)
            return
        if self.vehicle_obs_feed is not None:
            positions = self.vehicle_obs_feed.vehicle_positions_near(self.archive_time)
            if positions:
                self._finish_radar_selection(positions)
                return
        if self._radar_station_provisional:
            self._radar_station_provisional = False
            return
        self._apply_radar_station(self._nearest_nexrad(config.HOME_LAT, config.HOME_LON))

    def _radar_wait_timed_out(self) -> None:
        if self._stopped or not self._radar_station_awaiting_dense or self._radar_feed is not None:
            return
        self._radar_station_provisional = True
        self._apply_radar_station(self._nearest_nexrad(config.HOME_LAT, config.HOME_LON))

    def _finish_radar_selection(self, positions) -> None:
        _vid, lat, lon = positions[0]
        site = self._nearest_nexrad(lat, lon)
        if self._radar_station_provisional:
            self._radar_station_provisional = False
            if self._radar_station_user_picked or (self._radar_feed and self._radar_feed.station == site):
                return
        self._apply_radar_station(site)

    def _apply_radar_station(self, site: str | None) -> None:
        pkg = self._package_radar_station
        if pkg:
            self._package_radar_station = None
            site = pkg
        if not site:
            self._notice("Could not determine radar station — select one on the map")
            return
        self.archive_session.radar_station = site
        self._start_archive_radar(site)

    def _start_archive_radar(self, station: str) -> None:
        if runtime_flags.FLAGS.disable_radar:
            return
        with self._lock:
            if self._stopped:
                return
            self.radar_session.new_station()
            if self._radar_feed is not None:
                self._radar_feed.shutdown()
            feed = self._radar_feed = ArchiveRadarFeed(station=station, session_date=self.archive_time)
            feed.scan_ready.connect(self._on_archive_radar_scan)
            feed.index_loaded.connect(self._on_archive_radar_index)
            feed.loading_changed.connect(self._on_archive_radar_loading)
            feed.error.connect(self._on_archive_radar_error)
            feed.set_active(self._radar_on)
            feed.set_velocity_options(VelocityOptions(dealias=self._radar_dealias))
        self.clock_session.set_scan_times([])
        self._push_radar_state()
        if self._stopped:
            feed.shutdown()
            return
        feed.load_index()
        feed.on_time_changed(self.clock.current_time)

    def _on_archive_radar_index(self, iso_times: list[str]) -> None:
        self.clock_session.set_scan_times(iso_times)
        if self._loading["radar"] == "pending":
            self._loading_status = "Fetching first radar scan…"
            self._push_loading()

    def _on_archive_radar_loading(self, loading: bool) -> None:
        station = self._radar_feed.station if self._radar_feed else ""
        if loading:
            self._notice(f"Radar: loading {station}…")
            self._status["radar"] = f"Radar: loading {station}…"
            self._status["radarError"] = False
            self._push_status()
        elif self._last_notice.startswith("Radar: loading"):
            self._notice("")

    def _on_archive_radar_error(self, msg: str) -> None:
        self._status["radar"] = "Radar: error"
        self._status["radarError"] = True
        self._push_status()
        self._layer_status("radar", "error", msg)
        if self._loading["radar"] == "pending":
            self._set_task("radar", "error")

    def _on_archive_radar_scan(self, scan) -> None:
        if not self._radar_on:
            return
        self._current_radar_scan = scan
        if self._loading["radar"] == "pending":
            self._set_task("radar", "done")
        if hasattr(scan, "available_products"):
            self._radar_products_list = [
                {"code": f, "label": L2_PRODUCTS[f]["label"]}
                for f in scan.available_products
                if f in L2_PRODUCTS
            ]
            self._radar_product = scan.pyart_field
            self._radar_tilts_list = [round(float(t), 2) for t in getattr(scan, "available_tilts", ())]
            self._radar_tilt_idx = int(getattr(scan, "tilt_index", getattr(self._radar_feed, "_tilt_idx", 0)))
        if self._package_radar_view:
            view, self._package_radar_view = self._package_radar_view, None
            if view.get("product") and view["product"] != self._radar_product:
                self._radar_product = view["product"]
                if self._radar_feed:
                    self._radar_feed.set_product(self._radar_product)
            if view.get("tilt_index") is not None and view["tilt_index"] >= 0 and view["tilt_index"] != self._radar_tilt_idx:
                self._radar_tilt_idx = int(view["tilt_index"])
                if self._radar_feed:
                    self._radar_feed.set_tilt_index(self._radar_tilt_idx)
        self._push_radar_state()
        self.radar_session.scan_received(scan)

    def _schedule_sharp(self) -> None:
        self._sharp_timer.stop()
        self._sharp_timer.start()

    def _cancel_sharp(self) -> None:
        self._sharp_timer.stop()

    def _on_sharp_timer(self) -> None:
        self._sharp_timer.stop()   # one shot: RepeatingTimer would fire again
        if not self._stopped:
            self.radar_session.sharp_due()

    def _on_radar_frame(self, scan, gl, png, bounds) -> None:
        if not self._radar_on:
            return
        token = f"{scan.site}-{scan.pyart_field}-{self._radar_tilt_idx}-{int(scan.scan_time.timestamp())}-{uuid.uuid4().hex[:6]}"
        if gl is not None and not self._radar_gl_failed and not runtime_flags.FLAGS.lite_mode:
            with self._lock:
                self._gl_cache[token] = gl
                while len(self._gl_cache) > MAX_GL_SCANS:
                    self._gl_cache.popitem(last=False)
            self.hub.publish("stormHideRadarPNG", [])
            self.hub.publish("stormSetRadarGL", [gl["meta"], token], key="radar:frame")
        elif png is not None and bounds is not None:
            with self._lock:
                self._png_cache[token] = (png, list(bounds))
                while len(self._png_cache) > MAX_PNG_SCANS:
                    self._png_cache.popitem(last=False)
            self.hub.publish("stormHideRadarGL", [])
            self.hub.publish("stormSetRadarPNG", [f"/radar/png?t={token}", *bounds], key="radar:frame")
        self._layer_status("radar", "ok", scan.scan_time.strftime("%H:%MZ"))
        self._status["radar"] = f"Radar: {scan.pyart_field} {scan.tilt_deg:.1f}deg {scan.scan_time.strftime('%H:%MZ')}{_velocity_tag(scan)}"
        self._status["radarError"] = False
        self._push_status()
        self._push_radar_state()

    def _on_radar_sharp(self, png: bytes, bounds) -> None:
        if not self._radar_on:
            return
        token = f"sharp-{uuid.uuid4().hex[:8]}"
        with self._lock:
            self._png_cache[token] = (png, list(bounds))
            while len(self._png_cache) > MAX_PNG_SCANS:
                self._png_cache.popitem(last=False)
        self.hub.publish("stormHideRadarGL", [])
        self.hub.publish("stormSetRadarPNG", [f"/radar/png?t={token}", *bounds], key="radar:frame")

    def _on_radar_render_error(self, text: str) -> None:
        self._layer_status("radar", "error", f"render error: {text}")
        self._status["radar"] = "Radar: render error"
        self._status["radarError"] = True
        self._push_status()

    def _push_radar_state(self) -> None:
        scan = self._current_radar_scan
        self.hub.status("radar_state", {
            "archive": True,
            "enabled": self._radar_on,
            "site": self._radar_feed.station if self._radar_feed else (self.archive_session.radar_station or ""),
            "product": self._radar_product,
            "products": self._radar_products_list,
            "tiltIndex": self._radar_tilt_idx,
            "tilts": self._radar_tilts_list,
            "dealias": self._radar_dealias,
            "opacity": self._radar_opacity,
            "stations": self._radar_stations_visible,
            "gl": not (self._radar_gl_failed or runtime_flags.FLAGS.lite_mode),
            "scanTime": scan.scan_time.strftime("%H:%MZ") if scan else "",
            "scanIso": scan.scan_time.isoformat() if scan else "",
            "vadAvailable": self._vad_available,
        })

    # -- satellite ------------------------------------------------------------

    def _on_satellite_frame(self, frame) -> None:
        token = f"{frame.mode}-{frame.band}-{frame.frame_id}"
        with self._lock:
            self._sat_frames[token] = frame.png
            while len(self._sat_frames) > MAX_SAT_FRAMES:
                self._sat_frames.popitem(last=False)
        w, s, e, n = frame.bbox
        self.hub.publish(
            "stormSetSatelliteFrame",
            [f"/satellite/frame.png?t={token}", w, s, e, n],
            key="sat:frame",
        )
        band = "IR" if getattr(frame, "band", "vis") == "ir" else "VIS"
        self._layer_status("satellite", "ok", frame.timestamp.strftime("%H:%MZ"))
        self._status["satellite"] = f"Sat: AWS {frame.mode.upper()} {band} {frame.time_str}"
        self._status["satError"] = False
        self._push_status()
        if self._sat_visible:
            self.hub.publish("stormSetSatelliteVisible", [True], key="sat:vis")
        self._push_sat_state()

    def _on_satellite_unavailable(self, reason: str) -> None:
        self._sat_unavailable = reason
        self._layer_status("satellite", "off", "Unavailable")
        self.hub.publish("stormClearSatelliteFrame", [], key="sat:frame")
        self.hub.publish("stormSetSatelliteVisible", [False], key="sat:vis")
        self._status["satellite"] = "Sat: none"
        self._status["satError"] = False
        self._push_status()
        self._push_sat_state()

    def _on_satellite_error(self, msg: str) -> None:
        self._layer_status("satellite", "error", msg)
        self._status["satellite"] = "Sat: error"
        self._status["satError"] = True
        self._push_status()

    def _push_sat_state(self) -> None:
        self.hub.status("sat_state", {
            "archive": True,
            "mode": self._sat_mode,
            "band": self._sat_band,
            "visible": self._sat_visible,
            "opacity": self._sat_opacity,
            "unavailable": self._sat_unavailable,
        })

    # -- hazards & damage paths ----------------------------------------------

    def _on_hazard_spc(self, *geojson) -> None:
        self._layer_status("hazards", "ok", "SPC")
        tagged = self.hazard_text.tag("spc", list(geojson), self._hazard_spc_day)
        self.hub.publish("stormSetSpcGeoJSON", tagged, key="haz:spc")

    def _on_hazard_nws(self, geojson: str) -> None:
        self._layer_status("hazards", "ok", "NWS")
        try:
            feats = json.loads(geojson).get("features") or []
            self._nws_active_phenoms = {
                str((f.get("properties") or {}).get("phenom") or "").upper()
                for f in feats
                if (f.get("properties") or {}).get("phenom")
            }
        except Exception:
            pass
        self.hub.publish("stormSetNwsWarningsGeoJSON", self.hazard_text.tag("nws", [geojson]), key="haz:nws")
        self._push_hazards_state()

    def _on_hazard_watches(self, geojson: str) -> None:
        self._layer_status("hazards", "ok", "Watches")
        self.hub.publish("stormSetSpcWatchesGeoJSON", self.hazard_text.tag("watches", [geojson]), key="haz:watches")

    def _on_hazard_mds(self, geojson: str) -> None:
        self._layer_status("hazards", "ok", "MDs")
        self.hub.publish("stormSetSpcMdsGeoJSON", self.hazard_text.tag("mds", [geojson]), key="haz:mds")

    def _on_damage_paths_ready(self, fc: dict) -> None:
        if self._damage_state != "loading":
            return
        features = fc.get("features") or []
        if not features:
            self._damage_state = "none"
            self._notice(f"Damage paths: none in this box on {self.archive_time:%Y-%m-%d}")
            self.hub.status("damage_paths_state", {"on": False, "state": "none"})
            self._layer_active("damage_paths", False)
            return
        self._damage_state = "shown"
        src = (features[0].get("properties") or {}).get("damage_source", "")
        n = len(features)
        self._notice(f"Damage paths: {n} path{'s' if n != 1 else ''} ({src})")
        self.hub.publish("stormSetDamagePaths", [json.dumps(fc)], key="haz:damage")
        self.hub.status("damage_paths_state", {"on": True, "state": "shown", "count": n, "source": src})
        self._layer_active("damage_paths", True)

    def _on_damage_paths_error(self, msg: str) -> None:
        if self._damage_state != "loading":
            return
        self._damage_state = "none"
        self._notice(msg)
        self.hub.status("damage_paths_state", {"on": False, "state": "none"})
        self._layer_active("damage_paths", False)

    # -- surface ASOS ---------------------------------------------------------

    def _on_asos_box(self, active: bool) -> None:
        if active:
            self._enter_click_mode("asos_bbox")
            self.hub.publish("stormSetAsosBoxMode", [True])
            self._notice(ASOS_BOX_PROMPT)
        else:
            if self._click_mode == "asos_bbox":
                self._click_mode = ""
            self.hub.publish("stormSetAsosBoxMode", [False])

    def _on_asos_status(self, text: str) -> None:
        self._asos_status = text
        self._notice(text)
        self.hub.status("archive_asos", {"on": self.asos_session.asos_on, "status": text})

    def _set_asos_pill(self, text: str) -> None:
        self._asos_status = text
        self.hub.status("archive_asos", {"on": self.asos_session.asos_on, "status": text})

    def _clear_asos_plots(self) -> None:
        if self._asos_drawn:
            self.hub.publish("stormRemoveSurfaceStationPlotBatch", [list(self._asos_drawn)])
        self._asos_drawn = {}

    def _flush_asos_plots(self) -> None:
        latest = self.asos_session.latest()
        gone = [pid for pid in self._asos_drawn if pid not in latest]
        if gone:
            for pid in gone:
                del self._asos_drawn[pid]
            self.hub.publish("stormRemoveSurfaceStationPlotBatch", [gone])
        if not latest:
            return
        now = self.clock.current_time
        batch = []
        for pid, (name, obs) in latest.items():
            fp = _surface_obs_fingerprint(obs, pid, reference_time=now)
            if self._asos_drawn.get(pid) != fp:
                self._asos_drawn[pid] = fp
                token = self.surface_plots.add(fp[0], fp[3])
                batch.append({"id": pid, "lat": obs.lat, "lon": obs.lon, "name": name, "token": token})
        if batch:
            self.hub.publish("stormAddSurfaceStationPlotBatch", [batch])

    # -- provider drawers, instruments & VAD ----------------------------------

    def _wire_provider_drawer(self, entry: SimpleNamespace) -> None:
        drawer = entry.drawer
        sess = entry.session
        sess.vehicle.connect(self._ingest_vehicle_obs)
        sess.hide_vehicle.connect(self._hide_vehicle)
        sess.drop_scans.connect(lambda tag: self.vehicles.drop_scans(tag))
        sess.scan.connect(self.vehicles.receive_scan)
        sess.message.connect(self._notice)
        sess.trails.connect(lambda: self.trails.request())
        if hasattr(drawer, "availability_ready"):
            drawer.availability_ready.connect(lambda found, e=entry: self._on_drawer_availability(e, found))
        soundings = getattr(drawer, "soundings", None)
        if soundings is not None:
            soundings.sounding_ready.connect(self.sounding.receive)
            soundings.fetch_error.connect(self.sounding.report_error)
            if hasattr(soundings, "uas_ready"):
                soundings.uas_ready.connect(lambda sets, e=entry: self._on_drawer_uas_ready(e, sets))
            vehicle = getattr(soundings, "track_vehicle", None)
            if vehicle and hasattr(soundings, "set_truck_position"):
                soundings.set_truck_position(lambda when, v=vehicle: self._archive_position(v, when))

    def _on_drawer_availability(self, entry: SimpleNamespace, found: dict) -> None:
        entry.availability.update({k: v for k, v in found.items() if k != "lidar"})
        self.hub.status("provider_drawer_state", self._provider_drawer_payload(entry))

    def _on_drawer_uas_ready(self, entry: SimpleNamespace, sets: dict) -> None:
        entry.uas_sets = dict(sets or {})
        self.hub.status("provider_drawer_state", self._provider_drawer_payload(entry))

    def _provider_drawer_payload(self, entry: SimpleNamespace) -> dict:
        avail = dict(entry.availability)
        if "lidar" in avail and self.lidar_session is not None:
            avail["lidar"] = self.lidar_session.button_enabled
        return {
            "key": entry.key,
            "label": entry.drawer.label,
            "vehiclesOn": entry.session.vehicles_on,
            "availability": avail,
            "uasSites": [{"id": k, "label": getattr(v, "label", k) or k} for k, v in sorted(entry.uas_sets.items())],
        }

    def _hide_vehicle(self, vid: str) -> None:
        self.live_vehicles.vehicles.pop(vid, None)
        self.hub.drop(f"veh:{vid}", "stormRemoveVehicle", [vid])
        drop_vehicle_plot(self.hub, self._vehicle_plot_tokens, vid)
        self._push_vehicle_list()

    def _vehicle_hidden_by_drawer(self, vid: str) -> bool:
        return any(e.session.hides(vid) for e in self.provider_drawers)

    def _resend_team_vehicles(self, when: datetime) -> None:
        self.mqtt_feed.resend(when)
        if self.vehicle_obs_feed is not None:
            self.vehicle_obs_feed.resend(when)
        if self.surface_playback is not None:
            self._update_surface_playback(when)

    def _build_guest(self, drawer):
        return SimpleNamespace(
            mqtt=ArchiveMQTTFeed(self.archive_time, sources=list(drawer.history_sources),
                                 renames=getattr(drawer, "vehicle_renames", None)),
            dense=ArchiveVehicleObsFeed(self.archive_time, sources=list(drawer.vehicle_obs_sources)),
            surface=getattr(drawer, "surface", None),
            shown={},
            tracks_loaded=False,
        )

    def _start_guest(self, entry: SimpleNamespace, guest) -> None:
        sess = entry.session
        guest.mqtt.vehicle_position.connect(sess.on_position)
        guest.mqtt.vehicles_cleared.connect(sess.clear_vehicles)
        guest.mqtt.scan_sector_received.connect(sess.on_scan_sector)
        guest.mqtt.loaded.connect(lambda: guest.dense.load(guest.mqtt.vehicle_metadata()))
        guest.dense.observation_ready.connect(sess.on_dense_position)
        guest.dense.load_finished.connect(sess.tracks_loaded)
        guest.mqtt.on_time_changed(self.clock.current_time)
        guest.mqtt.load()
        if guest.surface is not None:
            guest.surface.loaded.connect(sess.surface_loaded)
            guest.surface.load(self.archive_time)

    def _guest_track(self, vid: str) -> list:
        for entry in self.provider_drawers:
            t = entry.session.guest_track(vid)
            if t:
                return t
        return []

    def _on_surface_playback_loaded(self, rows) -> None:
        if self.surface_playback is not None:
            self.surface_playback.install(rows)
            self._update_surface_playback(self.clock.current_time)
            self.trails.request()

    def _update_surface_playback(self, when: datetime) -> None:
        surf = self.surface_playback
        if surf is None:
            return
        for key in getattr(surf, "rows", ()):
            obs = surf.at(key, when)
            if obs is None:
                self._hide_vehicle(key)
                continue
            v = self.live_vehicles.vehicles.get(key)
            if v is None or v.latest_obs is not obs:
                self._ingest_vehicle_obs(obs)

    def _archive_position(self, vid: str, when: datetime):
        tracks = []
        if self.vehicle_obs_feed is not None:
            tracks.append(self.vehicle_obs_feed.observations_by_vehicle().get(vid, []))
        tracks.append(self.mqtt_feed.vehicle_histories().get(vid, []))
        tracks.append(self._guest_track(vid))
        for track in tracks:
            fix = nearest_fix(track, when) if track else None
            if fix is not None:
                return fix.lat, fix.lon, fix.timestamp
        return None

    # -- sounding serialization & UAS ----------------------------------------

    def _on_uas_ready(self, sets: dict) -> None:
        self._uas_sets = dict(sets or {})
        self.hub.status("sounding_uas_sites", [
            {"id": k, "label": getattr(v, "label", k) or k} for k, v in sorted(self._uas_sets.items())
        ])

    def _push_sounding(self, sset, compare: bool, available=None) -> None:
        payload = self.sounding_plots.add(sset, compare=compare)
        self.hub.status("sounding_data", payload)

    # -- Doppler lidar (scans & stares) --------------------------------------

    def _guest_lidar_entries(self) -> list:
        if self.raw_lidar_feed is None:
            return []
        parts = getattr(self.raw_lidar_feed, "parts", [self.raw_lidar_feed])
        return [e for e in self.provider_drawers if not e.team and getattr(e.drawer, "lidar", None) in parts]

    def _load_lidar_guests(self) -> None:
        for e in self._guest_lidar_entries():
            e.session.load_guest()

    def _lidar_waiting(self) -> bool:
        startup = any(v == "pending" for v in self._loading.values())
        tracks = self._vehicle_obs_started and not self._vehicle_obs_loaded
        tracks = tracks or any(
            e.session.guest is not None and not e.session.guest.tracks_loaded
            for e in self._guest_lidar_entries()
        )
        return bool(startup or tracks)

    def _lidar_session_span(self):
        start, end = self.clock.window
        return max(start, session_bounds(self.archive_time)[0] + activity_from()), end

    def _lidar_pick_scan(self, scans):
        from core.lidar_scans import scan_at
        if self._lidar_draw_on_map and scans and 0 <= self._lidar_scan_index < len(scans):
            return scans[self._lidar_scan_index]
        return scan_at(scans, self.clock.current_time)

    def _lidar_radar_site(self):
        st = self._radar_feed.station if self._radar_feed else self.archive_session.radar_station
        return next((s for s in self.radar_sites if s.get("site_id") == st), None)

    def _lidar_truck_track(self, vehicle=None):
        vehicle = vehicle or getattr(self.raw_lidar_feed, "track_vehicle", None)
        if not vehicle:
            return []
        if self.vehicle_obs_feed is not None:
            t = self.vehicle_obs_feed.observations_by_vehicle().get(vehicle, [])
            if t:
                return list(t)
        t = self.mqtt_feed.vehicle_histories().get(vehicle, [])
        if t:
            return list(t)
        return list(self._guest_track(vehicle))

    def _lidar_clock_to(self, when: datetime) -> None:
        self.clock.pause()
        self.clock.set_time(when)

    def _lidar_activity_begin(self, key: str, text: str) -> None:
        self._activities[key] = text
        self._push_loading()

    def _lidar_activity_end(self, key: str) -> None:
        if key in self._activities:
            del self._activities[key]
            self._push_loading()

    def _push_lidar_markers(self, locations: list[dict]) -> None:
        features = [{
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [loc["lon"], loc["lat"]]},
            "properties": {
                "key": loc["key"], "label": loc.get("label", ""),
                "hover": loc.get("hover", ""), "selected": bool(loc.get("selected")),
            },
        } for loc in locations]
        self.hub.publish(
            "stormSetLidarLocations",
            [json.dumps({"type": "FeatureCollection", "features": features})],
            key="lidar:locations",
        )

    def _on_lidar_location_details(self, spec) -> None:
        if spec is None:
            self.hub.status("lidar_state", self._lidar_state_payload(status="Pick a lidar on the map"))
        else:
            self.hub.status("lidar_state", self._lidar_state_payload(
                place=spec["place"], details=spec["details"], notice=spec["notice"],
            ))
        self._push_clock_state()

    def _on_lidar_image(self, result: dict | None) -> None:
        if result is None:
            self.hub.publish("stormClearLidarImage", [], key="lidar:image")
            self._layer_active("lidar", False)
            return
        token = f"lidar-{uuid.uuid4().hex[:8]}"
        with self._lock:
            self._lidar_images[token] = result["png"]
            while len(self._lidar_images) > MAX_LIDAR_IMAGES:
                self._lidar_images.popitem(last=False)
        west, south, east, north = result["bounds"]
        self.hub.publish("stormSetLidarImage", [f"/lidar/image.png?t={token}", west, south, east, north],
                         key="lidar:image")
        self._layer_active("lidar", True)

    def _lidar_state_payload(self, *, status: str | None = None, place: str = "",
                             details: str = "", notice=None) -> dict:
        ls = self.lidar_session
        loc = ls.location if ls else None
        return {
            "enabled": bool(ls and ls.button_enabled),
            "status": status if status is not None else (place or "Pick a lidar on the map"),
            "hasLocation": loc is not None,
            "place": place or (ls.place(loc) if ls and loc else ""),
            "details": details,
            "headingWarning": bool(notice),
            "drawOnMap": self._lidar_draw_on_map,
            "field": ls.field if ls else "velocity",
            "minIntensity": ls.min_intensity if ls else None,
            "vadAvailable": self.wind_profiles_feed is not None,
        }

    def _lidar_scans_payload(self) -> dict:
        ls = self.lidar_session
        if ls is None or ls.location is None:
            return {"open": False}
        loc = ls.location
        scans = list(loc.scans)
        if scans:
            now = self.clock.current_time
            best = next((i for i, s in enumerate(scans) if s.start <= now <= s.end), None)
            if best is None:
                best = max((i for i, s in enumerate(scans) if s.start <= now), default=0)
            self._lidar_scan_index = best
        return {
            "open": True,
            "place": ls.place(loc),
            "heading": ls.heading_text(loc),
            "field": ls.field,
            "minIntensity": ls.min_intensity,
            "drawOnMap": ls.draw_on_map,
            "index": self._lidar_scan_index,
            "scans": [{"index": i, "label": s.describe(), "start": s.start.isoformat()} for i, s in enumerate(scans)],
        }

    def _lidar_sweep_payload(self, idx: int, field: str, min_intensity: float | None) -> dict | None:
        ls = self.lidar_session
        if ls is None or ls.location is None or not ls.scans:
            return None
        idx = max(0, min(len(ls.scans) - 1, idx))
        scan = ls.scans[idx]
        rays = scan.source
        fields = [f for f in ("velocity", "intensity", "backscatter", "spectral_width") if f in rays.fields]
        if not fields:
            fields = list(rays.fields.keys())
        if not fields or not len(scan.indices):
            return None
        use_field = field if field in rays.fields else fields[0]
        arr_idx = np.asarray(scan.indices, dtype=int)
        ranges = np.asarray(rays.distance_m, dtype=np.float32)
        if ranges.ndim > 1:
            ranges = ranges[arr_idx]
        az = np.asarray(rays.azimuth_deg, dtype=np.float32)[arr_idx]
        el = np.asarray(rays.elevation_deg, dtype=np.float32)[arr_idx]
        data = np.ma.asarray(rays.fields[use_field]["data"], dtype=np.float32)[arr_idx].filled(np.nan)
        intensity = None
        if "intensity" in rays.fields:
            intensity = np.ma.asarray(rays.fields["intensity"]["data"], dtype=np.float32)[arr_idx].filled(np.nan)
            if min_intensity is not None:
                data = np.where(intensity >= float(min_intensity) - 1e-6, data, np.nan)
        lat = np.asarray(rays.latitude, dtype=float)[arr_idx]
        lon = np.asarray(rays.longitude, dtype=float)[arr_idx]
        dx_km = dy_km = np.zeros(len(lat))
        if np.isfinite(lat).all() and np.isfinite(lon).all():
            dy_km = (lat - lat[0]) * 111.32
            dx_km = (lon - lon[0]) * 111.32 * math.cos(math.radians(lat[0]))
        finite = data[np.isfinite(data)]
        if "vel" in use_field.lower():
            vmin, vmax = -30.0, 30.0
        elif finite.size:
            vmin, vmax = (round(float(value), 3) for value in np.percentile(finite, [2, 98]))
            if vmax <= vmin:
                vmax = vmin + 1.0
        else:
            vmin, vmax = 0.0, 1.0
        def encoded(values):
            return base64.b64encode(np.asarray(values, dtype="<f4").tobytes()).decode("ascii")

        return {
            "index": idx,
            "describe": scan.describe(),
            "field": use_field,
            "fields": fields,
            "units": str(rays.fields[use_field].get("units", "")),
            "vmin": round(vmin, 3),
            "vmax": round(vmax, 3),
            "nRays": int(data.shape[0]),
            "nGates": int(data.shape[1]),
            "rangeB64": encoded(ranges),
            "rangePerRay": ranges.ndim == 2,
            "azB64": encoded(az),
            "elB64": encoded(el),
            "latB64": encoded(lat),
            "lonB64": encoded(lon),
            "dxB64": encoded(dx_km),
            "dyB64": encoded(dy_km),
            "valB64": encoded(np.where(np.isfinite(data), data, np.nan)),
            "intensityB64": encoded(intensity) if intensity is not None else "",
        }

    def _on_stare_ready(self, instrument: str, stare) -> None:
        self._lidar_stare_cache[instrument] = stare
        self.hub.status("stare_ready", {"instrument": instrument, "status": "ready"})

    def _on_stare_progress(self, instrument: str, text: str) -> None:
        self.hub.status("stare_ready", {"instrument": instrument, "status": "loading", "text": text})

    def _on_stare_failed(self, instrument: str, reason: str) -> None:
        self.hub.status("stare_ready", {"instrument": instrument, "status": "failed", "text": reason})

    def _stare_data_payload(self, instrument: str, field: str, min_intensity: float | None,
                            t0: float | None = None, t1: float | None = None) -> dict | None:
        stare = self._lidar_stare_cache.get(instrument)
        if stare is None:
            return None
        fields = [f for f in ("velocity", "intensity", "backscatter") if f in stare.fields]
        if not fields:
            fields = list(stare.fields.keys())
        use_field = field if field in stare.fields else fields[0]
        span0, span1 = (t.timestamp() for t in self._lidar_session_span())
        lo = span0 if t0 is None else max(span0, float(t0))
        hi = span1 if t1 is None else min(span1, float(t1))
        if hi <= lo:
            lo, hi = span0, span1
        steps = np.diff(stare.time_epoch)
        steps = steps[steps > 0]
        spacing = float(np.median(steps)) if steps.size else 1.0
        width = max(spacing, (hi - lo) / STARE_MAX_COLUMNS)
        n_cols = max(1, int(math.ceil((hi - lo) / width)))
        edges = lo + width * np.arange(n_cols + 1)
        rays = np.flatnonzero((stare.time_epoch >= lo) & (stare.time_epoch < edges[-1]))
        sums = np.zeros((n_cols, stare.height_m.size), dtype=np.float64)
        counts = np.zeros_like(sums)
        for chunk in (np.array_split(rays, max(1, rays.size // STARE_CHUNK_RAYS)) if rays.size else ()):
            arr = np.asarray(stare.fields[use_field]["data"][chunk], dtype=np.float32)
            valid = np.isfinite(arr)
            if min_intensity is not None and "intensity" in stare.fields:
                inten = np.asarray(stare.fields["intensity"]["data"][chunk], dtype=np.float32)
                valid &= inten >= float(min_intensity) - 1e-6
            col = np.minimum(((stare.time_epoch[chunk] - lo) // width).astype(int), n_cols - 1)
            np.add.at(sums, col, np.where(valid, arr, 0.0))
            np.add.at(counts, col, valid.astype(float))
        with np.errstate(invalid="ignore", divide="ignore"):
            means = np.where(counts > 0, sums / counts, np.nan).astype(np.float32)
        finite = means[np.isfinite(means)]
        if use_field == "velocity":
            vmax = max(float(np.percentile(np.abs(finite), 98)), 2.0) if finite.size else 6.0
            vmin, vmax = -vmax, vmax
        else:
            vmin, vmax = (float(np.percentile(finite, 2)), float(np.percentile(finite, 98))) if finite.size else (0.0, 2.0)
        cbh = getattr(stare, "cloud_base_m", None)
        if cbh is not None and len(rays):
            sub_t = np.asarray(stare.time_epoch[rays], dtype=np.float64)
            sub_c = np.asarray(cbh[rays], dtype=np.float32)
            step = max(1, len(sub_t) // 1000)
            cbh_pts = [{"t": float(t), "h": float(h)} for t, h in zip(sub_t[::step], sub_c[::step]) if math.isfinite(h)]
        else:
            cbh_pts = []
        return {
            "instrument": instrument,
            "field": use_field,
            "fields": fields,
            "units": str(stare.fields[use_field].get("units", "")),
            "span": [span0, span1],
            "view": [lo, hi],
            "t0": lo,
            "width": width,
            "nCols": n_cols,
            "nGates": int(stare.height_m.size),
            "heightsB64": base64.b64encode(np.asarray(stare.height_m, dtype=np.float32).tobytes()).decode("ascii"),
            "meansB64": base64.b64encode(means.tobytes()).decode("ascii"),
            "cloudBase": cbh_pts,
            "vmin": round(vmin, 3),
            "vmax": round(vmax, 3),
        }

    # -- VAD wind profiles ----------------------------------------------------

    def _on_winds_ready(self, sets: dict) -> None:
        self._wind_sets = dict(sets or {})
        if not self._wind_sets:
            self._notice("Lidar wind profiles: none for this date")
            self.hub.status("vad_data", {"empty": True})
            return
        if self._wind_selected_id not in self._wind_sets:
            self._wind_selected_id = sorted(self._wind_sets)[0]
        self._push_vad_data()

    def _push_vad_data(self) -> None:
        if not self._wind_sets or not self._wind_selected_id:
            return
        raw_set = self._wind_sets[self._wind_selected_id]
        filtered = raw_set.above(self._wind_min_intensity) if raw_set.has_intensity else raw_set
        name_fn = self.wind_profiles_feed.source_name
        bound_kt = filtered.hodograph_bound_kt() if len(filtered) else 60.0
        now_ts = self.clock.current_time.timestamp()
        profiles = []
        best_idx = 0
        best_diff = float("inf")
        for i, p in enumerate(filtered.profiles):
            ts = p.timestamp.timestamp()
            if abs(ts - now_ts) < best_diff:
                best_diff = abs(ts - now_ts)
                best_idx = i
            par = calculate_vad_parameters(p)
            profiles.append({
                "time": p.timestamp.isoformat(),
                "ts": ts,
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
        grid = time_height_grid(filtered) if len(filtered) else None
        th = None
        if grid is not None:
            edges, col = grid.column_edges()
            spd = grid.speed_kt
            th = {
                "heightsM": [round(float(x), 1) for x in grid.heights_m],
                "edges": [float(x) for x in edges],
                "columns": [int(x) for x in col],
                "uKt": [[_num(x) for x in row] for row in grid.u_kt],
                "vKt": [[_num(x) for x in row] for row in grid.v_kt],
                "spdKt": [[_num(x) for x in row] for row in spd],
            }
        self.hub.status("vad_data", {
            "selected": self._wind_selected_id,
            "sources": [{"id": pid, "label": f"{name_fn(pid)} ({len(self._wind_sets[pid])})"}
                        for pid in sorted(self._wind_sets)],
            "title": name_fn(self._wind_selected_id),
            "hasIntensity": raw_set.has_intensity,
            "minIntensity": self._wind_min_intensity,
            "boundKt": bound_kt,
            "activeIndex": best_idx,
            "profiles": profiles,
            "timeHeight": th,
        })

    # -- storm track & trails -------------------------------------------------

    def _on_track_changed(self) -> None:
        fc = self.track.geojson()
        self.hub.publish("stormSetTrackGeoJSON", [json.dumps(fc)], key="track:geojson")
        self._apply_track_visibility()
        self.trails.track_changed(self.track.mean_motion())
        self._push_track_state()

    def _on_track_marker(self, marker) -> None:
        self.hub.publish("stormSetTrackMarker", [json.dumps(marker) if marker else None], key="track:marker")
        self._push_track_state()

    def _apply_track_visibility(self) -> None:
        shown = self._track_keep or self.track.editing
        line = shown and self._track_line
        pts = shown and (self._track_points or self.track.editing)
        self.hub.publish("stormSetTrackLayersVisible", [bool(line), bool(pts)], key="track:vis")

    def _track_state_payload(self) -> dict:
        pts = list(self.track.points)
        rows = [
            {
                "point_id": p.point_id,
                "time": p.time.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                "lat": f"{p.lat:.5f}",
                "lon": f"{p.lon:.5f}",
            }
            for p in pts
        ]
        motion = self.track.mean_motion()
        marker = self.track.marker_pos
        return {
            "editing": self.track.editing,
            "line": self._track_line,
            "points": self._track_points,
            "keep": self._track_keep,
            "selectedId": self.track.selected_id,
            "marker": marker,
            "count": len(pts),
            "canUndo": self.track.track.can_undo(),
            "canRedo": self.track.track.can_redo(),
            "meanMotion": {
                "heading": round(float(motion.direction_from_deg), 1),
                "speed_kts": round(float(motion.speed_kt), 1),
            } if motion else None,
            "rows": rows,
        }

    def _push_track_state(self) -> None:
        self.hub.status("track_state", self._track_state_payload())

    def _trail_observations(self) -> dict:
        dense = self.vehicle_obs_feed
        surf = self.surface_playback
        return merge_observations(
            dense.observations_by_vehicle() if dense is not None else {},
            getattr(surf, "rows", None) or {},
            self.mqtt_feed.vehicle_histories(),
        )

    def _on_trails_built(self, geojson, stops, units_label: str, label: str) -> None:
        self.hub.publish(
            "stormSetTrails",
            [json.dumps(geojson), list(stops), units_label, label],
            key="trails:geojson",
        )
        self.hub.status("trails_scale", {"stops": list(stops), "units": units_label, "label": label})

    def _on_trails_cleared(self) -> None:
        self.hub.publish("stormSetTrails", ["", [], "", ""], key="trails:geojson")
        self.hub.status("trails_scale", {"stops": [], "units": "", "label": ""})

    def _push_trails_state(self) -> None:
        opt = self.trails.options
        self.hub.status("trails_state", {
            "enabled": opt.on,
            "quantity": opt.quantity,
            "windowMin": opt.minutes,
            "timeToSpace": opt.time_to_space,
            "barbs": opt.wind_barbs,
            "srBarbs": opt.storm_relative_barbs,
            "trackAvailable": self.track.mean_motion() is not None,
        })

    # -- case packages --------------------------------------------------------

    def _case_settings(self) -> dict:
        start, end = self.clock.window
        radar = self._radar_feed
        return {
            "session_date": self._session_day().isoformat(),
            "archive_time": case_iso(self.archive_time),
            "window_start": case_iso(start),
            "window_end": case_iso(end),
            "clock_time": case_iso(self.clock.current_time),
            "radar_station": radar.station if radar else None,
            "radar_product": self._radar_product if radar else None,
            "radar_tilt_index": self._radar_tilt_idx if radar else None,
            "velocity": {"dealias": self._radar_dealias},
        }

    def _case_track_files(self) -> list[Path]:
        if not len(self.track):
            return []
        path = self.track.file()
        return [path] if path.exists() else []

    def _case_export_info(self) -> dict:
        sources = provenance.snapshot()
        listed = case_package.listed_files(sources, provenance.kept_bytes)
        tracks = self._case_track_files()
        session = self.clock.window
        pts = [p.time for p in self.track.points]
        default = case_session.default_frame(session, pts, self.clock.current_time)
        present = {s["kind"] for s in [*sources, *listed]}
        kinds = [k for k in case_package.DATA_TYPES if k in present] + sorted(present - set(case_package.DATA_TYPES))
        day = self._session_day()
        case = self._case_settings()
        default_dir = case_package.PACKAGES_ROOT / f"{day:%Y%m%d}"
        return {
            "session": [case_iso(session[0]), case_iso(session[1])],
            "defaultFrame": [case_iso(default[0]), case_iso(default[1])],
            "tracks": len(tracks),
            "sources": sources,
            "listed": listed,
            "kinds": [{"kind": k, "label": case_package.kind_label(k)} for k in kinds],
            "defaultDir": str(default_dir),
            "defaultFilename": case_session.export_filename(day, case),
        }

    def _start_case_export(self, kw: dict) -> dict:
        if self._case_export is not None:
            raise ValueError("a case package is already being exported")
        roots = file_browser.allowed_roots(self.settings)
        folder_raw = str(kw.get("dir") or (case_package.PACKAGES_ROOT / f"{self._session_day():%Y%m%d}"))
        folder = file_browser.resolve_allowed(folder_raw, roots)
        folder.mkdir(parents=True, exist_ok=True)
        name = Path(str(kw.get("filename") or "")).name
        if not name:
            name = case_session.export_filename(self._session_day(), self._case_settings())
        if not name.lower().endswith(".zip"):
            name += ".zip"
        dest = file_browser.resolve_allowed(str(folder / name), roots)

        sources = provenance.snapshot()
        listed = case_package.listed_files(sources, provenance.kept_bytes)
        session = self.clock.window
        tf_raw = kw.get("time_frame")
        if isinstance(tf_raw, list) and len(tf_raw) == 2:
            time_frame = (_utc(case_session.parse_iso(tf_raw[0])), _utc(case_session.parse_iso(tf_raw[1])))
        else:
            time_frame = None
        if kw.get("include_listed", True) and listed:
            keep = case_package.in_time_frame(sources + listed, time_frame or session)
            sources = sources + [e for e in listed if e["url"] in keep]

        case = self._case_settings()
        if time_frame is not None:
            clamped = min(max(self.clock.current_time, time_frame[0]), time_frame[1])
            case["clock_time"] = case_iso(clamped)
        tracks = self._case_track_files() if kw.get("include_tracks", True) else []
        kinds = set(kw.get("kinds") or [])
        job = self._case_export = ExportJob(
            dest,
            dict(case=case, tracks=tracks, sources=sources, include_kinds=kinds, time_frame=time_frame),
        )
        self.hub.status("case_export_progress", {"running": True, "done": 0, "total": 1, "label": f"Packing {dest.name}…"})
        timer = self._case_export_timer = RepeatingTimer(self._poll_case_export, 120)
        job.start()
        timer.start()
        return {"started": True, "path": str(dest)}

    def _poll_case_export(self) -> None:
        job = self._case_export
        if job is None:
            return
        self.hub.status("case_export_progress", {
            "running": not job.finished,
            "done": job.done,
            "total": job.total,
            "label": job.label or f"Packing {job.path.name}…",
        })
        if job.finished:
            if self._case_export_timer is not None:
                self._case_export_timer.stop()
                self._case_export_timer = None
            self._case_export = None
            outcome, text = case_session.export_result(job)
            self.hub.status("case_export_progress", {
                "running": False, "finished": True, "outcome": outcome, "text": text,
                "path": str(job.path), "done": job.done, "total": job.total,
            })
            if outcome != "failed":
                self._notice(text)

    def _on_case_clock_to(self, when: datetime, delay_ms: int) -> None:
        def apply():
            if self._stopped or not self._started:
                return
            self.clock.pause()
            self.clock.set_time(when)
        call_later(max(0, delay_ms) / 1000.0, apply)

    def _restore_case_radar(self, case: dict) -> None:
        if self._stopped:
            return
        vel = case.get("velocity") or {}
        self._radar_dealias = bool(vel.get("dealias"))
        if self._radar_feed is not None:
            self._radar_feed.set_velocity_options(VelocityOptions(dealias=self._radar_dealias))
        if case.get("radar_product") or case.get("radar_tilt_index") is not None:
            self._package_radar_view = {
                "product": case.get("radar_product"),
                "tilt_index": case.get("radar_tilt_index"),
            }
        station = case.get("radar_station")
        if not station:
            self._push_radar_state()
            return
        if self._radar_feed is None:
            self._package_radar_station = station
            if self._radar_station_awaiting_dense:
                self._radar_station_awaiting_dense = False
                self._apply_radar_station(station)
        elif self._radar_feed.station != station:
            self._radar_station_user_picked = True
            self._apply_radar_station(station)
        elif self._current_radar_scan is not None:
            self._on_archive_radar_scan(self._current_radar_scan)

    def _on_case_restart(self, restart) -> None:
        if callable(self.on_restart):
            self.on_restart(restart)
        else:
            self.hub.status("case_restart_ready", {
                "archive_time": restart.archive_time.isoformat(),
                "case_package": restart.case_package or "",
            })

    # -- click mode, bridge slots, HTTP GET, commands -------------------------

    def _enter_click_mode(self, mode: str) -> None:
        prev, self._click_mode = self._click_mode, mode
        if prev == mode:
            return
        if prev == "measure":
            self.map_tools.exit()
        elif prev in ("asos_bbox", "damage_box"):
            self.hub.publish("stormSetAsosBoxMode", [False])
            if prev == "asos_bbox":
                self.asos_session.box_left()
            elif prev == "damage_box" and self._damage_state == "none":
                self.hub.status("damage_paths_state", {"on": False, "state": "none"})
                self._layer_active("damage_paths", False)
        elif prev == "track":
            self.track.editing = False
            self.hub.publish("stormSetTrackEditMode", [False])
            self._apply_track_visibility()
            self._push_track_state()
        if not mode:
            self._notice("")

    def attach_slots(self, app) -> None:
        app.on_slot("on_map_click", self._on_map_click)
        app.on_slot("on_radar_station_click", self._on_radar_station_clicked)
        app.on_slot("on_lidar_location_click", lambda key: self.lidar_session.location_clicked(key) if self.lidar_session else None)
        app.on_slot("on_sounding_click", lambda lat, lon=None: None)
        app.on_slot("on_obs_station_click", lambda sid, name="", lat=0.0, lon=0.0, elev=0.0: self.sounding.click_station(
            str(sid), str(name or sid), float(lat), float(lon), float(elev)))
        app.on_slot("on_asos_bbox", self._on_box_drawn)
        app.on_slot("on_asos_box_cancelled", self._on_box_cancelled)
        app.on_slot("on_track_point_add", lambda lat, lon: self.track.add_point(float(lat), float(lon)))
        app.on_slot("on_track_point_select", lambda pid: self.track.select(pid))
        app.on_slot("on_track_point_move", lambda pid, lat, lon, keep=False: self.track.move_point(
            pid, float(lat), float(lon), bool(keep)))
        app.on_slot("on_radar_gl_failed", self._on_radar_gl_failed)
        app.on_slot("on_map_loaded", self._on_map_loaded)

    def _on_map_click(self, lat: float, lon: float) -> None:
        if self._click_mode == "measure" or self.map_tools.mode_name == "measure":
            self.map_tools.map_clicked(lat, lon)
        elif self._click_mode == "track" or self.track.editing:
            self.track.add_point(lat, lon)

    def _on_radar_station_clicked(self, site: str) -> None:
        norm = normalize_site(site) or site
        self._radar_station_user_picked = True
        self._radar_station_provisional = False
        self._radar_stations_visible = False
        self.hub.publish("stormSetRadarStationsVisible", [False], key="radar:stations_vis")
        self._apply_radar_station(norm)

    def set_no_webgl(self, on: bool) -> None:
        self._radar_gl_failed = bool(on)
        self._push_radar_state()
        if self._current_radar_scan is not None:
            self.radar_session.redraw(self._current_radar_scan)

    def debug_status_lines(self) -> list[str]:
        """Structured STATUS tab sections mirroring MainWindowDebugMixin."""
        lines = ["─── RADAR ───────────────────────────────"]
        rf = self._radar_feed
        mode_tag = "PNG (no-webgl)" if self._radar_gl_failed or runtime_flags.FLAGS.lite_mode else "WebGL"
        if rf is None:
            lines.append(f"station: (none yet)  on: {self._radar_on}  render: {mode_tag}")
        else:
            lines.append(
                f"station: {rf.station}  product: {self._radar_product}  "
                f"tilt: {self._radar_tilt_idx}  render: {mode_tag}"
            )
            lines.append(
                f"index_loading: {getattr(rf, 'index_loading', False)}  "
                f"scans: {len(rf.scan_times())}  busy: {self.radar_session.busy}"
            )
        lines.append("─── ARCHIVE ─────────────────────────────")
        lines.append(
            f"clock: {self.clock.current_time.isoformat()}  playing: {self.clock.is_playing}  "
            f"speed: {self.clock.speed}x"
        )
        lines.append(
            f"vehicles: {sorted(self.live_vehicles.vehicles.keys())}  "
            f"track pts: {len(self.track)}"
        )
        return lines

    def _on_radar_gl_failed(self, reason: str = "") -> None:
        log.warning("WebGL radar failed in ARCHIVE (%s); using PNG fallback", reason)
        self._radar_gl_failed = True
        self._push_radar_state()
        if self._current_radar_scan is not None:
            self.radar_session.redraw(self._current_radar_scan)

    def _on_box_drawn(self, west: float, south: float, east: float, north: float) -> None:
        kind = self._click_mode
        self._click_mode = ""
        self.hub.publish("stormSetAsosBoxMode", [False])
        if kind == "damage_box":
            self._notice("Damage paths: searching…")
            self.hub.publish("stormSetDamagePaths", [json.dumps({"type": "FeatureCollection", "features": []})],
                             key="haz:damage")
            self._damage_state = "loading"
            self.hub.status("damage_paths_state", {"on": True, "state": "loading"})
            self.damage_paths_feed.set_bbox(float(west), float(south), float(east), float(north))
        else:
            self.asos_session.box_drawn(float(west), float(south), float(east), float(north))

    def _on_box_cancelled(self) -> None:
        kind = self._click_mode
        if kind in ("asos_bbox", "damage_box"):
            self._click_mode = ""
            self.hub.publish("stormSetAsosBoxMode", [False])
            if kind == "damage_box" and self._damage_state == "none":
                self._notice("Damage paths: box canceled")
                self.hub.status("damage_paths_state", {"on": False, "state": "none"})
                self._layer_active("damage_paths", False)
            elif kind == "asos_bbox":
                self.asos_session.box_left()

    # -- Video Studio hooks ---------------------------------------------------

    def studio_scan_times(self) -> list[datetime]:
        return self._radar_feed.scan_times() if self._radar_feed is not None else []

    def studio_radar_state(self) -> dict | None:
        if self._radar_feed is None:
            return None
        return {
            "station": self._radar_feed.station,
            "product": self._radar_product,
            "tilt": self._radar_tilt_idx,
        }

    def studio_apply_radar(self, state: dict | None) -> None:
        if not state or self.studio_radar_state() == state:
            return
        station, product, tilt = state.get("station"), state.get("product"), state.get("tilt")
        current = self.studio_radar_state() or {}
        if station and station != current.get("station"):
            self._package_radar_view = {"product": product, "tilt_index": tilt}
            self._apply_radar_station(station)
            return
        if product and product != current.get("product"):
            self.cmd_radar("product", product)
        if tilt is not None and int(tilt) >= 0 and int(tilt) != self._radar_tilt_idx:
            self.cmd_radar("tilt", int(tilt))

    def studio_frame_pending(self) -> str | None:
        t = self.clock.current_time
        radar = self._radar_feed
        if radar is not None and self._radar_on:
            if radar.index_loading:
                return "radar index"
            if self._package_radar_view:
                return "radar product"
            wanted = radar._nearest_scan_before(t)
            scan = self._current_radar_scan
            if wanted is not None:
                if scan is None or scan.scan_time != wanted:
                    return "radar scan"
                if (getattr(scan, "site", radar.station) != radar.station
                        or getattr(scan, "pyart_field", self._radar_product) != self._radar_product):
                    return "radar product"
                if self.radar_session.busy:
                    return "radar image"
                if self.radar_session.settled_scan is not scan:
                    return "radar sharp render"
        # with trails off a rebuild only clears them, so it can't change a frame
        if self.trails.options.on and self.trails.pending:
            return "trails"
        if self.satellite_feed is not None and getattr(self.satellite_feed, "_pending", None):
            return "satellite"
        return None

    def studio_data_line(self) -> str:
        scan = self._current_radar_scan
        if scan is None or self._radar_feed is None:
            return ""
        label = L2_PRODUCTS.get(scan.pyart_field, {}).get("label", scan.pyart_field)
        return (
            f"{scan.site} · {label} {scan.tilt_deg:.1f}° · scan {scan.scan_time:%H:%M:%S}Z"
            f"{_velocity_tag(scan)}"
        )

    def cmd_studio(self, action: str, **kw):
        try:
            return self.studio.handle_command(action, **kw)
        except (PermissionError, FileNotFoundError) as exc:
            # a refused or missing path is the user's to fix, as in the file browser
            raise CommandError(str(exc)) from None

    def handle_studio_upload(self, query, body: bytes) -> dict:
        return self.studio.handle_upload(query, body)

    def _on_map_loaded(self) -> None:
        self._push_clock_state()
        self._push_status()
        self._push_loading()
        self._push_radar_state()
        self._push_sat_state()
        self._push_hazards_state()
        self._push_vehicle_list()
        self._push_track_state()
        self._push_trails_state()
        for entry in self.provider_drawers:
            self.hub.status("provider_drawer_state", self._provider_drawer_payload(entry))
        if self.lidar_session is not None:
            self.hub.status("lidar_state", self._lidar_state_payload())

    def get(self, path: str, query):
        if path in ("/sounding/plot.png", "/sounding/plot.json"):
            return self.sounding_plots.get(query, metadata=path.endswith(".json"))
        if path == "/hazard/text":
            try:
                stamp = datetime.fromtimestamp(int(query("t")) / 1000, tz=timezone.utc)
            except (TypeError, ValueError, OSError, OverflowError):
                return 400, b"invalid archive time", "text/plain", "no-store"
            found = self.hazard_text.get(query("k"), stamp.strftime("%Y-%m-%dT%H:%M:%SZ"))
            if found is None:
                return 404, b"not found", "text/plain", "no-store"
            return 200, json.dumps(found).encode("utf-8"), "application/json", "no-store"
        if path in ("/radar/gl/data.png", "/radar/gl/az.png", "/radar/gl/lut.png"):
            token = query("t")
            part = path.rsplit("/", 1)[1][:-4] + "_png"
            with self._lock:
                gl = self._gl_cache.get(token)
            data = gl.get(part) if gl else None
            if data is None:
                return 404, b"not found", "text/plain", "no-store"
            return 200, data, "image/png", "public, max-age=31536000, immutable"
        if path == "/radar/png":
            token = query("t")
            with self._lock:
                res = self._png_cache.get(token)
            if res is None:
                return 404, b"not found", "text/plain", "no-store"
            return 200, res[0], "image/png", "public, max-age=31536000, immutable"
        if path in ("/satellite/frame.png", "/satellite/frame.webp"):
            token = query("t")
            with self._lock:
                data = self._sat_frames.get(token)
            if data is None:
                return 404, b"not found", "text/plain", "no-store"
            return 200, data, "image/png", "public, max-age=31536000, immutable"
        if path == "/lidar/image.png":
            token = query("t")
            with self._lock:
                data = self._lidar_images.get(token)
            if data is None:
                return 404, b"not found", "text/plain", "no-store"
            return 200, data, "image/png", "public, max-age=31536000, immutable"
        if path.startswith("/plots/") and path.endswith(".png"):
            token = query("t")
            data = (self.surface_plots.image(token) or self.vehicle_plots.image(token)) if token else None
            if data is None:
                return 404, b"not found", "text/plain", "no-store"
            return 200, data, "image/png", "public, max-age=31536000, immutable"
        if path == "/vehicle/history":
            vid = query("id")
            kept = self.get_vehicle_history(vid) if vid else []
            if query("format") == "series":
                payload = series_payload(kept, query, through=self.clock.current_time)
                return 200, json.dumps(payload).encode(), "application/json", "no-store"
            body = json.dumps([
                {
                    "t": o.timestamp.isoformat(),
                    "lat": o.lat, "lon": o.lon,
                    "temp_c": _num(o.temperature_c),
                    "dewpoint_c": _num(o.dewpoint_c),
                    "pressure_hpa": _num(o.pressure_mb),
                    "wind_speed_kt": _num(o.wind_speed_ms * 1.94384 if o.wind_speed_ms is not None else None),
                    "wind_dir_deg": _num(o.wind_dir_deg),
                }
                for o in kept
            ]).encode("utf-8")
            return 200, body, "application/json", "no-store"
        if path == "/studio/thumb":
            key = query("k")
            png = self.studio.get_thumb(key) if key else None
            if png is None:
                return 404, b"not found", "text/plain", "no-store"
            return 200, png, "image/png", "public, max-age=31536000, immutable"
        return None

    def config(self) -> dict:
        overlays = self.settings.sources_of("overlay") if hasattr(self.settings, "sources_of") else ()
        trail_groups = [
            {"label": "Measured", "items": [{"id": q, "label": QUANTITIES[q].label}
                                             for q in ("temperature", "dewpoint", "rh", "pressure", "wind_speed")]},
            {"label": "Thermodynamic", "items": [{"id": q, "label": QUANTITIES[q].label}
                                                  for q in ("theta", "theta_v", "theta_e", "theta_w", "mixing_ratio")]},
            {"label": "Kinematic", "items": [{"id": q, "label": QUANTITIES[q].label, "stormRelative": q in ("sr_wind", "radial_wind", "tangential_wind")}
                                              for q in ("u", "v", "sr_wind", "radial_wind", "tangential_wind")]},
        ]
        temp_unit = getattr(getattr(self.settings, "units", None), "temperature", "F")
        dist_unit = getattr(getattr(self.settings, "units", None), "distance", "mi")
        return {
            "archiveTime": self.archive_time.isoformat(),
            "sessionDay": self._session_day().isoformat(),
            "radar": {
                "site": self.archive_session.radar_station or "",
                "sites": self.radar_sites,
                "enabled": self._radar_on,
                "vadAvailable": self._vad_available,
            },
            "sounding": {
                "hrrrAvailable": False,
                "providerLabel": self.provider_sounding_label,
                "uasName": str(getattr(self.archive_sounding, "uas_name", "") or "UAS").upper()
                if hasattr(self.archive_sounding, "uas_ready") else "",
                "uasTip": getattr(self.archive_sounding, "uas_tooltip", ""),
            },
            "lidar": self._lidar_state_payload(),
            "providers": [self._provider_drawer_payload(e) for e in self.provider_drawers],
            "trailGroups": trail_groups,
            "trailWindows": [5, 10, 15, 30, 60],
            "overlays": [{"id": s.id, "label": s.short or s.name} for s in overlays if s.where != "toolbar" or not s.archive],
            "nlcd": (self.tiles.dir / "storm_nlcd.mbtiles").is_file() if hasattr(self.tiles, "dir") else False,
            "satBasemap": (self.tiles.dir / "satellite.mbtiles").is_file() if hasattr(self.tiles, "dir") else False,
            "units": {"temp": temp_unit, "distance": dist_unit},
            "zones": self.tz_specs,
        }

    # -- shared & archive commands --------------------------------------------

    def cmd_archive(self, action: str, **kw):
        cs = self.clock_session
        if action == "play":
            cs.toggle_play()
        elif action == "pause":
            self.clock.pause()
        elif action == "step_back":
            cs.step_back()
        elif action == "step_forward":
            cs.step_forward()
        elif action == "skip_start":
            cs.skip_start()
        elif action == "skip_end":
            cs.skip_end()
        elif action == "scan_prev":
            cs.jump_to_scan(-1)
        elif action == "scan_next":
            cs.jump_to_scan(+1)
        elif action == "speed":
            cs.set_speed_index(int(kw.get("value", 2)))
        elif action == "scrub":
            cs.scrub(int(kw.get("seconds", 0)))
        elif action == "jump":
            ts = kw.get("iso")
            if ts:
                cs.jump_to(case_session.parse_iso(str(ts)))
        elif action == "precision":
            cs.set_precision(bool(kw.get("value", True)))
        self._push_clock_state()
        return True

    def cmd_case(self, action: str, **kw):
        roots = file_browser.allowed_roots(self.settings)
        if action == "export_info":
            return self._case_export_info()
        if action == "export_start":
            return self._start_case_export(kw)
        if action == "export_cancel":
            if self._case_export is not None:
                self._case_export.cancel.set()
            return True
        if action == "open":
            path = file_browser.resolve_allowed(str(kw.get("path") or ""), roots, must_exist=True)
            self.case.open_package(path, at_start=False)
            return True
        return False

    def cmd_radar(self, action: str, value=None) -> bool:
        if runtime_flags.FLAGS.disable_radar:
            return False
        if action == "enable":
            self._radar_on = bool(value)
            self.radar_session.data_toggled(self._radar_on)
            if not self._radar_on:
                self.hub.publish("stormHideRadarGL", [], key="radar:frame")
                self.hub.publish("stormHideRadarPNG", [])
                self._status["radar"] = "Radar: off"
            else:
                self._status["radar"] = "Radar: loading" if self._radar_feed else "Radar: waiting"
            self._status["radarError"] = False
            self._push_status()
            if self._radar_feed is not None:
                self._radar_feed.set_active(self._radar_on)
            self._layer_active("radar", self._radar_on)
        elif action == "site":
            self._on_radar_station_clicked(str(value or ""))
        elif action == "product":
            field = str(value or "reflectivity")
            self._radar_product = field
            if self._radar_feed is not None:
                self._radar_feed.set_product(field)
            self._status["radar"] = f"Radar: loading {field}"
            self._push_status()
        elif action == "tilt":
            idx = int(value)
            self._radar_tilt_idx = idx
            if self._radar_feed is not None:
                self._radar_feed.set_tilt_index(idx)
            self._status["radar"] = f"Radar: loading tilt {idx}"
            self._push_status()
        elif action == "dealias":
            self._radar_dealias = bool(value)
            if self._radar_feed is not None:
                self._radar_feed.set_velocity_options(VelocityOptions(dealias=self._radar_dealias))
            if self._radar_product == "velocity":
                self._status["radar"] = "Radar: dealiasing…" if self._radar_dealias else "Radar: loading raw velocity"
                self._push_status()
        elif action == "opacity":
            self._radar_opacity = max(0.0, min(1.0, float(value)))
            self.hub.publish("stormSetRadarOpacity", [self._radar_opacity], key="radar:opacity")
        elif action == "stations":
            self._radar_stations_visible = not self._radar_stations_visible if value is None else bool(value)
            self.hub.publish("stormSetRadarStationsVisible", [self._radar_stations_visible], key="radar:stations_vis")
        self._push_radar_state()
        return True

    def cmd_satellite(self, action: str, value=None) -> bool:
        sat = self.satellite_feed
        if action == "mode":
            mode = str(value or "")
            self._sat_mode = mode
            self._sat_visible = bool(mode)
            if not mode:
                sat.set_active(False)
                self.hub.publish("stormSetSatelliteVisible", [False], key="sat:vis")
                self._layer_active("satellite", False)
            else:
                sat.set_mode(mode)
                sat.set_active(True)
                self.hub.publish("stormSetSatelliteMode", [mode], key="sat:mode")
                self.hub.publish("stormSetSatelliteVisible", [True], key="sat:vis")
                self._layer_active("satellite", True)
        elif action == "band":
            band = "ir" if str(value) == "ir" else "vis"
            self._sat_band = band
            self.hub.publish("stormClearSatelliteFrame", [], key="sat:frame")
            self.hub.publish("stormSetSatelliteVisible", [False], key="sat:vis")
            sat.set_band(band)
        elif action == "opacity":
            self._sat_opacity = max(0.0, min(1.0, float(value)))
            self.hub.publish("stormSetSatelliteOpacity", [self._sat_opacity], key="sat:opacity")
        self._push_sat_state()
        return True

    def _push_hazards_state(self) -> None:
        active = []
        if self._hazard_spc_mode == "outlook":
            active.append("spc-cat")
        elif self._hazard_spc_mode:
            active.append(f"spc-{self._hazard_spc_mode}")
        if self._hazard_watches:
            active.append("spc-watches")
        if self._hazard_mds:
            active.append("spc-mds")
        if self._hazard_nws:
            active.append("nws-warnings")
        self.hub.status("hazards_state", {
            "day": self._hazard_spc_day,
            "mode": self._hazard_spc_mode,
            "watches": self._hazard_watches,
            "mds": self._hazard_mds,
            "nws": self._hazard_nws,
            "cwa": self._hazard_cwa,
            "filter": None,
            "active": active,
            "phenoms": sorted(self._nws_active_phenoms),
        })

    def cmd_hazards(self, action: str, value=None) -> bool:
        if action == "spc_day":
            day = int(value)
            if day not in SPC_DAY_PRODUCTS:
                return False
            self._hazard_spc_day = day
            self.hazard_feed.set_spc_day(self._hazard_spc_day)
            empty = '{"type":"FeatureCollection","features":[]}'
            self.hub.publish("stormSetSpcGeoJSON", [empty, empty, empty, empty, empty, empty], key="haz:spc")
            allowed = SPC_DAY_PRODUCTS[day]
            self.cmd_hazards("spc_mode", self._hazard_spc_mode if self._hazard_spc_mode in allowed else "")
            self.hazard_feed.refresh_now()
            return True
        elif action == "spc_mode":
            self._hazard_spc_mode = str(value or "")
            outlook_on = self._hazard_spc_mode == "outlook"
            for k in ("MRGL", "SLGHT", "ENH", "MDT", "HIGH"):
                self.hub.publish("stormSetSpcCategoryVisible", [k, outlook_on], key=f"haz:cat:{k}")
            for k in ("tor", "wind", "hail", "prob", "sig"):
                self.hub.publish("stormSetSpcProductVisible", [k, self._hazard_spc_mode == k], key=f"haz:prod:{k}")
        elif action == "watches":
            self._hazard_watches = bool(value)
            self.hub.publish("stormSetSpcWatchesVisible", [self._hazard_watches], key="haz:vis:watches")
        elif action == "mds":
            self._hazard_mds = bool(value)
            self.hub.publish("stormSetSpcMdsVisible", [self._hazard_mds], key="haz:vis:mds")
        elif action == "nws":
            self._hazard_nws = bool(value)
            self.hub.publish("stormSetNwsWarningsVisible", [self._hazard_nws], key="haz:vis:nws")
        elif action == "cwa":
            self._hazard_cwa = bool(value)
            self.hub.publish("stormSetCwaVisible", [self._hazard_cwa], key="haz:cwa")
        elif action == "damage_paths":
            on = bool(value)
            if on:
                if self._damage_state == "none":
                    self._enter_click_mode("damage_box")
                    self.hub.publish("stormSetAsosBoxMode", [True])
                    self._notice(DAMAGE_BOX_PROMPT)
                    self.hub.status("damage_paths_state", {"on": True, "state": "picking"})
            else:
                if self._click_mode == "damage_box":
                    self._click_mode = ""
                    self.hub.publish("stormSetAsosBoxMode", [False])
                self.damage_paths_feed.cancel()
                self._damage_state = "none"
                self.hub.publish("stormSetDamagePaths", [json.dumps({"type": "FeatureCollection", "features": []})],
                                 key="haz:damage")
                self.hub.status("damage_paths_state", {"on": False, "state": "none"})
                self._layer_active("damage_paths", False)
        elif action == "fetch":
            self.hazard_feed.refresh_now()
        self._push_hazards_state()
        return True

    def cmd_surface(self, action: str, value=None, source: str = "") -> bool:
        if action == "asos":
            self.asos_session.toggled(bool(value))
        elif action == "asos_box":
            self.asos_session.request_box()
        elif action == "plots":
            self._asos_plots_visible = bool(value)
            self.hub.publish("stormSetSurfaceStationPlotsVisible", [self._asos_plots_visible],
                             key="surface:plots_vis")
        return True

    def _set_sounding_map_mode(self, mode: str) -> None:
        if mode == "obs":
            self.hub.publish("stormSetSoundingStations", [self.sounding_stations_geojson], key="sounding:stations")
        else:
            self.hub.publish("stormClearSoundingStations", [], key="sounding:stations")

    def cmd_sounding(self, action: str, value=None) -> bool:
        if action == "activate":
            self._enter_click_mode("")
            mode = str(value or "obs")
            if mode == "hrrr":
                mode = "obs"
            self.sounding.activate(mode)
        elif action == "deactivate":
            self.sounding.deactivate()
        elif action == "mode":
            mode = str(value or "obs")
            self.sounding.set_mode(mode)
        elif action == "provider":
            self.sounding.fetch_provider()
        elif action == "uas_select":
            sset = getattr(self, "_uas_sets", {}).get(str(value or ""))
            if sset is not None:
                self.sounding.receive(sset)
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
                self.vehicles.select_first(id)
            self.vehicles.set_follow(bool(value))
        elif action == "hide":
            if value:
                self.hidden_vehicles.add(id)
                self.vehicles.hide(id)
                self._on_vehicle_hidden(id)
            else:
                self.hidden_vehicles.discard(id)
        elif action == "focus":
            v = self.live_vehicles.vehicles.get(id)
            if v:
                self.hub.publish("stormFlyTo", [v.lat, v.lon, 11])
        elif action == "plots":
            self._vehicle_plots_visible = bool(value)
            self.hub.publish("stormSetStationPlotsVisible", [self._vehicle_plots_visible],
                             key="vehicles:plots_vis")
        elif action in ("select", "select_focus"):
            if bool(value) != (id in self.vehicles.selected):
                self.vehicles.toggle_selected(id)
            self.trails.request()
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
        self._push_trails_state()
        return True

    def cmd_track(self, action: str, **kw):
        if action == "state":
            return self._track_state_payload()
        if action == "editing":
            on = bool(kw.get("value"))
            if on:
                self._enter_click_mode("track")
                self.track.editing = True
                self.hub.publish("stormSetTrackEditMode", [True])
                self._notice(
                    "storm track — click: point at this frame · drag: move (Alt keeps time) · "
                    "right-click: marker · P: point at marker · Delete: remove selected"
                )
            else:
                self.track.editing = False
                if self._click_mode == "track":
                    self._click_mode = ""
                self.hub.publish("stormSetTrackEditMode", [False])
                self._notice("")
            self._on_track_changed()
            return True
        if action == "layers":
            if "line" in kw:
                self._track_line = bool(kw["line"])
            if "points" in kw:
                self._track_points = bool(kw["points"])
            if "keep" in kw:
                self._track_keep = bool(kw["keep"])
                self.hub.publish("stormSetTrackGeoJSON", [json.dumps(self.track.geojson())],
                                 key="track:geojson")
            self._apply_track_visibility()
            self._push_track_state()
            return True
        if action == "undo":
            self.track.undo()
            return True
        if action == "redo":
            self.track.redo()
            return True
        if action == "clear":
            self.track.clear()
            return True
        if action == "select":
            self.track.select(kw.get("point_id"))
            return True
        if action == "delete":
            if kw.get("point_id") is not None:
                self.track.delete_point(int(kw["point_id"]))
            else:
                self.track.delete_selected()
            return True
        if action == "add_at_marker":
            self.track.add_point_at_marker()
            return True
        if action == "marker_add":
            self.track.add_marker(float(kw["lat"]), float(kw["lon"]))
            self._push_track_state()
            return True
        if action == "marker_rename":
            self.track.rename_marker(str(kw.get("label") or ""))
            self._push_track_state()
            return True
        if action == "marker_remove":
            self.track.remove_marker()
            self._push_track_state()
            return True
        if action == "apply_rows":
            rows = [(r.get("point_id"), str(r.get("time") or ""), str(r.get("lat") or ""), str(r.get("lon") or ""))
                    for r in (kw.get("rows") or [])]
            originals = {p.point_id: p for p in self.track.points}
            pts, errors = rows_to_points(rows, originals, self.track._day())
            if errors:
                return {"ok": False, "errors": [[r, c, msg] for (r, c), msg in errors.items()]}
            self.track.apply_points(pts)
            return {"ok": True}
        if action == "import_csv":
            csv_text = str(kw.get("csv_text") or "")
            name = str(kw.get("name") or "track.csv")
            try:
                pts = parse_track_csv(csv_text.encode("utf-8"), name)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            if not pts:
                return {"ok": False, "error": f"{name} has no usable points"}
            self.track.apply_points(pts)
            return {"ok": True, "count": len(pts)}
        if action == "export_csv":
            return {"csv": track_csv_text(self.track.points), "filename": self.track.file().name}
        return False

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

    def cmd_lidar(self, action: str, **kw):
        ls = self.lidar_session
        if ls is None:
            return False
        if action == "drawer":
            on = bool(kw.get("value"))
            self._lidar_drawer_open = on
            ls.show_locations(on)
            ls.drawer_toggled(on)
            return True
        if action == "center":
            loc = ls.location
            if loc is not None:
                self.hub.publish("stormFlyTo", [loc.lat, loc.lon, 11])
            return True
        if action == "pick":
            ls.location_clicked(str(kw.get("key") or ""))
            return True
        if action == "scans":
            return self._lidar_scans_payload()
        if action == "sweep":
            idx = int(kw.get("index", self._lidar_scan_index))
            self._lidar_scan_index = idx
            field = str(kw.get("field") or ls.field)
            min_i = kw.get("min_intensity", ls.min_intensity)
            res = self._lidar_sweep_payload(idx, field, float(min_i) if min_i is not None else None)
            if ls.draw_on_map:
                ls.render_sweep()
            return res
        if action == "draw_map":
            on = bool(kw.get("value"))
            self._lidar_draw_on_map = on
            ls.draw_toggled(on)
            self.hub.status("lidar_state", self._lidar_state_payload())
            return True
        if action == "field":
            ls.field_selected(str(kw.get("value") or "velocity"))
            return True
        if action == "min_intensity":
            val = kw.get("value")
            ls.min_intensity_changed(float(val) if val is not None else None)
            return True
        if action == "stares_info":
            stares = getattr(self.raw_lidar_feed, "stares", None)
            if stares is None or not ls.stare_assets:
                return {"available": False, "lidars": []}
            lidars = [
                {"id": k, "label": stares.name(k), "loaded": k in self._lidar_stare_cache}
                for k in dict.fromkeys(s.instrument for s in stares.sources)
                if k in ls.stare_assets
            ]
            picked = ls.location.instrument if ls.location else ""
            if picked not in {lidar["id"] for lidar in lidars}:
                picked = lidars[0]["id"] if lidars else ""
            if picked and picked not in self._lidar_stare_cache:
                stares.load(picked)
            return {"available": True, "lidars": lidars, "picked": picked}
        if action == "stare_load":
            stares = getattr(self.raw_lidar_feed, "stares", None)
            inst = str(kw.get("instrument") or "")
            if stares is not None and inst:
                if inst in self._lidar_stare_cache:
                    self.hub.status("stare_ready", {"instrument": inst, "status": "ready"})
                else:
                    stares.load(inst)
                return True
            return False
        if action == "stare_data":
            inst = str(kw.get("instrument") or "")
            field = str(kw.get("field") or "velocity")
            min_i = kw.get("min_intensity")
            return self._stare_data_payload(
                inst, field, float(min_i) if min_i is not None else None,
                kw.get("t0"), kw.get("t1"),
            )
        return False

    def cmd_vad(self, action: str, **kw):
        feed = self.wind_profiles_feed
        if feed is None:
            return {"available": False}
        if action == "fetch":
            if feed.sets is None:
                self._notice(f"Fetching {getattr(feed, 'description', '') or 'lidar wind profiles'}…")
            feed.fetch()
            if feed.sets is not None:
                self._on_winds_ready(feed.sets)
            return {"available": True, "loading": feed.sets is None}
        if action == "select":
            pid = str(kw.get("id") or "")
            if self._wind_sets and pid in self._wind_sets:
                self._wind_selected_id = pid
                self._push_vad_data()
            return True
        if action == "min_intensity":
            val = kw.get("value")
            self._wind_min_intensity = float(val) if val is not None else None
            self._push_vad_data()
            return True
        return False

    def cmd_provider_drawer(self, action: str, key: str, item: str = "", value=None) -> bool:
        entry = self._drawer_by_key.get(key)
        if entry is None:
            return False
        if action == "toggle":
            entry.session.item_toggled(item, bool(value))
            self.hub.status("provider_drawer_state", self._provider_drawer_payload(entry))
            return True
        if action == "request":
            entry.session.item_requested(item)
            return True
        if action == "uas_select":
            sset = entry.uas_sets.get(str(value or ""))
            if sset is not None:
                self.sounding.receive(sset)
            return True
        return False
