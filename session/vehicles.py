"""The team's vehicles: which are shown and how fresh, which one the map
follows, which are selected, and the data-collection footprints (scan
sectors). Drawing them is the front end's job: the session says what changed."""
import time
from datetime import datetime, timezone
from typing import Callable

from core import live_vehicles
from core.events import Event
from core.geo import haversine_km
from core.live_vehicles import LiveVehicles
from core.observation import Observation
from core.scan_sector import ScanSector

# a stationary scan stops after this many fixes farther than this from its point
SCAN_MOVE_THRESHOLD_KM = 0.1
SCAN_MOVE_FIXES_TO_STOP = 3


class VehicleSession:
    """
    Events (any thread: the one that gave the command):
      vehicle_shown(vehicle, history): an observation arrived and the vehicle
          is on the map; ``history`` is its met history if the observation
          joined it (else None)
      vehicle_hidden(vehicle_id): a vehicle left the map and the panel
      selection_changed(selected): the selected vehicle ids changed
      follow(enabled): follow mode was switched
      follow_move(lat, lon): the map follows the vehicle it tracks
      scans_changed(scans): the footprints to draw (a list of ScanSector)
      local_scan_changed(): this vehicle's own footprint started or stopped
      notice(text): say this in the status line
      publish_obs(obs), publish_scan(scan): send this to the team
    """

    EVENTS = ("vehicle_shown", "vehicle_hidden", "selection_changed", "follow", "follow_move",
              "scans_changed", "local_scan_changed", "notice", "publish_obs", "publish_scan")

    def __init__(self, live: LiveVehicles, own_id: str, own_icon: str = "car",
                 home: tuple[float, float] = (0.0, 0.0), publish_interval_s: float = 1.0,
                 monitor: bool = False, viewer: bool = False, archive: bool = False,
                 now: Callable[[], datetime] | None = None,
                 hidden: Callable[[str], bool] | None = None,
                 clock: Callable[[], float] = time.monotonic):
        """``now`` is the time ages are measured to (the archive clock, in
        ARCHIVE); ``hidden`` says a vehicle is switched off elsewhere."""
        for name in self.EVENTS:
            setattr(self, name, Event())
        self.live = live
        self.vehicles = live.vehicles
        self.own_id = own_id
        self.own_icon = own_icon
        self.home = home
        self.publish_interval_s = publish_interval_s
        self.monitor, self.viewer, self.archive = monitor, viewer, archive
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._hidden = hidden or (lambda vehicle_id: False)
        self._clock = clock
        self.selected: list[str] = []
        self.scans: dict[str, ScanSector] = {}
        self.follow_mode = False
        self._scan_move_count = 0
        self._last_scan_publish = 0.0
        self._last_obs_publish = 0.0

    # ── age ─────────────────────────────────────────────────────────────

    def age_minutes(self, obs: Observation) -> float:
        return live_vehicles.age_minutes(obs, self._now())

    def age_tier(self, obs: Observation) -> int:
        return live_vehicles.age_tier(self.age_minutes(obs))

    def age_label(self, obs: Observation) -> str:
        return live_vehicles.age_label(self.age_minutes(obs))

    def status_key(self, vehicle) -> int:
        """Sorts freshest first: the age tier, and 4 for a vehicle with no obs."""
        return self.age_tier(vehicle.latest_obs) if vehicle.latest_obs else 4

    def should_display(self, obs: Observation) -> bool:
        return self.age_minutes(obs) <= live_vehicles.HIDE_AFTER_MIN and not self._hidden(obs.vehicle_id)

    # ── observations ────────────────────────────────────────────────────

    def accepts_remote(self, obs: Observation) -> bool:
        """False for this machine's own vehicle coming back from the broker
        (unless it is only watching)."""
        return self.monitor or obs.vehicle_id != self.own_id

    def update(self, obs: Observation, paused: bool = False) -> None:
        """An observation from anywhere. ``paused``: the front end is showing
        a loop frame, so the map doesn't follow live fixes."""
        if not self.should_display(obs):
            self.hide(obs.vehicle_id)
            return
        vehicle, history = self.live.update(obs, self.own_id, self.own_icon)
        self.vehicle_shown.emit(vehicle, history)
        if self.follow_mode and not paused and obs.vehicle_id == self.follow_target():
            self.follow_move.emit(obs.lat, obs.lon)
        if obs.vehicle_id == self.own_id:
            self._update_scan_from_vehicle(obs)

    def publish_local(self, obs: Observation) -> None:
        """This machine's observation goes to the team, at most once per interval."""
        now = self._clock()
        if now - self._last_obs_publish >= self.publish_interval_s:
            self.publish_obs.emit(obs)
            self._last_obs_publish = now

    def hide(self, vehicle_id: str) -> None:
        """Take a vehicle off the map, with its footprint and selection."""
        if self.vehicles.pop(vehicle_id, None) is None:
            return
        if vehicle_id in self.scans:
            self.scans.pop(vehicle_id)
            self.scans_changed.emit(list(self.scans.values()))
            self.local_scan_changed.emit()
        if vehicle_id in self.selected:
            self.selected = [vid for vid in self.selected if vid != vehicle_id]
            self.selection_changed.emit(list(self.selected))
        self.vehicle_hidden.emit(vehicle_id)

    # ── selection ───────────────────────────────────────────────────────

    def toggle_selected(self, vehicle_id: str) -> None:
        if vehicle_id in self.selected:
            self.selected.remove(vehicle_id)
        else:
            self.selected.append(vehicle_id)
        self.selection_changed.emit(list(self.selected))

    def select_first(self, vehicle_id: str) -> None:
        self.selected = [vehicle_id] + [v for v in self.selected if v != vehicle_id]
        self.selection_changed.emit(list(self.selected))

    # ── follow ──────────────────────────────────────────────────────────

    def follow_target(self) -> str | None:
        """This machine's vehicle, else the first selected, else the only one."""
        if self.own_id in self.vehicles:
            return self.own_id
        if self.selected:
            return self.selected[0]
        if len(self.vehicles) == 1:
            return next(iter(self.vehicles))
        return None

    def set_follow(self, enabled: bool) -> None:
        self.follow_mode = enabled
        self.follow.emit(enabled)

    def user_dragged(self) -> None:
        """The map was dragged by hand: stop following."""
        if self.follow_mode:
            self.set_follow(False)

    def recenter(self) -> None:
        """Follow again, from where the vehicle is now."""
        self.set_follow(True)
        target = self.vehicles.get(self.follow_target() or "")
        if target:
            self.follow_move.emit(target.lat, target.lon)

    # ── scan sectors ────────────────────────────────────────────────────

    @property
    def local_scan(self) -> ScanSector | None:
        return self.scans.get(self.own_id)

    def scan_origin(self) -> tuple[float, float, bool]:
        """Where a new footprint starts: the running one, else the vehicle,
        else home (the last value says it fell back to home)."""
        current = self.local_scan
        if current and current.active:
            return current.lat, current.lon, False
        vehicle = self.vehicles.get(self.own_id)
        if vehicle is not None:
            return vehicle.lat, vehicle.lon, False
        self.notice.emit("Scan: no local GPS yet; using configured home location")
        return self.home[0], self.home[1], True

    def start_scan(self, scan: ScanSector) -> None:
        self.scans[scan.vehicle_id] = scan
        self._scan_move_count = 0
        self._last_scan_publish = self._clock()
        self.scans_changed.emit(list(self.scans.values()))
        self.publish_scan.emit(scan)
        self.local_scan_changed.emit()

    def stop_scan(self, reason: str = "") -> None:
        existing = self.scans.pop(self.own_id, None)
        if existing is None:
            self.scans_changed.emit(list(self.scans.values()))
            self.local_scan_changed.emit()
            return
        self.publish_scan.emit(ScanSector(
            vehicle_id=self.own_id, active=False, mode=existing.mode, lat=existing.lat,
            lon=existing.lon, range_m=existing.range_m, inner_range_m=existing.inner_range_m,
            azimuth_deg=existing.azimuth_deg, beam_width_deg=existing.beam_width_deg,
            follow_vehicle=existing.follow_vehicle))
        self._scan_move_count = 0
        self.scans_changed.emit(list(self.scans.values()))
        self.local_scan_changed.emit()
        if reason:
            self.notice.emit(reason)

    def receive_scan(self, scan: ScanSector) -> None:
        """A footprint from the team (or the archive)."""
        if not (self.monitor or self.viewer or self.archive) and scan.vehicle_id == self.own_id:
            return
        if scan.active:
            self.scans[scan.vehicle_id] = scan
        else:
            self.scans.pop(scan.vehicle_id, None)
        self.scans_changed.emit(list(self.scans.values()))

    def drop_scans(self, prefix: str | None = None) -> None:
        """Forget every footprint, or those of vehicles named ``prefix ...``."""
        for vehicle_id in [v for v in self.scans if prefix is None or v.startswith(f"{prefix} ")]:
            self.scans.pop(vehicle_id)
        self.scans_changed.emit(list(self.scans.values()))

    def _update_scan_from_vehicle(self, obs: Observation) -> None:
        scan = self.local_scan
        if scan is None or not scan.active:
            return
        if scan.follow_vehicle:
            scan.lat, scan.lon = obs.lat, obs.lon
            scan.timestamp = datetime.now(timezone.utc)
            self.scans_changed.emit(list(self.scans.values()))
            now = self._clock()
            if now - self._last_scan_publish >= self.publish_interval_s:
                self.publish_scan.emit(scan)
                self._last_scan_publish = now
            return
        if haversine_km(scan.lat, scan.lon, obs.lat, obs.lon) > SCAN_MOVE_THRESHOLD_KM:
            self._scan_move_count += 1
        else:
            self._scan_move_count = 0
        if self._scan_move_count >= SCAN_MOVE_FIXES_TO_STOP:
            self.stop_scan("Scan stopped: vehicle moved away from the collection point")
