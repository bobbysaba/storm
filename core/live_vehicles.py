"""The team's vehicles as observations arrive: latest state, history and age.

Without Qt. Not thread-safe: use it from one thread.
"""
from datetime import datetime, timezone
from typing import Callable

from core.observation import Observation
from core.vehicle import Vehicle
from core.vehicle_history import VehicleHistory, VehicleHistoryStore

# a vehicle not heard from for this long leaves the map
HIDE_AFTER_MIN = 10.0 * 60.0

# age tiers, newest first: up to 1, 3 and 5 minutes old, then older
FRESH, CAUTION, AGING, STALE = range(4)
_TIER_LIMITS_MIN = (1.0, 3.0, 5.0)


def age_minutes(obs: Observation, now: datetime | None = None) -> float:
    age = (now or datetime.now(timezone.utc)) - obs.timestamp
    return max(0.0, age.total_seconds() / 60.0)


def age_tier(minutes: float) -> int:
    for tier, limit in enumerate(_TIER_LIMITS_MIN):
        if minutes <= limit:
            return tier
    return STALE


def age_label(minutes: float) -> str:
    if minutes < 1.0:
        return "<1m"
    if minutes < 60.0:
        return f"{minutes:.0f}m"
    return f"{minutes / 60.0:.1f}h"


def has_met_data(obs: Observation) -> bool:
    return any(v is not None for v in (
        obs.temperature_c, obs.dewpoint_c, obs.wind_speed_ms, obs.pressure_mb))


class LiveVehicles:
    """``vehicles`` maps vehicle id to Vehicle."""

    def __init__(self, history: VehicleHistoryStore, icon_for: Callable[[str], str | None] = lambda vid: None):
        """``icon_for`` is asked for vehicles whose data doesn't say their icon."""
        self.vehicles: dict[str, Vehicle] = {}
        self.history = history
        self._icon_for = icon_for

    def update(self, obs: Observation, own_id: str | None = None,
               own_icon: str = "car") -> tuple[Vehicle, VehicleHistory | None]:
        """The vehicle, and its history if the observation was added to it
        (met data, and not this machine's own vehicle)."""
        own = obs.vehicle_id == own_id
        v = self.vehicles.get(obs.vehicle_id)
        if own:
            icon_type = own_icon
        else:
            icon_type = (obs.icon_type or (v.icon_type if v else None)
                         or self._icon_for(obs.vehicle_id) or "car")
        if v is None:
            v = self.vehicles[obs.vehicle_id] = Vehicle(id=obs.vehicle_id, lat=obs.lat, lon=obs.lon)
        v.icon_type = icon_type
        v.lat, v.lon, v.latest_obs = obs.lat, obs.lon, obs
        if obs.timestamp is not None:
            v.track.append(obs.timestamp.timestamp(), obs.lat, obs.lon)
        history = self.history.append(obs) if not own and has_met_data(obs) else None
        return v, history
