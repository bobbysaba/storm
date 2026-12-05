"""One provider's ARCHIVE drawer: whether its vehicles show, the guest vehicles
it loads when the provider isn't the setup's own team, and what its soundings
rows say while they fetch.

``ProviderDrawerSession`` decides which vehicles to show, hide and tag; the
readers behind a guest's vehicles (``make_guest``/``start_guest``) and the map
are the front end's. A guest's vehicle ids carry the provider's tag
("NSSL probe1") so they never collide with the team's own.
"""
import copy
from datetime import datetime
from typing import Callable, Iterable

from core.events import Event


class ProviderDrawerSession:
    """
    ``drawer`` is the provider's archive_drawer() object (label, soundings,
    history_sources, ...). ``current_time()`` is the clock, ``shown()`` the ids
    of the vehicles on the map, ``hidden(id)`` whether any drawer hides one,
    ``message_now()`` the status line's text, ``resend_team(when)`` sends the
    team's own vehicles again, ``make_guest()`` builds the guest's readers (an
    object with mqtt, dense, surface, shown, tracks_loaded) and
    ``start_guest(guest)`` wires them to the commands below and starts them.

    Events:
      vehicle(obs): show this (tagged) observation
      hide_vehicle(id), drop_scans(tag)
      scan(sector): a (tagged) scan sector
      message(text): the status line
      trails(): the trails should be drawn again
      uas_sets(sets): the UAS sites found
    """

    EVENTS = ("vehicle", "hide_vehicle", "drop_scans", "scan", "message", "trails", "uas_sets")

    def __init__(self, drawer, *, team: bool, tag: str,
                 current_time: Callable[[], datetime],
                 shown: Callable[[], Iterable[str]] = lambda: (),
                 hidden: Callable[[str], bool] | None = None,
                 message_now: Callable[[], str] = lambda: "",
                 resend_team: Callable[[datetime], None] = lambda when: None,
                 make_guest: Callable | None = None,
                 start_guest: Callable = lambda guest: None):
        for name in self.EVENTS:
            setattr(self, name, Event())
        self.drawer = drawer
        self.team = team
        self.tag = tag
        self.vehicles_on = team             # the team's own start on; a guest's off
        self.guest = None
        self._current_time = current_time
        self._shown = shown
        self._hidden = hidden or self.hides
        self._message_now = message_now
        self._resend_team = resend_team
        self._make_guest = make_guest
        self._start_guest = start_guest

    @property
    def label(self) -> str:
        return self.drawer.label

    # ── vehicles ─────────────────────────────────────────────────────────

    def hides(self, vehicle_id: str) -> bool:
        """This drawer's VEHICLES is off for the vehicle: every archive vehicle
        when it's the team's own provider, else the ones it tagged."""
        return not self.vehicles_on and (self.team or vehicle_id.startswith(f"{self.tag} "))

    def tagged(self, obs):
        tagged = copy.copy(obs)
        tagged.vehicle_id = f"{self.tag} {obs.vehicle_id}"
        return tagged

    def item_toggled(self, key: str, on: bool) -> None:
        if key == "vehicles":
            self.set_vehicles(on)
        elif key == "lidar" and on:
            self.load_guest()                # the truck's scans are placed on its track

    def set_vehicles(self, on: bool) -> None:
        self.vehicles_on = on
        self.trails.emit()                   # a hidden vehicle's trail goes with it
        when = self._current_time()
        if not on:
            for vehicle_id in list(self._shown()):
                if self._hidden(vehicle_id):
                    self.hide_vehicle.emit(vehicle_id)
            if not self.team:
                self.drop_scans.emit(self.tag)
            return
        if self.team:
            self._resend_team(when)          # the team's own vehicles: send them again
        elif self.guest is None:
            self.load_guest()
        else:
            self.guest.mqtt.resend(when)
            self.guest.dense.resend(when)
            self.guest.shown.clear()
            self.update_surface(when)

    def load_guest(self) -> None:
        """A guest's provider vehicles, loaded the first time VEHICLES is turned
        on, or LIDAR or SOUNDING need the truck's track: the provider's
        recorded vehicles and scan sectors, its one-second obs and its surface
        playback. Shown (tagged) only while VEHICLES is on."""
        if self.team or self.guest is not None or self._make_guest is None:
            return
        self.guest = self._make_guest()
        self._start_guest(self.guest)
        if self.vehicles_on:
            self.message.emit(f"Loading {self.label} vehicles…")

    def on_position(self, obs) -> None:
        if not self.vehicles_on:
            return
        if self.guest.dense.has_fresh_observation(obs.vehicle_id, self._current_time()):
            return
        self.vehicle.emit(self.tagged(obs))

    def on_dense_position(self, obs) -> None:
        if self.vehicles_on and self.guest.dense.has_fresh_observation(obs.vehicle_id,
                                                                       self._current_time()):
            self.vehicle.emit(self.tagged(obs))

    def on_scan_sector(self, scan) -> None:
        if self.vehicles_on:
            tagged = copy.copy(scan)
            tagged.vehicle_id = f"{self.tag} {scan.vehicle_id}"
            self.scan.emit(tagged)

    def clear_vehicles(self) -> None:
        """A backward jump: the guest's vehicles are sent again from scratch."""
        for vehicle_id in [v for v in self._shown() if v.startswith(f"{self.tag} ")]:
            self.hide_vehicle.emit(vehicle_id)
        self.drop_scans.emit(self.tag)

    def tracks_loaded(self, vehicle_ids) -> None:
        self.guest.tracks_loaded = True
        if self._message_now() == f"Loading {self.label} vehicles…":
            n = len(vehicle_ids or ())
            self.message.emit(f"{self.label} vehicles: {n} with one-second obs" if n
                              else f"{self.label} vehicles: no one-second obs this date")

    def guest_track(self, vehicle_id: str) -> list:
        """A guest vehicle's observations for the session (its one-second track,
        else its recorded positions), by its own ID; [] when not loaded. The
        lidar and the radiosondes are placed on the truck's."""
        if self.guest is None:
            return []
        track = self.guest.dense.observations_by_vehicle().get(vehicle_id, [])
        if not track:
            track = self.guest.mqtt.vehicle_histories().get(vehicle_id, [])
        return list(track)

    def surface_loaded(self, rows) -> None:
        self.guest.surface.install(rows)
        self.update_surface(self._current_time())

    def update_surface(self, when: datetime) -> None:
        surface = self.guest.surface if self.guest is not None else None
        if surface is None or not self.vehicles_on:
            return
        for key in surface.rows:
            obs = surface.at(key, when)
            if obs is None:
                self.guest.shown.pop(key, None)
                self.hide_vehicle.emit(f"{self.tag} {key}")
            elif self.guest.shown.get(key) is not obs:
                self.guest.shown[key] = obs
                self.vehicle.emit(self.tagged(obs))

    # ── soundings ────────────────────────────────────────────────────────

    def item_requested(self, key: str) -> None:
        soundings = self.drawer.soundings
        if key == "sounding":
            self.load_guest()                # the radiosondes are placed on the truck's track
            self.message.emit(f"Fetching {self.label} radiosondes…")
            soundings.fetch_provider_sounding()
        elif key == "retrievals":
            self.message.emit(f"Fetching {self.label} retrievals…")
            soundings.fetch_retrievals()
        elif key == "uas":
            self.message.emit(f"Fetching {self.uas_name} profiles…")
            soundings.fetch_uas()

    @property
    def uas_name(self) -> str:
        return str(getattr(self.drawer.soundings, "uas_name", "") or "UAS")

    def uas_ready(self, sets: dict) -> None:
        self.uas_sets.emit(sets)
        when = self._current_time()
        self.message.emit(
            f"{self.uas_name}: {len(sets)} site(s)" if sets
            else f"{self.uas_name}: no ascents by {when:%H:%MZ} on {when:%Y-%m-%d}")
