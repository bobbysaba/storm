"""STORM in a browser: a server that runs the headless core and pushes what it
learns to the map page (ui/map/map_template.html), the same page the desktop
window uses. Read-only for now: hazards and the team's vehicles.

Without Qt, so a server needs neither it nor a display. Run with
``python -m web`` (web/README.md).
"""
