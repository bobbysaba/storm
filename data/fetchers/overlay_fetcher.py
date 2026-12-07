"""Fetch and normalize GeoJSON from configured overlay sources."""
from __future__ import annotations

import json
import logging
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from data.sources import Source

log = logging.getLogger(__name__)

_HEADERS = {"User-Agent": "Mozilla/5.0 STORM/1.0", "Accept": "application/geo+json, application/json"}
_GEOMETRIES = {"Point", "MultiPoint", "LineString", "MultiLineString", "Polygon",
               "MultiPolygon", "GeometryCollection"}


class OverlayError(RuntimeError):
    pass


def feature_collection(data) -> dict:
    """A GeoJSON FeatureCollection, Feature or bare geometry as a
    FeatureCollection; anything else raises OverlayError."""
    if not isinstance(data, dict):
        raise OverlayError("not GeoJSON (expected an object)")
    kind = data.get("type")
    if kind == "FeatureCollection" and isinstance(data.get("features"), list):
        return data
    if kind == "Feature":
        return {"type": "FeatureCollection", "features": [data]}
    if kind in _GEOMETRIES:
        return {"type": "FeatureCollection",
                "features": [{"type": "Feature", "geometry": data, "properties": {}}]}
    raise OverlayError(f"not GeoJSON (type {kind!r})")


def fetch_overlay(source: Source) -> dict:
    """One overlay source's GeoJSON as a FeatureCollection."""
    if source.fetch is not None:
        return feature_collection(source.fetch())
    url, headers = source.request(source.url)
    req = Request(url, headers={**_HEADERS, **headers})
    try:
        with urlopen(req, timeout=30, context=source.ssl_context(source.url)) as resp:
            raw = resp.read()
    except HTTPError as exc:
        raise OverlayError(f"HTTP {exc.code} from {source.url}") from None
    except URLError as exc:
        raise OverlayError(f"network error from {source.url}: {exc.reason}") from None
    try:
        data = json.loads(raw.decode("utf-8-sig", errors="replace"))
    except ValueError:
        raise OverlayError(f"{source.url} is not JSON") from None
    return feature_collection(data)


def publish_overlays(hub, sources) -> None:
    """Fetch each overlay source and send it to the map page. Blocks on the
    network, so it runs on its own thread; a source that fails is logged and
    left off."""
    for source in sources:
        try:
            geojson = json.dumps(fetch_overlay(source))
        except Exception as exc:  # noqa: BLE001 - a code provider's fetch() can raise anything
            log.warning("overlay %s: %s", source.id, exc)
            continue
        hub.publish("stormSetSourceOverlay", [source.id, geojson, json.dumps(source.style)],
                    key=f"overlay:{source.id}")
        hub.status("source_toggle", {"id": source.id, "enabled": True}, key=f"source_toggle:{source.id}")
