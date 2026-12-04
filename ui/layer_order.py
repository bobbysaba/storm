"""The map's layer groups and their order, bottom to top: what the layers pill
lists, here without Qt so the browser viewer can use it too."""

DEFAULT_LAYERS: list[str] = [
    "nlcd",
    "satellite",
    "contours",
    "radar",
    "lidar",
    "cwa",
    "spc_outlook",
    "spc_tor",
    "spc_wind",
    "spc_hail",
    "spc_prob",
    "spc_sig",
    "spc_watches",
    "spc_mds",
    "nws_warnings",
    "damage_paths",
    "scan_sectors",
    "annotations",
    "storm_cones",
    "route",
    "asos",
]

LAYER_LABELS: dict[str, str] = {
    "satellite":    "Satellite",
    "nlcd":         "NLCD",
    "contours":       "Contours",   # the contours source's short name when there is one
    "radar":        "Radar",
    "lidar":        "Lidar Scan",
    "cwa":          "CWA",
    "spc_outlook":  "SPC Outlook",
    "spc_tor":      "SPC Tornado",
    "spc_wind":     "SPC Wind",
    "spc_hail":     "SPC Hail",
    "spc_prob":     "SPC Prob",
    "spc_sig":      "SPC Sig",
    "spc_watches":  "SPC Watches",
    "spc_mds":      "SPC MDs",
    "nws_warnings": "NWS Warnings",
    "damage_paths": "Damage Paths",
    "scan_sectors": "Scan Sectors",
    "annotations":  "Annotations",
    "storm_cones":  "Storm Cones",
    "route":        "Route",
    "asos":         "ASOS",
}

MAPLIBRE_LAYERS: dict[str, list[str]] = {
    "satellite":    ["sat-layer", "sat-wms-layer"],
    "nlcd":         ["nlcd-landcover"],
    "contours":       ["contour-fill", "contour-line", "contour-label"],
    "radar":        ["radar-overlay"],
    "lidar":        ["lidar-image"],
    "cwa":          ["cwa-fill", "cwa-line", "cwa-label"],
    "spc_outlook":  ["spc-cat-fill", "spc-cat-line"],
    "spc_tor":      ["spc-tor-fill", "spc-tor-line", "spc-tor-sig-base",
                     "spc-tor-sign", "spc-tor-cig1", "spc-tor-cig2",
                     "spc-tor-cig3", "spc-tor-sig-line"],
    "spc_wind":     ["spc-wind-fill", "spc-wind-line", "spc-wind-sig-base",
                     "spc-wind-sign", "spc-wind-cig1", "spc-wind-cig2",
                     "spc-wind-cig3", "spc-wind-sig-line"],
    "spc_hail":     ["spc-hail-fill", "spc-hail-line", "spc-hail-sig-base",
                     "spc-hail-sign", "spc-hail-cig1", "spc-hail-cig2",
                     "spc-hail-cig3", "spc-hail-sig-line"],
    "spc_prob":     ["spc-prob-fill", "spc-prob-line", "spc-prob-sig-base",
                     "spc-prob-sign", "spc-prob-cig1", "spc-prob-cig2",
                     "spc-prob-cig3", "spc-prob-sig-line"],
    "spc_sig":      ["spc-sig-fill", "spc-sig-line", "spc-sig-sig-base",
                     "spc-sig-sign", "spc-sig-cig1", "spc-sig-cig2",
                     "spc-sig-cig3", "spc-sig-sig-line"],
    "spc_watches":  ["spc-watches-fill", "spc-watches-line"],
    "spc_mds":      ["spc-mds-fill", "spc-mds-line"],
    "nws_warnings": ["nws-warnings-fill", "nws-warnings-line"],
    "damage_paths": ["damage-paths-hit", "damage-paths-casing", "damage-paths-line",
                     "damage-paths-start", "damage-paths-end"],
    "scan_sectors": ["scan-sector-fill", "scan-sector-line", "scan-sector-point", "scan-sector-label"],
    "annotations":  [],
    "storm_cones":  [],
    "route":        ["route-casing", "route-line"],
    "asos":         ["asos-plots"],
}


def merge_saved(saved: list[str], defaults: list[str]) -> list[str]:
    """A saved order, with layers added since each put just above the one
    under it in the default order (not on top of everything)."""
    merged = [k for k in saved if k in defaults]
    for i, key in enumerate(defaults):
        if key not in merged:
            under = next((k for k in reversed(defaults[:i]) if k in merged), None)
            merged.insert(merged.index(under) + 1 if under else len(merged), key)
    return merged


# base-map labels that stay above every group, listed bottom to top
ALWAYS_ON_TOP: tuple[str, ...] = (
    "road-label-motorway",
    "road-label-primary",
    "road-label-tertiary",
    "road-label-minor",
    "state-label",
    "place-city",
    "place-village",
)
