#!/bin/sh
# The viewer on the demo's made-up team (demo/fake_team.py): a broker of its
# own, the team, and the server. For trying it out; see web/README.md.
#   web/run_demo.sh [python -m web options]
set -eu
cd "$(dirname "$0")/.."
export STORM_CONFIG=demo/storm.live.toml
mosquitto -c demo/mosquitto.conf -d
python demo/fake_team.py &
exec python -m web "$@"
