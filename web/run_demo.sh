#!/bin/sh
# Run the main app in MONITOR mode with a local broker and a made-up team.
#   web/run_demo.sh [python -m webapp options]
set -eu
cd "$(dirname "$0")/.."
export STORM_CONFIG=web/demo/storm.live.toml
command -v mosquitto >/dev/null || { echo "The local demo needs mosquitto." >&2; exit 1; }
python - <<'PY'
import socket

with socket.socket() as listener:
    try:
        listener.bind(("127.0.0.1", 1883))
    except OSError as error:
        raise SystemExit(f"The local demo needs port 1883: {error}")
PY
demo_dir=$(mktemp -d)
export STORM_HOME="$demo_dir"
export XDG_CONFIG_HOME="$demo_dir/config"
broker_pid= team_pid= app_pid=
cleanup() {
    if [ -n "$app_pid" ]; then
        kill "$app_pid" 2>/dev/null || true
        wait "$app_pid" 2>/dev/null || true
    fi
    for pid in "$team_pid" "$broker_pid"; do
        [ -z "$pid" ] || kill "$pid" 2>/dev/null || true
    done
    wait
    rm -rf "$demo_dir"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
mosquitto -c web/demo/mosquitto.conf &
broker_pid=$!
python web/demo/fake_team.py &
team_pid=$!
python -m webapp --monitor --hosted "$@" &
app_pid=$!
status=0
wait "$app_pid" || status=$?
app_pid=
exit "$status"
