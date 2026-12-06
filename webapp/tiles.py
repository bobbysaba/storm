"""The map's local tile files over HTTP, in place of the desktop's
``ui/map/tile_scheme_handler.py`` (QtWebEngine's ``storm://`` scheme).

Same addresses, so the one map page asks for them the same way:
``/tiles/z/x/y.pbf`` (the base map), ``/nlcdtiles/z/x/y.png`` (LANDCOVER),
``/satellitetiles/z/x/y.jpg`` (the SAT base map) and
``/contourtiles/KEY/z/x/y.pbf`` (a contour source's own tiles, from .mbtiles or
.pmtiles files registered with ``set_contour_tiles``).
"""
import logging
from contextlib import closing
import threading
import zlib
from pathlib import Path
from urllib.parse import unquote

from core import mbtiles, pmtiles

log = logging.getLogger(__name__)

PBF = "application/x-protobuf"
# a tile set can be replaced by a download, so a browser asks again after a while
CACHE = "public, max-age=300"

# (route prefix, file, content type, extension, what a missing tile is)
_SETS = (
    ("/tiles/", "storm.mbtiles", PBF, ".pbf", "empty"),
    ("/nlcdtiles/", "storm_nlcd.mbtiles", "image/png", ".png", "missing"),
    ("/satellitetiles/", "satellite.mbtiles", "image/jpeg", ".jpg", "missing"),
)


def _gunzip(data: bytes) -> bytes:
    try:
        return zlib.decompress(data, 32 + zlib.MAX_WBITS)
    except zlib.error:
        return data     # not gzipped


def _zxy(parts: list[str], ext: str) -> tuple[int, int, int] | None:
    try:
        z, x, y = int(parts[0]), int(parts[1]), int(parts[2].removesuffix(ext))
    except (IndexError, ValueError):
        return None
    return (z, x, y) if 0 <= z <= 30 and 0 <= x < (1 << z) and 0 <= y < (1 << z) else None


class Tiles:
    """Answers tile requests. ``get`` is what ``app.get`` returns for one:
    (status, body, content type, cache) or None when the path isn't a tile's."""

    def __init__(self, tiles_dir: Path, static_dir: Path):
        self.dir = Path(tiles_dir)
        self.static = Path(static_dir)
        self._lock = threading.Lock()
        self._contours: dict[str, str | pmtiles.PMTilesFile] = {}

    def set_contour_tiles(self, key: str, path: str) -> None:
        key, path = str(key or "").strip(), str(path or "").strip()
        if not key or not path:
            return
        tiles: str | pmtiles.PMTilesFile = path
        if path.endswith(".pmtiles"):
            try:
                tiles = pmtiles.PMTilesFile(path)
            except (OSError, pmtiles.PMTilesError) as error:
                log.warning("can't read %s: %s", path, error)
                return
        with self._lock:
            self._contours[key] = tiles

    def get(self, path: str):
        for prefix, name, ctype, ext, missing in _SETS:
            if path.startswith(prefix):
                return self._set(path[len(prefix):], self.dir / name, ctype, ext, missing)
        if path.startswith("/contourtiles/"):
            return self._contour(path[len("/contourtiles/"):])
        if path.startswith("/fonts/"):
            return self._glyphs(path[len("/fonts/"):])
        return None

    def _set(self, rest: str, file: Path, ctype: str, ext: str, missing: str):
        zxy = _zxy(rest.split("/"), ext)
        if zxy is None:
            return 400, b"bad tile", "text/plain", "no-store"
        if not mbtiles.usable(str(file)):
            return self._gone(missing, ctype)
        try:
            data = self._read(str(file), *zxy)
        except Exception as error:
            log.warning("Could not read %s tile %d/%d/%d: %s", file, *zxy, error)
            return 500, b"could not read tile database", "text/plain", "no-store"
        if data is None:
            return self._gone(missing, ctype)
        return 200, _gunzip(data) if ctype == PBF else data, ctype, CACHE

    @staticmethod
    def _gone(missing: str, ctype: str):
        # an empty protobuf is a tile with nothing in it, which MapLibre skips
        # quietly; an image that isn't there is a 404
        if missing == "empty":
            return 200, b"", ctype, CACHE
        return 404, b"not found", "text/plain", "no-store"

    @staticmethod
    def _read(file: str, z: int, x: int, y: int) -> bytes | None:
        with closing(mbtiles.connect(file)) as conn:
            row = conn.execute(
                "SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? AND tile_row=?",
                (z, x, (1 << z) - 1 - y),       # MBTiles rows count from the south (TMS)
            ).fetchone()
        return bytes(row[0]) if row else None

    def _contour(self, rest: str):
        parts = rest.split("/")
        zxy = _zxy(parts[1:], ".pbf")
        if zxy is None:
            return 400, b"bad tile", "text/plain", "no-store"
        with self._lock:
            tiles = self._contours.get(unquote(parts[0]))
        data = None
        try:
            if isinstance(tiles, pmtiles.PMTilesFile):
                data = tiles.tile(*zxy)
            elif tiles:
                data = self._read(tiles, *zxy)
                data = _gunzip(data) if data else None
        except Exception as error:
            log.warning("contour tile %s: %s", rest, error)
        return 200, data or b"", PBF, CACHE

    def _glyphs(self, rest: str):
        """The map's own glyph ranges, asked for directly under /fonts/. A
        range with no file is an empty one, which MapLibre skips."""
        try:
            file = (self.static / "fonts" / rest).resolve()
            file.relative_to((self.static / "fonts").resolve())
        except (ValueError, OSError):
            return 404, b"not found", "text/plain", "no-store"
        if file.suffix != ".pbf":
            return 404, b"not found", "text/plain", "no-store"
        try:
            return 200, file.read_bytes(), PBF, CACHE
        except OSError:
            return 200, b"", PBF, CACHE
