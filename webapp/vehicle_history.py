"""Adapt local observations to the shared vehicle timeseries chart."""
import math

from core import units


def series_payload(observations, query, *, through=None):
    """Return meteorological observations after since and through the visible clock."""
    try:
        since = float(query("since") or 0)
        until = float(query("until") or math.inf)
    except (TypeError, ValueError):
        since, until = 0, math.inf
    if through is not None:
        until = min(until, through.timestamp())

    def clean(value):
        return round(value, 2) if value is not None and math.isfinite(value) else None

    rows = []
    for obs in observations:
        stamp = obs.timestamp.timestamp()
        if not since < stamp <= until:
            continue
        speed = obs.wind_speed_ms
        rows.append([
            stamp, clean(units.temp(obs.temperature_c)), clean(units.temp(obs.dewpoint_c)),
            clean(speed * 1.94384 if speed is not None else None),
            clean(obs.wind_dir_deg), clean(obs.pressure_mb),
        ])
    rows.sort(key=lambda row: row[0])
    return {"temp": units.temp_label(), "rows": rows}
