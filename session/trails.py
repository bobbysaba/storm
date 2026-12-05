"""Observation trails (archive): each vehicle's recent path, colored by a
measured or derived quantity. The session owns the options, which vehicles get
a trail, and when to rebuild; drawing the result is the front end's job."""
import threading
from datetime import datetime, timedelta
from typing import Callable, NamedTuple

from core.derived import QUANTITIES
from core.events import Event
from core.timers import call_later
from core.trails import TrailBuilder, color_stops

TRAILS_REBUILD_S = 0.25
DEFAULT_QUANTITY = "theta_e"
DEFAULT_MINUTES = 15


class TrailOptions(NamedTuple):
    on: bool = False
    quantity: str = DEFAULT_QUANTITY
    minutes: int = DEFAULT_MINUTES
    time_to_space: bool = False
    wind_barbs: bool = False
    storm_relative_barbs: bool = False


def merge_observations(dense: dict, surface: dict, histories: dict) -> dict:
    """Each vehicle's whole day of observations (time-ordered): the one-second
    vehicle obs where there are some, then the CLAMPS trailers' surface met,
    else the recorded MQTT history."""
    found = dict(dense)
    for trailer, rows in surface.items():
        found.setdefault(trailer, rows)
    for vehicle_id, history in histories.items():
        if history:
            found.setdefault(vehicle_id, history)
    return found


class TrailSession:
    """
    Events (any thread: the one the rebuild ran on):
      built(geojson, stops, units, label): draw these trails and their scale
      cleared(): trails are off; draw none
      status(text): what to say under the scale ("" for nothing)
      track_available(available): the storm motion appeared or went away;
          storm-relative options need it
    """

    EVENTS = ("built", "cleared", "status", "track_available")

    def __init__(self, now: Callable[[], datetime],
                 observations: Callable[[], dict],
                 motion: Callable[[], object] = lambda: None,
                 track_points: Callable[[], list] = lambda: [],
                 asos: Callable[[], dict] = lambda: {},
                 selected: Callable[[], object] = lambda: (),
                 hidden: Callable[[str], bool] = lambda vehicle_id: False,
                 builder: TrailBuilder | None = None,
                 schedule: Callable[[float, Callable], object] = call_later,
                 interval_s: float = TRAILS_REBUILD_S):
        """``now`` is the archive clock; ``motion`` the storm track's mean
        motion (or None) and ``track_points`` its points; ``asos`` the fixed
        stations that join in time-to-space; ``selected`` the vehicle ids
        selected in the panel; ``hidden`` says a drawer switched one off.
        ``schedule(delay_s, callback)`` runs the callback once, later, on the
        thread the rebuild should run on."""
        for name in self.EVENTS:
            setattr(self, name, Event())
        self._now, self._observations, self._motion = now, observations, motion
        self._track_points, self._asos = track_points, asos
        self._selected, self._hidden = selected, hidden
        self._builder = builder or TrailBuilder()
        self._schedule, self._interval_s = schedule, interval_s
        self._lock = threading.Lock()
        self._pending = False
        self._stopped = False
        self.options = TrailOptions()

    # commands

    def set_options(self, on: bool, quantity: str, minutes: int, time_to_space: bool,
                    wind_barbs: bool, storm_relative_barbs: bool) -> None:
        self.options = TrailOptions(on, quantity, minutes, time_to_space, wind_barbs,
                                    storm_relative_barbs)

    def track_changed(self, motion) -> None:
        """The storm motion changed (or appeared, or went away)."""
        self.track_available.emit(motion is not None)
        self.request()

    def request(self, *_args) -> None:
        """Rebuild soon: at most one rebuild per interval while the clock runs."""
        with self._lock:
            if self._pending or self._stopped:
                return
            self._pending = True
        self._schedule(self._interval_s, self._fire)

    @property
    def pending(self) -> bool:
        """A rebuild has been asked for and hasn't run yet."""
        return self._pending

    def stop(self) -> None:
        with self._lock:
            self._stopped = True

    def _fire(self) -> None:
        with self._lock:
            self._pending = False
            if self._stopped:
                return
        self.refresh()

    # state

    def shown_observations(self) -> dict:
        """The vehicles that get a trail: those selected in the panel when any
        are, else all of them; never one a drawer has hidden."""
        selected = set(self._selected())
        return {vehicle_id: rows for vehicle_id, rows in self._observations().items()
                if (not selected or vehicle_id in selected) and not self._hidden(vehicle_id)}

    def refresh(self) -> None:
        """Build the trails for the archive clock now."""
        opts = self.options
        if not opts.on:
            self.cleared.emit()
            return
        motion = self._motion()
        end = self._now()
        observations = self.shown_observations()
        asos_ids = frozenset()
        time_to_space = opts.time_to_space and motion is not None
        if time_to_space:
            # ASOS stations join in time-to-space; their pressure is sea-level
            asos = self._asos()
            observations.update(asos)
            asos_ids = frozenset(asos)
        fc, (vmin, vmax), n = self._builder.build(
            observations, opts.quantity, end - timedelta(minutes=opts.minutes), end,
            track_points=list(self._track_points()), motion=motion, time_to_space=time_to_space,
            no_station_pressure=asos_ids,
            wind_barbs=opts.wind_barbs,
            storm_relative_barbs=opts.storm_relative_barbs and motion is not None,
        )
        info = QUANTITIES[opts.quantity]
        stops = color_stops(opts.quantity, vmin, vmax) if n else []
        self.built.emit(fc, stops, info.units, info.label)
        if n:
            self.status.emit("")        # the trails on the map say enough
        elif time_to_space:
            self.status.emit("No observations within the storm track's time span")
        else:
            self.status.emit(f"No {info.label.lower()} in the last {opts.minutes} min")
