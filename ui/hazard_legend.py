"""The hazard legend's colors and labels, apart from Qt so the browser
viewer (web/) shows the same ones."""

# colored-swatch entries per product layer.  Each entry is (hex_color, short_label).
PRODUCT_LEGENDS: dict[str, list[tuple[str, str]]] = {
    "spc-cat": [
        ("#80C580", "MRGL"),
        ("#F6F67F", "SLGHT"),
        ("#E87038", "ENH"),
        ("#E84038", "MDT"),
        ("#930093", "HIGH"),
    ],
    "spc-tor": [
        ("#008B00", "2%"),
        ("#8B4726", "5%"),
        ("#FFA500", "10%"),
        ("#FF0000", "15%"),
        ("#FF00FF", "30%"),
        ("#912CEE", "45%"),
        ("#104E8B", "60%"),
    ],
    "spc-wind": [
        ("#C1A353", "5%"),
        ("#FFFF00", "15%"),
        ("#FF6600", "30%"),
        ("#FF0000", "45%"),
        ("#FF00FF", "60%"),
    ],
    "spc-hail": [
        ("#C1A353", "5%"),
        ("#FFFF00", "15%"),
        ("#FF6600", "30%"),
        ("#FF0000", "45%"),
        ("#FF00FF", "60%"),
    ],
    "spc-prob": [
        ("#C1A353", "5%"),
        ("#FFFF00", "15%"),
        ("#FF0000", "30%"),
        ("#FF00FF", "45%"),
        ("#104E8B", "60%"),
    ],
    "spc-sig": [("#FFFFFF", "SIG")],
    "spc-watches": [("#FF0000", "TOR Watch"), ("#4169E1", "SVR Tstm Watch")],
    "spc-mds":     [("#FF66CC", "MDs")],
}

# per-phenom color + short label for NWS warnings legend.
NWS_PHENOM_LEGEND: list[tuple[str, str, str]] = [
    # (phenom_code, hex_color, short_label)
    ("TO", "#FF0000",  "TOR Warn"),
    ("SV", "#FFD700",  "SVR Warn"),
    ("FF", "#00FF00",  "FFD Warn"),
    ("FL", "#00FF7F",  "FL Warn"),
    ("MA", "#87CEEB",  "Marine Warn"),
    ("WS", "#FF69B4",  "Win Storm"),
    ("BZ", "#FF4500",  "Blizzard"),
    ("WW", "#FF69B4",  "Win Wx"),
    ("HU", "#DA70D6",  "Hurricane"),
    ("TS", "#DA70D6",  "Trop Storm"),
    ("HF", "#DA70D6",  "HF Wind"),
]
