import logging
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import settings
from config import ACCENT_COLOR
from data import endpoints


# where the map opens: [map] in storm.toml
DEFAULT_LAT  = settings.SETTINGS.map.home_lat
DEFAULT_LON  = settings.SETTINGS.map.home_lon
DEFAULT_ZOOM = settings.SETTINGS.map.zoom
_STORM_BASE  = "storm://app"   # base for all asset/tile URLs

TILES_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "tiles", "storm.mbtiles")
)
log = logging.getLogger(__name__)

# the area the shipped optional tile files cover, for files without bounds
_DEFAULT_BOUNDS = (-116.0, 28.0, -82.0, 49.0)


def _tile_bounds(tiles_dir: Path, name: str) -> str:
    """[west, south, east, north] from tiles/<name>'s metadata, as JS."""
    from core import mbtiles
    b = mbtiles.bounds(str(tiles_dir / name)) or _DEFAULT_BOUNDS
    return "[" + ", ".join(f"{v:g}" for v in b) + "]"

STATIC_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "static")
)

_TEMPLATE_PATH = Path(__file__).with_name("map_template.html")

# Without tiles/storm.mbtiles the base map comes over the network from
# OpenFreeMap: the same OpenMapTiles schema (layers, classes, name fields)
# the local file uses, so the style is unchanged. Free, no key; its TileJSON
# carries the OpenStreetMap/OpenMapTiles attribution the map shows.
ONLINE_TILEJSON = endpoints.OPENFREEMAP_TILEJSON


def basemap_source(path: str | Path | None = None) -> str:
    """Use the local MBTiles database when it contains readable tile data."""
    from core import mbtiles

    path = str(TILES_PATH if path is None else path)
    try:
        with closing(mbtiles.connect(path)) as conn:
            row = conn.execute(
                "SELECT zoom_level, tile_column, tile_row, tile_data FROM tiles LIMIT 1"
            ).fetchone()
        if row and isinstance(row[3], bytes) and row[3]:
            return "local"
        log.warning("Local basemap has no tile data: %s", path)
    except (OSError, sqlite3.Error) as error:
        log.info("Local basemap unavailable at %s: %s", path, error)
    return "online"


# default script head when called without explicit server tags
QT_HEAD = ""


def build_map_html(base: str = _STORM_BASE, head: str = QT_HEAD,
                   online_basemap: bool = False, tiles_dir: Path | None = None, *,
                   basemap_notice: bool = True) -> str:
    """Build the full HTML page for the MapLibre map.

    Another host (``webapp/`` or ``web/``) gives the URL its assets are served
    from as ``base``, the script tags that connect the page to it as ``head``,
    and ``online_basemap`` to take the base map from OpenFreeMap whatever
    ``tiles/`` holds. Hosts serving local tiles pass their tile directory.
    """
    tile_path = Path(TILES_PATH) if tiles_dir is None else tiles_dir / "storm.mbtiles"
    local = not online_basemap and basemap_source(tile_path) == "local"
    if local:
        notice = "Some local map tiles could not be loaded from tiles/storm.mbtiles."
        tile_source = f'tiles: ["{base}/tiles/{{z}}/{{x}}/{{y}}.pbf"],'
    else:
        notice = "The online basemap could not be loaded."
        if not online_basemap:
            notice += " Check that tiles/storm.mbtiles is a readable database containing map tiles."
        tile_source = f'url: "{ONLINE_TILEJSON}",'
    template = _TEMPLATE_PATH.read_text(encoding="utf-8")
    return (
        template
        .replace('tiles: ["__TILE_URL__"],', tile_source)
        .replace("__BASEMAP_NOTICE__", notice if basemap_notice else "")
        .replace("__ONLINE_BASEMAP__", "false" if local else "true")
        .replace("__STORM_HEAD__", head)
        .replace("__STORM_BASE__", base)
        .replace("__ACCENT_COLOR__", ACCENT_COLOR)
        .replace("__DEFAULT_LON__", str(DEFAULT_LON))
        .replace("__DEFAULT_LAT__", str(DEFAULT_LAT))
        .replace("__DEFAULT_ZOOM__", str(DEFAULT_ZOOM))
        .replace("__UNITS_MI__", "true" if settings.SETTINGS.units.distance == "mi" else "false")
        .replace("__NLCD_BOUNDS__", _tile_bounds(tile_path.parent, "storm_nlcd.mbtiles"))
        .replace("__SAT_BOUNDS__", _tile_bounds(tile_path.parent, "satellite.mbtiles"))
    )
