"""Contextual commands for the browser's command palette."""

from collections.abc import Iterable
from functools import partial
from heapq import nsmallest
import json
import math

import config
import runtime_flags
from archive.fetchers.radar_archive_fetcher import ARCHIVE_UNAVAILABLE_STATIONS
from core import units
from core.geo import haversine_km
from session.hazards import SPC_DAY_PRODUCTS
from session.radar import PRODUCTS
from ui.command_registry import Command

SPC_LABELS = {
    "outlook": "Outlook", "tor": "Tornado (TOR)", "wind": "Wind",
    "hail": "Hail", "prob": "Probability (PROB)",
}


def _current(selected):
    return "current" if selected else ""


def _distance(here, lat, lon):
    km = haversine_km(*here, lat, lon)
    return f"{units.dist(km):.0f} {units.dist_label()}"


def _radar(rt, archive, here):
    if runtime_flags.FLAGS.disable_radar:
        return
    if archive:
        site = rt.archive_session.radar_station
        product = rt._radar_product
        products = [(p["code"], p["label"]) for p in rt._radar_products_list]
    else:
        from webapp.live import RADAR_LABELS

        site, product = rt.radar.site, rt.radar.product
        products = [(code, RADAR_LABELS.get(code, code)) for code in PRODUCTS
                    if rt.radar.availability.get(code, True)]

    def distance(row):
        return haversine_km(*here, row["lat"], row["lon"])

    for code, label in products:
        yield Command(f"product:{code}", f"Radar {label}", "Radar product",
                      partial(rt.cmd_radar, "product", code), hint=_current(code == product),
                      keywords=code)
    sites = sorted(rt.radar_sites, key=distance) if here else rt.radar_sites
    for row in sites:
        code = row["site_id"]
        if archive and code in ARCHIVE_UNAVAILABLE_STATIONS:
            continue
        hints = [_current(code == site), _distance(here, row["lat"], row["lon"]) if here else ""]
        yield Command(f"site:{code}", f"{code} {row['name']}".strip(), "Radar site",
                      partial(rt.cmd_radar, "site", code), hint=" · ".join(filter(None, hints)))


def _satellite(rt, archive):
    if archive and rt._sat_unavailable:
        return
    mode, band = (rt._sat_mode, rt._sat_band) if archive else (rt.satellite.mode, rt.satellite.feed.band)
    for key, label in (("conus", "CONUS"), ("meso1", "MESO-1"), ("meso2", "MESO-2")):
        if not archive and key != "conus" and not rt._meso_available.get(int(key[-1])):
            continue
        yield Command(f"satellite:{key}", f"Satellite {label}", "Satellite",
                      partial(rt.cmd_satellite, "mode", key), hint=_current(key == mode), keywords=key)
    for key, label in (("ir", "Infrared (IR)"), ("vis", "Visible (VIS)")):
        yield Command(f"satellite_band:{key}", f"Satellite {label}", "Satellite",
                      partial(rt.cmd_satellite, "band", key), hint=_current(key == band), keywords=key)


def _hazards(rt, archive):
    if archive:
        day, mode = rt._hazard_spc_day, rt._hazard_spc_mode
        active = (rt._hazard_watches, rt._hazard_mds, rt._hazard_nws, rt._hazard_cwa)
    else:
        day, mode = rt.hazards.spc_day, rt.hazards.spc_mode
        feed = rt.hazards.feed
        active = (feed._spc_watches_enabled, feed._spc_mds_enabled, feed._nws_enabled, rt._cwa_visible)
    for value in SPC_DAY_PRODUCTS:
        yield Command(f"spc_day:{value}", f"SPC Day {value}", "SPC",
                      partial(rt.cmd_hazards, "spc_day", value), hint=_current(value == day))
    for key in SPC_DAY_PRODUCTS.get(day, ()):
        yield Command(f"spc_product:{key}", f"SPC Day {day} {SPC_LABELS[key]}", "SPC",
                      partial(rt.cmd_hazards, "spc_mode", "" if mode == key else key),
                      hint=_current(key == mode), keywords=f"outlook {key}")
    for (key, label), enabled in zip(
        (("watches", "SPC watches"), ("mds", "SPC mesoscale discussions"),
         ("nws", "NWS warnings"), ("cwa", "NWS CWA borders")), active
    ):
        verb = "Hide" if enabled else "Show"
        yield Command(f"hazard:{key}", f"{verb} {label}", "Hazards",
                      partial(rt.cmd_hazards, key, not enabled), keywords=f"{key} toggle")


def _deploy_points(geojson):
    try:
        features = json.loads(geojson).get("features", [])
    except (ValueError, AttributeError):
        return
    for feature in features or []:
        try:
            geometry = feature["geometry"]
            if geometry["type"] != "Point":
                continue
            lon, lat, *_ = geometry["coordinates"]
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                continue
            rank = (feature.get("properties") or {}).get("rank_abi")
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        yield lat, lon, rank


def register(shell, rt, *, hosted):
    archive = shell.mode == "archive"
    data = None if archive or hosted or runtime_flags.FLAGS.disable_deploy_locs else rt._deploy_locs_geojson
    deploy_points = tuple(_deploy_points(data)) if data else ()

    def commands() -> Iterable[Command]:
        vehicles = rt.live_vehicles.vehicles.copy()
        own = vehicles.get(getattr(rt, "vehicle_id", "") or config.VEHICLE_ID)
        here = (own.lat, own.lon) if own else None
        yield from _satellite(rt, archive)
        yield from _hazards(rt, archive)
        for vid in sorted(vehicles):
            if vid not in rt.hidden_vehicles:
                yield Command(f"vehicle_center:{vid}", f"Center on {vid}", "Vehicle",
                              partial(rt.cmd_vehicles, "focus", vid))
                if rt.vehicles.own_id not in vehicles or vid == rt.vehicles.own_id:
                    yield Command(f"vehicle_follow:{vid}", f"Follow {vid}", "Vehicle",
                                  partial(rt.cmd_vehicles, "follow", vid, True))

        origin = here or (config.HOME_LAT, config.HOME_LON)
        cos_lat = math.cos(math.radians(origin[0]))
        nearest = nsmallest(5, deploy_points,
                            key=lambda p: (p[0] - origin[0]) ** 2 + ((p[1] - origin[1]) * cos_lat) ** 2)
        for lat, lon, rank in nearest:
            title = "Deployment location" if rank is None else f"Deployment location, ABI rank {rank}"
            yield Command(f"deploy:{lat:.4f},{lon:.4f}", title, "Deploy location",
                          partial(focus_deploy, lat, lon), keywords="deploy nearest prev locs",
                          hint=f"{_distance(origin, lat, lon)} · {lat:.4f}, {lon:.4f}")
        yield from _radar(rt, archive, here)

    def focus_deploy(lat, lon):
        rt.cmd_deploy_locs("visible", True)
        rt.hub.publish("stormFlyTo", [lat, lon, 12])

    shell.palette.add_provider("map", commands)
