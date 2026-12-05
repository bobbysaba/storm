"""The viewer's radar: one site's recent scans of each product, turned into the
textures the map page's WebGL layer draws (ui/map/radar_gl.py). The server does
that once per scan, whoever is looking; each browser does the drawing.

The board itself now lives in ``session/radar.py`` so both ``web/`` and
``webapp/`` share it; this module keeps the viewer's product list and
``start_radar``."""
import logging

from data.radar.feed import RadarFeed
from data.radar.radar_decoder import decode_nexrad_l3
from session.radar import (
    COMPRESS_LEVEL, FRAMES, KEEP, REFLECTIVITY, WINDOW,
    RadarBoard as _SessionRadarBoard, drawable, masked, prepare,
)
from web.hub import Hub

log = logging.getLogger(__name__)

# the desktop's live products under its names for them, reflectivity first so
# it is there to mask the rest.  Velocity is N0G, 0.5 deg like the others: the
# desktop asks for N0U and gets what the catalog has instead, NBU at 1.8 deg.
PRODUCTS = ((REFLECTIVITY, "REFLECTIVITY (SR)"), ("N0G", "VELOCITY"),
            ("N0C", "CORR COEFF"), ("N0K", "SPEC DIFF PHASE"))


class RadarBoard(_SessionRadarBoard):
    """``session.radar.RadarBoard`` wired to ``web.radar.decode_nexrad_l3``."""

    def __init__(self, hub: Hub, positions_at=lambda when: {}):
        super().__init__(hub, positions_at, decode=lambda s, p, r: decode_nexrad_l3(s, p, r))


def start_radar(site: str, hub: Hub, positions_at) -> tuple[RadarBoard, RadarFeed]:
    """Follow one site, starting with the scans the loop needs."""
    board = RadarBoard(hub, positions_at)
    feed = RadarFeed(backfill=FRAMES)
    feed.new_data.connect(board.on_data)
    feed.fetch_error.connect(lambda why: log.warning("radar: %s", why))
    feed.set_site(site)
    feed.set_products([code for code, _ in PRODUCTS])
    feed.start()
    return board, feed
