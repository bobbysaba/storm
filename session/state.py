"""Last-session view, saved per launch mode (the store's ``session/<mode>``).

Each control's ``save_state()`` dict is stored as JSON under the mode it ran
in, so ARCHIVE never inherits live layers and VEHICLE never inherits MONITOR's.
Settings that already persist on their own (window geometry, pins, drawer mode,
text scale, layer order, NWS filters) are not repeated here.

The store is anything with ``get(key, default)``, ``set(key, value)`` and
``remove(key)``: the server's ``SettingsStore`` (webapp/store.py), or the
desktop's ``QSettings`` through ``ui/session_state.py``. The value is a JSON
string either way, so the two stores hold the same thing.
"""
import json
import logging

from core.modes import ARCHIVE, MODES, MONITOR, VEHICLE, VIEWER, mode_key  # noqa: F401 (re-exported)

log = logging.getLogger(__name__)

_PREFIX = "session/"

# layer and drawer keys as STORM 2.x saved them (here, in the layer order
# and in the drawer pins)
RENAMED_KEYS = {"sfcoa": "contours"}


def renamed(keys) -> list:
    return [RENAMED_KEYS.get(k, k) for k in keys]


def load(mode: str, store) -> dict:
    raw = store.get(_PREFIX + mode, "")
    if not raw:
        return {}
    try:
        state = json.loads(raw)
    except ValueError:
        log.warning("ignoring unreadable saved session for %s", mode)
        return {}
    if not isinstance(state, dict):
        return {}
    for old, new in RENAMED_KEYS.items():
        if old in state:
            state.setdefault(new, state.pop(old))
    if isinstance(state.get("drawers"), list):
        state["drawers"] = renamed(state["drawers"])
    return state


def save(mode: str, state: dict, store) -> None:
    store.set(_PREFIX + mode, json.dumps(state, sort_keys=True))


def clear(mode: str, store) -> None:
    store.remove(_PREFIX + mode)
