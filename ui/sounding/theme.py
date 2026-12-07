
import math

_FIG_BG    = "#0a0a0f"
_AX_BG     = "#0f0f1a"
_BORDER    = "#2a2a40"
_ACCENT    = "#ff6b35"
_TEXT      = "#e8eaf0"
_MUTED     = "#666688"
_HDR_CLR   = "#b8b8d8"   # bright table row/column headers

_TEMP_CLR   = "#ff6b6b"
_DEWP_CLR   = "#3ddc84"
_BARB_CLR   = "#aaaacc"
_PARCEL_CLR  = "#ffffff"
_VTEMP_CLR   = "#ffaa88"
_VPARCEL_CLR = "#ff3366"    # virtual-temperature parcel trace
_EIL_CLR    = "#00e676"
_RM_CLR     = "#ff6b6b"
_LM_CLR     = "#4fc3f7"
_OBS_MOTION_CLR = "#FFD400"   # observed storm motion (archive storm track)

# the line style of each source drawn as a comparison
_SOURCE_LS     = {"obs": "-",       "hrrr": "--",       "provider": ":",
                  "retrieval": "-.", "uas": (0, (5, 1, 1, 1))}

_HODO_LAYERS = [
    ("#ff8585", 0,  3),
    ("#ffe45c", 3,  6),
    ("#70d7ff", 6,  9),
    ("#c0c0d6", 9, 99),
]


def _threshold_color(thresholds: dict[str, list], key: str, value) -> str | None:
    """The colour of the highest of *thresholds[key]* that *value* reaches,
    or None (no table for *key*, or no finite value)."""
    steps = thresholds.get(key)
    if not steps or value is None or not math.isfinite(value):
        return None
    color = steps[0][1]
    for threshold, c in steps:
        if value >= threshold:
            color = c
    return color
