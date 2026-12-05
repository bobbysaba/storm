"""Serve local sounding plots using the same MetPy renderer as the desktop."""
import json
import logging
import math
import threading
from collections import OrderedDict
from datetime import datetime, timezone
from functools import lru_cache
from io import BytesIO
from uuid import uuid4

from ui.sounding.params import _key_params

log = logging.getLogger(__name__)
_render_lock = threading.Lock()
MAX_SETS = 24


@lru_cache(maxsize=24)
def _plot(primary, comparisons):
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    from ui.sounding.plots import SoundingPlotsMixin
    from ui.sounding.theme import _FIG_BG

    renderer = SoundingPlotsMixin()
    renderer._fig = Figure(figsize=(8, 6.5), dpi=150, facecolor=_FIG_BG)
    renderer._eil_base_p = renderer._eil_top_p = renderer._observed_motion = None
    renderer._draw_skewt(primary.sounding, [(slot.sounding, slot.source) for slot in comparisons],
                         rect=(0.09, 0.085, 0.80, 0.87), barb_x=1.08)
    image = BytesIO()
    FigureCanvasAgg(renderer._fig).print_png(image)
    bbox = renderer._skewt_ax.get_position()
    return image.getvalue(), {
        "area": [bbox.x0, 1 - bbox.y1, bbox.x1, 1 - bbox.y0],
        "pressure": list(renderer._skewt_ax.get_ylim()),
    }


class _Slot:
    def __init__(self, sounding, source):
        self.sounding = sounding
        self.source = source


class SoundingPlots:
    def __init__(self):
        self._sets = OrderedDict()
        self._lock = threading.Lock()

    def add(self, sset, *, compare=False, available=None, primary=None):
        items = tuple(_Slot(snd, sset.source) for snd in sset.soundings)
        token = uuid4().hex
        with self._lock:
            self._sets[token] = items
            while len(self._sets) > MAX_SETS:
                self._sets.popitem(last=False)
        return {
            "id": token, "compare": compare, "primary": primary,
            "title": sset.label or sset.station_name or sset.station_id or sset.source.upper(),
            "source": sset.source, "available": available or {},
            "initialSlot": max(0, len(items) - 1) if sset.is_time_series else 0,
            "soundings": [self._describe(item.sounding) for item in items],
        }

    @staticmethod
    def _describe(snd):
        try:
            params = {key: float(value) if value is not None and math.isfinite(value) else None
                      for key, value in _key_params(snd).items()}
        except Exception:
            params = {}
        return {
            "label": snd.label, "time": snd.valid_time.isoformat() if snd.valid_time else "",
            "lat": snd.lat if snd.lat is not None and math.isfinite(snd.lat) else None,
            "lon": snd.lon if snd.lon is not None and math.isfinite(snd.lon) else None,
            "params": params,
        }

    def get(self, query, *, metadata=False):
        token = query("id")
        comparison_ids = tuple(dict.fromkeys((query("compare") or "").split(",")))
        try:
            index = int(query("slot"))
            with self._lock:
                items = self._sets[token]
                if not 0 <= index < len(items):
                    raise IndexError
                primary = items[index]
                sets = [self._sets[key] for key in comparison_ids if key and key != token]
        except (KeyError, IndexError, TypeError, ValueError):
            return 404, b"Sounding unavailable", "text/plain", "no-store"

        epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)

        def time(slot):
            return (slot.sounding.valid_time or epoch).timestamp()

        comparisons = tuple(min(items, key=lambda slot: abs(time(slot) - time(primary)))
                            for items in sets if items)
        try:
            with _render_lock:
                image, geometry = _plot(primary, comparisons)
        except Exception:
            log.exception("Could not render sounding")
            return 500, b"Could not render sounding", "text/plain", "no-store"
        if metadata:
            snd = primary.sounding
            columns = (snd.pressure, snd.temperature, snd.dewpoint,
                       snd.wind_speed * 1.94384, snd.wind_direction, snd.height)
            levels = [[round(float(value), 2) if math.isfinite(value) else None for value in row]
                      for row in zip(*columns) if math.isfinite(row[0]) and row[0] > 0]
            body = json.dumps({**geometry, "levels": levels}).encode()
            return 200, body, "application/json", "private, max-age=3600"
        return 200, image, "image/png", "private, max-age=3600"
