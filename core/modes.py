"""The four launch modes and their saved-state keys."""

VEHICLE, MONITOR, VIEWER, ARCHIVE = "vehicle", "monitor", "viewer", "archive"
MODES = (VEHICLE, MONITOR, VIEWER, ARCHIVE)


def mode_key(monitor: bool = False, viewer: bool = False, archive: bool = False) -> str:
    if archive:
        return ARCHIVE
    if monitor:
        return MONITOR
    if viewer:
        return VIEWER
    return VEHICLE
