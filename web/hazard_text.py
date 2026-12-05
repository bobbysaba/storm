"""The text behind a clicked hazard, for browsers.

Each hazard the server sends is tagged with a key, and a browser asks for text
by that key alone: it only looks up a hazard the server already holds, so
nothing a browser sends goes into a fetch. A product is fetched once for all
visitors and kept briefly.
"""
import hashlib
import json
import logging
import threading
import time

from data.hazards import discussion

log = logging.getLogger(__name__)

KEEP_S = 120          # as often as the active hazards are polled
RETRY_S = 20          # after a failed fetch
FAILED = "Couldn't load this text. Try again in a moment."

# the map source each hazard layer's features are clicked on (spc: any outlook)
SOURCES = {"spc": "spc-cat", "mds": "spc-mds", "watches": "spc-watches", "nws": "nws-warnings"}


class _Product:
    def __init__(self, title: str, kind: str, identifier: str):
        self.title, self.kind, self.identifier = title, kind, identifier
        self.lock = threading.Lock()            # one fetch at a time
        self.text = ""
        self.until = 0.0
        self.archive_stamp = None


class HazardText:
    def __init__(self, fetch=discussion.fetch_text, clock=time.monotonic):
        self._fetch, self._clock = fetch, clock
        self._lock = threading.Lock()
        self._layers: dict[str, dict[str, _Product]] = {}

    def tag(self, layer: str, collections: list[str], spc_day: int = 1) -> list[str]:
        """The layer's GeoJSON strings with text_key and text_tab added to each
        feature that has text. They replace what the layer held."""
        with self._lock:
            held = self._layers.get(layer, {})
        found: dict[str, _Product] = {}
        tagged = []
        for collection in collections:
            data = json.loads(collection)
            for feature in data.get("features", []):
                props = feature.get("properties") or {}
                feature["properties"] = props
                for title, kind, identifier in discussion.targets(
                        {"source": SOURCES[layer], "properties": props}, spc_day):
                    key = f"{kind}-{hashlib.sha256(identifier.encode()).hexdigest()[:16]}"
                    # an outlook keeps its key from one issuance to the next, so
                    # new polygons mean its text is fetched again
                    keep = None if layer == "spc" else held.get(key)
                    found.setdefault(key, keep or _Product(title, kind, identifier))
                    props["text_key"] = key
                    props["text_tab"] = discussion.short_title(title)
            tagged.append(json.dumps(data, separators=(",", ":")))
        with self._lock:
            self._layers[layer] = found
        return tagged

    def clear(self) -> None:
        """Hold nothing, and so no text fetched before now."""
        with self._lock:
            self._layers = {}

    def get(self, key: str, archive_stamp: str | None = None) -> dict | None:
        """{"title", "text"} for a held hazard, fetching if needed (blocking);
        None for a key the server doesn't hold."""
        with self._lock:
            product = next((held[key] for held in self._layers.values() if key in held), None)
        if product is None:
            return None
        with product.lock:
            stamp = archive_stamp if product.kind in ("swo", "watch") else None
            if self._clock() >= product.until or stamp != product.archive_stamp:
                identifier = f"{product.identifier}|{stamp}" if stamp else product.identifier
                if archive_stamp is None:
                    text = self._fetch(product.kind, identifier)
                else:
                    text = self._fetch(product.kind, identifier, archive=True)
                product.archive_stamp = stamp
                keep = KEEP_S
                if text.startswith("Failed to load discussion"):
                    # the reason is for the log, not the public
                    log.warning("hazard text %s: %s", product.title, " ".join(text.split()))
                    text, keep = FAILED, RETRY_S
                product.text = discussion.reflow(text)
                product.until = self._clock() + keep
            return {"title": product.title, "text": product.text}
