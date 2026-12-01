#!/bin/sh
# Xpra's child (demo/entrypoint.sh sets the variables): STORM itself.
cd /storm
exec python main.py --demo --webengine-flags="$STORM_WEBENGINE_FLAGS"
