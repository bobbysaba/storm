#!/bin/sh
# The viewer on the demo's made-up team (web/demo/fake_team.py): a broker of its
# own, the team, and the server. For trying it out; see web/README.md.
#   web/run_demo.sh [python -m web options]
set -eu
cd "$(dirname "$0")/.."
export STORM_CONFIG=web/demo/storm.live.toml
mosquitto -c web/demo/mosquitto.conf -d
python web/demo/fake_team.py &
exec python -m web "$@"
