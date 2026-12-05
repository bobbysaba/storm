"""What LidarSession draws a sweep with: the map's lidar image code."""


def render_sweep(scan, field: str, min_intensity):
    """(png, bounds, metadata) for one scan; ValueError when there is nothing to draw."""
    from ui.map.lidar_overlay import render_lidar_to_png
    from ui.map.radar_overlay import RENDER_GRID_SIZE
    rays = scan.source
    if field not in rays.fields:
        field = "velocity" if "velocity" in rays.fields else next(iter(rays.fields))
    return render_lidar_to_png(rays, scan.start, field, RENDER_GRID_SIZE,
                               ray_indices=scan.indices, min_intensity=min_intensity)
