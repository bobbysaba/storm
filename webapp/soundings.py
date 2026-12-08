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

from ui import palette as P
from ui.sounding.params import _SCALAR_PARAMS, _THRESHOLDS, _key_params
from ui.sounding.theme import _threshold_color

log = logging.getLogger(__name__)
_render_lock = threading.Lock()
MAX_SETS = 24


@lru_cache(maxsize=24)
def _plot(primary, comparisons):
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    from ui.sounding.plots import SoundingPlotsMixin
    from ui.sounding.theme import _DEWP_CLR, _HODO_LAYERS, _TEMP_CLR

    renderer = SoundingPlotsMixin()
    renderer._plot_background = P.BG_HOVER_3
    renderer._plot_border = P.BORDER_SOFT
    renderer._plot_label = P.TEXT_SECONDARY
    renderer._figure_background = P.BG_PANEL
    renderer._fig = Figure(figsize=(7.5, 4.5), dpi=200, facecolor=P.BG_PANEL)
    renderer._eil_base_p = renderer._eil_top_p = None
    renderer._observed_motion = primary.motion and (primary.motion.u_ms, primary.motion.v_ms)
    renderer._draw_skewt(primary.sounding, [(slot.sounding, slot.source) for slot in comparisons],
                         rect=(0.085, 0.11, 0.515, 0.79), barb_x=1.10,
                         hodograph_rect=(0.68, 0.37, 0.30, 0.50))
    fig = renderer._fig
    fig.text(0.085, 0.94, "Skew-T / log-p", color=P.TEXT_BRIGHT, fontsize=10, weight="bold")
    fig.text(0.50, 0.94, "Temperature", color=_TEMP_CLR, fontsize=8, ha="right")
    fig.text(0.60, 0.94, "Dewpoint", color=_DEWP_CLR, fontsize=8, ha="right")
    fig.text(0.68, 0.94, "Hodograph", color=P.TEXT_BRIGHT, fontsize=10, weight="bold")
    fig.text(0.98, 0.94, "kt", color=P.TEXT_SECONDARY, fontsize=8, ha="right")
    for i, (label, (color, _, _)) in enumerate(zip(("0–3", "3–6", "6–9", "9+"), _HODO_LAYERS)):
        fig.text(0.68 + 0.08 * i, 0.32, label, color=color, fontsize=8)
    fig.text(0.68, 0.28, "Height above ground (km)", color=P.TEXT_SECONDARY, fontsize=8)
    image = BytesIO()
    FigureCanvasAgg(renderer._fig).print_png(image)
    bbox = renderer._skewt_ax.get_position()
    return image.getvalue(), {
        "area": [bbox.x0, 1 - bbox.y1, bbox.x1, 1 - bbox.y0],
        "pressure": list(renderer._skewt_ax.get_ylim()),
    }


class _Slot:
    def __init__(self, sounding, source, motion=None):
        self.sounding = sounding
        self.source = source
        self.motion = motion    # the archive storm track's StormMotion, or None


class SoundingPlots:
    def __init__(self):
        self._sets = OrderedDict()
        self._lock = threading.Lock()

    def add(self, sset, *, compare=False, available=None, primary=None, motion=None):
        """*motion*: the observed storm motion, drawn on the hodograph and
        used for the SRH obs column; it is the one when the window opened."""
        items = tuple(_Slot(snd, sset.source, motion) for snd in sset.soundings)
        token = uuid4().hex
        with self._lock:
            self._sets[token] = items
            while len(self._sets) > MAX_SETS:
                self._sets.popitem(last=False)
        return {
            "id": token, "compare": compare, "primary": primary,
            "title": sset.label or sset.station_name or sset.station_id or sset.source.upper(),
            "source": sset.source, "available": available or {},
            # observed sets open on the latest, HRRR on the analysis (F0)
            "initialSlot": max(0, len(items) - 1) if sset.is_time_series else next(
                (i for i, item in enumerate(items) if item.sounding.slot_offset == 0), 0),
            "scalars": [[key, label, unit] for key, label, unit, _ in _SCALAR_PARAMS],
            "soundings": [self._describe(item.sounding, motion) for item in items],
        }

    @staticmethod
    def _describe(snd, motion=None):
        try:
            params = {key: float(value) if value is not None and math.isfinite(value) else None
                      for key, value in _key_params(snd, motion).items()}
        except Exception:
            params = {}
        # the Qt window's colors: the threshold reached, else the row's own color
        defaults = {key: color for key, _, _, color in _SCALAR_PARAMS}
        colors = {key: _threshold_color(_THRESHOLDS, key, value) or defaults.get(key)
                  for key, value in params.items() if value is not None}
        return {
            "label": snd.label, "offset": snd.slot_offset,
            "colors": {key: color for key, color in colors.items() if color},
            "time": snd.valid_time.isoformat() if snd.valid_time else "",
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
