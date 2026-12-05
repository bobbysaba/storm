"""The keyboard shortcut table, apart from Qt: ``ui/shortcuts.py`` binds it for
the desktop window and the browser shell (webapp/) binds the same rows.

``SHORTCUTS`` is the only place keys are assigned. Each entry names the modes it
applies to (``live`` or ``archive``), so Space and ``[`` / ``]`` mean radar loop
and frame step in live modes but playback and step in ARCHIVE, with no key bound
twice. Keys are written as Qt's portable text ("Ctrl+Shift+Z", "Esc", "Left").
"""
from __future__ import annotations

from dataclasses import dataclass

LIVE = "live"
ARCHIVE = "archive"
BOTH = frozenset({LIVE, ARCHIVE})


@dataclass(frozen=True)
class Shortcut:
    action: str
    keys: tuple[str, ...]          # portable text; the first is shown
    label: str
    group: str
    modes: frozenset = BOTH


SHORTCUTS: tuple[Shortcut, ...] = (
    # layers and drawers
    Shortcut("radar", ("R",), "Radar", "Layers"),
    Shortcut("satellite", ("S",), "Satellite", "Layers"),
    Shortcut("hazards", ("H",), "Hazards", "Layers"),
    Shortcut("surface", ("O",), "Surface obs", "Layers", frozenset({LIVE})),
    Shortcut("vehicles", ("V",), "Vehicles", "Layers"),
    # map tools
    Shortcut("sounding", ("K",), "Sounding mode", "Map tools"),
    Shortcut("measure", ("M",), "Measure", "Map tools"),
    Shortcut("annotate", ("N",), "Annotate", "Map tools"),
    Shortcut("escape", ("Esc",), "Exit map mode / close drawer", "Map tools"),
    # storm track (archive): the editing keys act only while TRACK is open
    Shortcut("track", ("T",), "Storm track", "Storm track", frozenset({ARCHIVE})),
    Shortcut("track_point_at_marker", ("P",), "Track point at the marker", "Storm track",
             frozenset({ARCHIVE})),
    Shortcut("track_delete", ("Delete", "Backspace"), "Delete selected track point", "Storm track",
             frozenset({ARCHIVE})),
    Shortcut("track_undo", ("Ctrl+Z",), "Undo track edit", "Storm track", frozenset({ARCHIVE})),
    Shortcut("track_redo", ("Ctrl+Shift+Z",), "Redo track edit", "Storm track", frozenset({ARCHIVE})),
    # radar loop (live) / playback (archive)
    Shortcut("loop", ("Space",), "Play / pause radar loop", "Playback", frozenset({LIVE})),
    Shortcut("frame_prev", ("[",), "Previous radar frame", "Playback", frozenset({LIVE})),
    Shortcut("frame_next", ("]",), "Next radar frame", "Playback", frozenset({LIVE})),
    Shortcut("play", ("Space",), "Play / pause playback", "Playback", frozenset({ARCHIVE})),
    Shortcut("step_back", ("Left", "[", "A"), "Step back", "Playback", frozenset({ARCHIVE})),
    Shortcut("step_forward", ("Right", "]", "D"), "Step forward", "Playback", frozenset({ARCHIVE})),
    Shortcut("skip_start", ("Home",), "Jump to start", "Playback", frozenset({ARCHIVE})),
    Shortcut("skip_end", ("End",), "Jump to end", "Playback", frozenset({ARCHIVE})),
    # app
    Shortcut("palette", ("Ctrl+K",), "Command palette", "App"),
    Shortcut("case_open", ("Ctrl+O",), "Open case package", "App", frozenset({ARCHIVE})),
    Shortcut("case_export", ("Ctrl+Shift+E",), "Export case package", "App", frozenset({ARCHIVE})),
    Shortcut("studio", ("Ctrl+Shift+V",), "Video Studio", "App", frozenset({ARCHIVE})),
    Shortcut("screenshot", ("Ctrl+S",), "Save map screenshot", "App"),
    Shortcut("help", ("?",), "Show / hide this list", "App"),
    Shortcut("debug", ("Ctrl+D",), "Debug panel", "App"),
    Shortcut("error_log", ("Ctrl+E",), "Error log", "App"),
)

GROUPS = ("Layers", "Map tools", "Storm track", "Playback", "App")

_MODIFIERS = ("ctrl+", "alt+", "meta+")
_ALIASES = {"escape": "esc", "del": "delete", "return": "enter"}


def for_mode(mode: str) -> list[Shortcut]:
    return [s for s in SHORTCUTS if mode in s.modes]


def types_text(keys: str) -> bool:
    """True for keys a text input would consume (switched off while typing)."""
    k = keys.lower()
    return k != "esc" and not any(m in k for m in _MODIFIERS)


def normalize(keys: str) -> str:
    """One spelling per key ("ctrl+shift+z", with modifiers in a fixed order),
    so two rows that mean the same key are caught."""
    parts = [p.strip().lower() for p in keys.split("+") if p.strip()] or [keys.lower()]
    if keys.endswith("++"):          # the "+" key itself
        parts = [p.strip().lower() for p in keys[:-2].split("+") if p.strip()] + ["+"]
    key = parts[-1]
    mods = sorted(set(parts[:-1]), key=("ctrl", "alt", "shift", "meta").index)
    return "+".join(mods + [_ALIASES.get(key, key)])


def check_unique() -> None:
    """A key may mean only one action in a mode."""
    for mode in (LIVE, ARCHIVE):
        seen: dict[str, str] = {}
        for s in for_mode(mode):
            for key in s.keys:
                norm = normalize(key)
                if norm in seen:
                    raise ValueError(f"{key!r} bound to both {seen[norm]} and {s.action} in {mode}")
                seen[norm] = s.action


check_unique()
