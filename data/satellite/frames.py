"""What the desktop's live satellite (data/fetchers/satellite_fetcher.py) and
the web server's (data/satellite/feed.py) share. Plain Python."""
from bisect import bisect_right
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

MAX_FRAMES      = 10
# MESO frames past the newest MAX_FRAMES are thinned to one per MESO_THIN_STRIDE_S
# and kept for MESO_KEEP_S, so a synced radar loop (~35 min) still finds a frame.
# IEM has no TIME dimension, so these can only come from frames polled earlier.
MESO_THIN_STRIDE_S = 5 * 60
MESO_KEEP_S        = 40 * 60


def thin_meso_frames(frames: list, stride_s: float = MESO_THIN_STRIDE_S) -> list:
    """Keep the newest MAX_FRAMES frames, plus older ones at least ``stride_s``
    apart, up to MESO_KEEP_S behind the newest.

    Older frames are picked walking forward from the oldest, so calling this
    after every new frame keeps the same ones instead of re-picking them.
    """
    if len(frames) <= MAX_FRAMES:
        return list(frames)
    recent = frames[-MAX_FRAMES:]
    newest = recent[-1].timestamp
    kept_older = []
    for f in frames[:-MAX_FRAMES]:
        if (newest - f.timestamp).total_seconds() > MESO_KEEP_S:
            continue
        if not kept_older or (f.timestamp - kept_older[-1].timestamp).total_seconds() >= stride_s:
            kept_older.append(f)
    return kept_older + recent


LOCAL_MESO_KEEP_S = 30 * 60
LOCAL_MESO_STRIDE_S = 2 * 60
LOCAL_MESO_OLDER_FRAMES = 10
MESO_RADAR_TOLERANCE_S = 180


def local_meso_history(frames: list, radar_times=()) -> list:
    """Keep regular playback history plus the best match for each radar scan."""
    if not frames:
        return []
    newest = frames[-1].timestamp
    window = [frame for frame in frames
              if (newest - frame.timestamp).total_seconds() <= LOCAL_MESO_KEEP_S]
    recent = window[-MAX_FRAMES:]
    first_recent_slot = int(recent[0].timestamp.timestamp()) // LOCAL_MESO_STRIDE_S
    older = {}
    for frame in window[:-MAX_FRAMES]:
        slot = int(frame.timestamp.timestamp()) // LOCAL_MESO_STRIDE_S
        if slot < first_recent_slot:
            older[slot] = frame
    kept = {frame.timestamp: frame
            for frame in list(older.values())[-LOCAL_MESO_OLDER_FRAMES:] + recent}
    times = [frame.timestamp for frame in frames]
    for when in radar_times:
        idx = bisect_right(times, when) - 1
        if idx >= 0 and (when - times[idx]).total_seconds() <= MESO_RADAR_TOLERANCE_S:
            kept[times[idx]] = frames[idx]
    return [kept[when] for when in sorted(kept)]


def strip_ns(el: ET.Element):
    if "}" in el.tag:
        el.tag = el.tag.split("}", 1)[1]
    for child in el:
        strip_ns(child)


def parse_nowcoast_times(root: ET.Element, layer_name: str = "goes_visible_imagery") -> list[str]:
    """Return ISO time strings for a layer from nowCOAST WMS 1.3.0 caps."""
    strip_ns(root)

    def _direct_time(layer_el: ET.Element) -> str:
        for dim in layer_el.findall("Dimension"):
            if (dim.attrib.get("name") or "").lower() == "time":
                return (dim.text or "").strip()
        return ""

    def _walk(layer_el: ET.Element, inherited: str) -> list[str]:
        time_text = _direct_time(layer_el) or inherited
        name_el   = layer_el.find("Name")
        if name_el is not None and (name_el.text or "").strip() == layer_name:
            if time_text:
                return [t.strip() for t in time_text.split(",") if t.strip()]
        for child in layer_el.findall("Layer"):
            result = _walk(child, time_text)
            if result:
                return result
        return []

    cap = root.find("Capability")
    top = cap if cap is not None else root
    for layer in top.findall("Layer"):
        result = _walk(layer, "")
        if result:
            return result
    return []


def parse_time(tstr: str) -> datetime:
    s = (tstr or "").strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(s).astimezone(timezone.utc)
    except Exception:
        return datetime.now(timezone.utc)
