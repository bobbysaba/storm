"""What ArchiveRadarSession renders with: the map's radar drawing code. The
modules are looked up at each call, so a test can swap a function."""


class ArchiveRadarRenderer:

    def gl_supported(self, scan) -> bool:
        from ui.map import radar_gl
        return radar_gl.archive_enabled() and radar_gl.supports(scan)

    def build_payload(self, scan):
        from ui.map import radar_gl
        return radar_gl.build_payload(scan)

    def render_png(self, scan, grid: int):
        from ui.map import radar_overlay
        png, bounds, _ = radar_overlay.render_scan_to_png(scan, grid)
        return png, bounds

    def prepare_sharp(self, scan, grid: int, crop_radius_m: float) -> None:
        from ui.map import radar_overlay
        radar_overlay.ensure_pixel_index(scan, grid, crop_radius_m)

    def render_sharp(self, scan, grid: int, crop_radius_m: float):
        from ui.map import radar_overlay
        png, bounds, _ = radar_overlay.render_scan_to_png(scan, grid, crop_radius_m=crop_radius_m)
        return png, bounds

    def crop_radius_m(self, scan) -> float:
        from ui.map import radar_overlay
        return radar_overlay.superres_crop_radius_m(scan)

    def memory_ok(self) -> bool:
        from ui.map import radar_overlay
        return radar_overlay.sharp_render_memory_ok()

    def next_size(self, grid: int, cpu_s: float) -> int:
        from ui.map import radar_overlay
        return radar_overlay.next_superres_size(grid, cpu_s)
