#!/bin/sh
# One visitor's session (demo/Dockerfile): STORM in MONITOR on a broker of its
# own, which fake_team.py fills, inside Xpra on port 14500. The container ends
# when STORM quits or when no browser has been connected for DEMO_IDLE_S
# seconds (a closed tab; a reload reconnects in time).
set -eu
cd /storm

export STORM_CONFIG=/storm/demo/storm.live.toml
mosquitto -c /storm/demo/mosquitto.conf -d
python demo/fake_team.py &

# QtWebEngine on a virtual display: WebGL on the CPU renderer, which Chromium
# blocks by default, and no GPU compositing (its Vulkan hand-off draws black)
export QSG_RHI_BACKEND=opengl
export STORM_WEBENGINE_FLAGS="--ignore-gpu-blocklist --disable-gpu-compositing"

exec xpra start :100 --daemon=no --bind-tcp=0.0.0.0:14500 --html=on \
  --start-child=/storm/demo/run_storm.sh --exit-with-children=yes \
  --server-idle-timeout="${DEMO_IDLE_S:-120}" \
  --resize-display=yes --mdns=no --pulseaudio=no --speaker=off --microphone=off \
  --webcam=no --printing=no --notifications=no --system-tray=no --file-transfer=no \
  --open-files=no --open-url=no --dbus-launch= --dbus-control=no
