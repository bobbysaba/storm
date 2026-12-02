"""The desktop map's radar layer: puts a rendered scan (ui/map/radar_overlay.py)
or a WebGL payload (ui/map/radar_gl.py) on the map widget."""
import logging
from typing import Optional

from PyQt6.QtCore import QObject

from core.radar_scan import RadarScan
from ui.map import radar_overlay as ro

log = logging.getLogger(__name__)


class RadarOverlay(QObject):
    """
    Manages the radar image overlay on the MapLibre map.

    Works by:
    1. Converting RadarScan data → RGBA PNG (ro.render_scan_to_png)
    2. Handing the PNG to the storm:// scheme handler (base64 fallback)
    3. Injecting into MapLibre as an image source with known lat/lon bounds
    4. Adding a raster layer that displays the image

    The overlay is updated in-place when new scans arrive.
    """

    LAYER_ID  = "radar-overlay"
    SOURCE_ID = "radar-image"

    def __init__(self, map_widget, parent=None):
        super().__init__(parent)
        self._map = map_widget
        self._active = False
        self._hidden = False
        self._current_scan: Optional[RadarScan] = None
        self._grid_size = int(ro.RENDER_GRID_SIZE)
        self._adaptive_grid = ro.ADAPTIVE_RENDER_GRID
        self._gl_active = False
        self._fast_render_streak = 0
        self._slow_render_streak = 0

    def update(self, scan: RadarScan, mask_scan: RadarScan | None = None):
        """render and display a new radar scan (synchronous, for loop playback)."""
        self._current_scan = scan

        from ui.map import radar_gl  # noqa: PLC0415
        if radar_gl.enabled() and radar_gl.supports(scan, mask_scan):
            try:
                self.inject_gl(radar_gl.build_payload(scan))
                return
            except Exception as e:
                log.error("[RadarOverlay] GPU payload failed, using PNG: %s", e, exc_info=True)

        try:
            png_bytes, bounds, elapsed_ms = ro.render_scan_to_png(
                scan, self._grid_size, mask_scan=mask_scan
            )
        except Exception as e:
            log.error("[RadarOverlay] render failed: %s", e, exc_info=True)
            return

        self.inject(png_bytes, bounds)
        self._maybe_adjust_grid(elapsed_ms)
        log.info("[RadarOverlay] updated with %s (grid=%d)", scan.label, self._grid_size)

    def clear(self):
        """Visually clear the radar without destroying the MapLibre source (avoids render deadlocks)."""
        self.hide(transient=False)
        self._active = False
        self._hidden = False
        self._current_scan = None

    def hide(self, transient: bool = True):
        """
        Hide the overlay instantly by forcing 0 opacity and pushing a 1x1 transparent PNG.
        """
        self._hidden = True
        self._current_scan = None
        self._hide_gl()

        # always force opacity 0 and inject a 1x1 PNG to clear the GPU pipeline
        js = f"""
        (function() {{
            try {{
                if (typeof map !== 'undefined') {{
                    if (map.getLayer("{self.LAYER_ID}")) {{
                        map.setPaintProperty("{self.LAYER_ID}", "raster-opacity", 0);
                    }}
                    var src = map.getSource("{self.SOURCE_ID}");
                    if (src && src.updateImage) {{
                        var tinyPng = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR4nGNgYAAAAAMAASsJTYQAAAAASUVORK5CYII=";
                        var coords = window._radar_last_coords || [[0,0],[0,0],[0,0],[0,0]];
                        src.updateImage({{url: tinyPng, coordinates: coords}});
                    }}
                }}
            }} catch(e) {{ console.error("STORM Hide error:", e); }}
        }})();
        """
        self._map.run_js(js)

        # clear the Python-side scheme handler
        try:
            scheme_handler = getattr(self._map, "scheme_handler", None)
            if scheme_handler is not None:
                import base64
                tiny = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR4nGNgYAAAAAMAASsJTYQAAAAASUVORK5CYII=")
                scheme_handler.set_radar_png(tiny)
        except Exception:
            pass

        if transient:
            try:
                self._map.run_js("if (typeof window !== 'undefined') window._stormRadarSuspend = true;")
            except Exception:
                pass

    def inject(self, png_bytes: bytes, bounds: list):
        """Inject a pre-rendered PNG into the map."""
        import time
        scheme_handler = getattr(self._map, "scheme_handler", None)
        if scheme_handler is not None:
            scheme_handler.set_radar_png(png_bytes)
            ts = int(time.monotonic() * 1000) & 0xFFFFFF  # cache-bust token
            image_url = f"storm://app/radar/overlay.png?t={ts}"
        else:
            import base64
            image_url = "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")
        
        restoring = self._hidden
        self._hide_gl()
        self._inject_into_map(image_url, bounds, restore_opacity=restoring)
        self._hidden = False
        self._active = True


    def inject_gl(self, payload: dict):
        """Draw a scan with the WebGL layer (see radar_gl).  The PNG layer is faded out."""
        import json
        import time
        scheme_handler = getattr(self._map, "scheme_handler", None)
        if scheme_handler is None:
            raise RuntimeError("GPU radar needs the storm:// scheme handler")
        scheme_handler.set_radar_gl({
            "data": payload["data_png"],
            "az": payload["az_png"],
            "lut": payload["lut_png"],
        })
        token = int(time.monotonic() * 1000) & 0xFFFFFF
        self._map.run_js(
            f"""
            window._stormRadarSuspend = false;
            if (typeof map !== 'undefined' && map.getLayer("{self.LAYER_ID}")) {{
                map.setPaintProperty("{self.LAYER_ID}", "raster-opacity", 0);
            }}
            if (window.stormSetRadarGL) window.stormSetRadarGL({json.dumps(payload["meta"])}, {token});
            """
        )
        self._gl_active = True
        self._hidden = False
        self._active = True

    def _hide_gl(self):
        if getattr(self, "_gl_active", False):
            self._map.run_js("if (window.stormHideRadarGL) window.stormHideRadarGL();")
            self._gl_active = False

    def _maybe_adjust_grid(self, elapsed_ms: float | None) -> None:
        # None means the frame came from the render cache — nothing to learn
        if not self._adaptive_grid or elapsed_ms is None:
            return

        steps = ro.ADAPTIVE_GRID_STEPS
        if self._grid_size not in steps:
            self._grid_size = min(steps, key=lambda s: abs(s - self._grid_size))

        idx = steps.index(self._grid_size)
        changed = False
        prev = self._grid_size

        if elapsed_ms > ro.ADAPTIVE_DOWN_MS:
            self._slow_render_streak += 1
            self._fast_render_streak = 0
            # already at the smallest grid and still slow: this machine wants lite mode
            if idx == 0 and self._slow_render_streak == ro.ADAPTIVE_DOWN_SCANS:
                log.warning(
                    "[RadarOverlay] radar render still %.0f ms at the smallest grid; "
                    "try starting STORM with --lite",
                    elapsed_ms,
                )
            if self._slow_render_streak >= ro.ADAPTIVE_DOWN_SCANS and idx > 0:
                self._grid_size = steps[idx - 1]
                self._slow_render_streak = 0
                changed = True
        elif elapsed_ms < ro.ADAPTIVE_UP_MS:
            self._fast_render_streak += 1
            self._slow_render_streak = 0
            if self._fast_render_streak >= ro.ADAPTIVE_UP_SCANS and idx < len(steps) - 1:
                self._grid_size = steps[idx + 1]
                self._fast_render_streak = 0
                changed = True
        else:
            self._fast_render_streak = 0
            self._slow_render_streak = 0

        if changed:
            log.info(
                "[RadarOverlay] adaptive grid %d -> %d (render=%.1f ms, down>%dms up<%dms)",
                prev,
                self._grid_size,
                elapsed_ms,
                int(ro.ADAPTIVE_DOWN_MS),
                int(ro.ADAPTIVE_UP_MS),
            )

    def _inject_into_map(self, image_url: str, bounds: list, restore_opacity: bool = False):
        """Add or update the radar image source and layer in MapLibre."""
        west, south, east, north = bounds
        coords_js = f"[[{west},{north}], [{east},{north}], [{east},{south}], [{west},{south}]]"

        if self._hidden and not restore_opacity:
            return

        js = f"""
        (function() {{
          try {{
              const imageUrl = "{image_url}";
              const coords   = {coords_js};
              window._radar_last_coords = coords;

              if (window._stormRadarSuspend && !{str(restore_opacity).lower()}) {{
                  return;
              }}
              window._stormRadarSuspend = false;

              if (typeof map !== 'undefined') {{
                  if (map.getSource("{self.SOURCE_ID}")) {{
                      map.getSource("{self.SOURCE_ID}").updateImage({{
                          url: imageUrl,
                          coordinates: coords
                      }});
                      // always restore opacity if we are actively injecting an image
                      if (map.getLayer("{self.LAYER_ID}")) {{
                          map.setPaintProperty("{self.LAYER_ID}", "raster-opacity", window._stormRadarOpacity);
                      }}
                  }} else {{
                      map.addSource("{self.SOURCE_ID}", {{
                          type: "image",
                          url: imageUrl,
                          coordinates: coords
                      }});
                      try {{
                          map.addLayer({{
                              id: "{self.LAYER_ID}",
                              type: "raster",
                              source: "{self.SOURCE_ID}",
                              paint: {{
                                  "raster-opacity": window._stormRadarOpacity,
                                  "raster-fade-duration": 0
                              }}
                          }}, "road-unpaved");
                      }} catch(e) {{
                          // fallback if beforeId doesn't exist
                          map.addLayer({{
                              id: "{self.LAYER_ID}",
                              type: "raster",
                              source: "{self.SOURCE_ID}",
                              paint: {{
                                  "raster-opacity": window._stormRadarOpacity,
                                  "raster-fade-duration": 0
                              }}
                          }});
                      }}
                  }}
              }}
          }} catch(e) {{ console.error("STORM Inject error:", e); }}
        }})();
        """
        self._map.run_js(js)
