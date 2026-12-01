# Hosted demo

A web demo of STORM: the real desktop app, running on a server and streamed to
a browser tab with [Xpra](https://xpra.org)'s HTML5 client. Each visitor gets a
container of their own, running MONITOR on a broker inside the container.
`fake_team.py` fills the broker with simulated vehicles, annotations, a
dryline and a storm cone around central Oklahoma. The weather layers are the
real, current ones.

`python main.py --demo` is what runs inside the container. It skips the
launch window, the updater, case package open/export and broker recording.

ARCHIVE is shown as a video on the landing page, not a session: replaying a
case package takes about 3.5 GB and a core and a half per visitor. The
`<video>` tag waits in `manager/index.html`; the file is hosted with the site.

## Pieces

| File | What it is |
|------|------------|
| `Dockerfile`, `build.sh` | The session image: Ubuntu 24.04, Qt's system libraries, Xpra, mosquitto, STORM's conda environment and the source. `build.sh` builds it from the files git tracks, so `.env`, keys and tiles stay out. |
| `entrypoint.sh`, `run_storm.sh` | Start the broker, the fake team and STORM inside Xpra on port 14500. The container ends when STORM quits or no browser has been connected for 2 minutes (a closed tab; a reload reconnects). |
| `storm.live.toml`, `mosquitto.conf`, `fake_team.py` | The session's settings, broker and team. |
| `manager/` | The landing page and a small standard-library server that starts and removes session containers through the Docker socket. It allows `DEMO_MAX_SESSIONS` at once, one per visitor address, for `DEMO_MAX_MINUTES` each. |
| `compose.yaml` | Runs the manager and creates the `storm-demo` network. |
| `Caddyfile` | The site block: `/s/<sid>/` to that session, everything else to the manager. |

A session settles near 1 GB and 0.8 core. The map runs WebGL on the CPU (no
GPU on the server), so the core count limits how many sessions can run at
once. Each session is capped at `DEMO_CPUS` and `DEMO_MEMORY_MB`.

## Deploy

On the server, from the repository:

```bash
demo/build.sh
docker compose -f demo/compose.yaml up -d --build
docker network connect storm-demo <your caddy container>
```

Then add `Caddyfile`'s block to Caddy's configuration, reload it, and point
the DNS name at the server. To keep Caddy on the network after its own
compose file recreates it, list `storm-demo` there as an external network.

To try a session without the manager or Caddy:

```bash
docker run --rm --init -p 127.0.0.1:14500:14500 storm-demo
```

Then open <http://localhost:14500/> (over `ssh -L 14500:localhost:14500` from a server).
