# STORM in a browser

A server that runs STORM's core without Qt and shows what it learns on the same
map page the app uses (`ui/map/map_template.html`). Read-only for public
visitors: one radar's reflectivity, velocity, correlation coefficient and specific
differential phase with their loops, GOES satellite, the SPC outlooks, watches,
MDs and NWS warnings, the team's vehicles with their station plots and
timeseries, and its annotations, drawings, storm cones (click one for its
details) and scan sectors. MAP has MEASURE and the ANNOTATIONS switch, the
layers pill reorders what is on, and the gear has text size and the keyboard
shortcuts. A replay also has surface (ASOS) station plots.
Clicking an outlook, MD, watch or warning opens its text.
The reusable server modules (`hub.py`, `server.py`, `plots.py`, `radar.py`,
`satellite.py`, `hazard_text.py`, JS panels) are shared directly with `webapp/`.
The full app also supports `python -m webapp --hosted`, which turns off
editing, file browsing, and publishing.

```bash
conda activate storm
python -m web                      # http://127.0.0.1:8765, vehicles from [mqtt] in storm.toml
web/run_demo.sh                    # the main app in MONITOR mode with a made-up team
```

`web/run_demo.sh` needs `mosquitto` and a free local port 1883. It uses a
temporary app profile and accepts `python -m webapp` options, such as
`--no-browser --print-url`. The public demo at `/demo/storm` uses the replay
deployment described below.

To look at a server's viewer from your own
computer without opening a port, tunnel to it with the same port on both ends:
`ssh -L 8765:127.0.0.1:8765 you@server`, then open http://127.0.0.1:8765. The
page links to its assets at the address the server was given (`--public-url`,
by default `http://HOST:PORT`), so a tunnel on another port loads a blank map.

Every visitor sees the same radar, KTLX unless you pass `--radar-site` (`""`
for none). The time bar plays the last scans (up to six, within 35 minutes);
a browser downloads the older ones when its visitor first plays or steps, and
only for the product it is showing. Velocity is the 0.5° super-resolution
product (N0G); the desktop's live VELOCITY falls back to the 1.8° one (NBU).
Space plays or pauses, `[` and `]` step. With radar off the same bar loops
satellite. With VEH on (under the gear, off by default) vehicles are drawn where
they were at the loop time.

Behind a proxy that adds a path, say where browsers reach it:
`python -m web --public-url https://example.org/demo/storm`. Requests may come
with that path or without it.

## How it works

- `hub.py` holds the latest of each map call and the queue of each connected
  browser. A browser that connects (or reconnects) is sent a reset and then the
  current picture.
- `relay.py` feeds it: the hazard feed (`data/hazards/feed.py`) and the
  vehicles (`network/broker.py`, `core/live_vehicles.py`). The server fetches
  every hazard layer once, whoever is looking; which layers a visitor sees is
  their own choice, made in the page.
- `radar.py` follows one site (`data/radar/feed.py`) and turns each scan
  into the textures the map page's WebGL layer draws (`ui/map/radar_gl.py`),
  once for all visitors. Velocity, CC and KDP are shown only where
  reflectivity is, as on the desktop; the server blanks the other gates.
  Browsers are told each loop scan's time and token, and
  fetch `/radar/gl/*.png?t=TOKEN`. A browser without WebGL says it couldn't
  draw the radar.
- `server.py` serves the page, its assets and `/events`, a stream of
  server-sent events. A thread per browser; it needs only the standard library.
- `static/viewer.js` handles server events and builds the toolbar, hazards
  drawer, vehicle panel, time bar and status pill. `static/shim.js` connects
  the shared map's events to the viewer or app.

## Hazard text

`hazard_text.py` tags each hazard the server sends with a key. A browser asks
`/hazard/text?k=KEY`, which only looks up a hazard the server holds; the product
is fetched once for all visitors and kept for 2 minutes.

## Observations

Station plots are the desktop's own images (`ui/layers/station_plot_layer.py`),
named by what they show (`web/plots.py`): a live server renders one when first
asked, and a replay's are all rendered by the build. With VEH on, a loop frame
shows the plot each vehicle had at that time (the desktop hides them). TIMESERIES in a vehicle's
details asks `/vehicle/history?id=ID&since=EPOCH`, which only looks up a vehicle
on the map; `static/timeseries.js` draws it as the desktop's window does, except
that a zoom is kept when new data arrives.

SURFACE is in a replay only. The server has the day's ASOS reports for a fixed
area and sends every station (`web/surface.py`); the box a visitor draws picks
among them in their browser. A live server would have to fetch for a box a
visitor sent, so it has none yet.

## Satellite

CONUS is nowCOAST map tiles that each browser loads itself. The MESO sectors are
rendered by the server from NOAA's Cloud and Moisture Imagery files on AWS
(`data/satellite/feed.py`), visible at 2048 px and infrared at 1100 px, and sent
to browsers as WebP images named by scan time (`web/satellite.py`). Satellite is
fetched only while a page is open, and for 5 minutes after the last one closes;
the next visitor gets each stream's newest image first, then the loop behind it.
Satellite follows the
radar loop; with radar off the time bar loops satellite itself. The
desktop's live MESO still comes from IEM. `--no-satellite` turns it all off.

## Looking like the desktop

The viewer should look as close to the desktop window as it can. `viewer.css`
names colors by their `ui/palette.py` tokens, and the toolbar icon and hazard
legend come from the files the desktop reads (`ui/toolbar_icons.py`,
`ui/hazard_legend.py`). Sizes follow `ui/theme.py` by hand, so compare the two
side by side after changing either. The toolbar shows only what works here.

A message is `{"fn": "stormAddVehicle", "args": [...]}`, never script text, and
the page runs only the names in `viewer.js`'s allow list. Don't pass a browser's
input into a fetch or a file path on the server.

## Replaying a day

`python -m web --replay DIR` plays a prepared day in place of the broker and
every feed, on the server's own clock, and starts over at the end. Browsers
date everything by that clock and show a REPLAY badge. `--replay-speed 20`
runs it faster. `web/replay/build.py` makes `DIR` from a case package and the
public archives; its docstring has the command, and
`web/demo/storm.replay.toml` the settings for 17 May 2026.

`--about FILE` says what a visitor is looking at: a title, an introduction and
headed paragraphs, as JSON (`web/demo/about-20260517.json` for the demo's day).
It opens on a first visit and again from ABOUT, top left. Whatever the flag, the
page says "Loading map" until the map is built.

## ARCHIVE

A replay also serves ARCHIVE (`?mode=archive`, or the switch at the top left):
the same day on each visitor's own clock, with the desktop's playback bar and
keys, and vehicle trails at the bottom of the vehicle panel. There is no loop;
radar and satellite follow the clock. It plays at 1× to 300×, starting at 1×
when there are one-second vehicle observations (the desktop then offers 1× only).

At startup `web/replay/archive.py` plays the whole day through the same boards
as the mock-live replay, without its delays, and keeps what a browser would
have been told as 5-minute pieces: the picture at the start of each and the
changes after it (about 5 MB for 3½ hours, 15 s to prepare on one core).
`static/archive.js` fetches the pieces around the visitor's clock and applies
them. Trail values are worked out once per quantity; `static/trails.js` draws
them as `core/trails.py` does. Hazard text and the timeseries stop at the
visitor's clock.

ARCHIVE's radar is Level 2, as the desktop's: its products, every elevation,
and DEALIAS for velocity. The build (`--only level2`) draws the sweeps the
desktop's decoder would show with `web/replay/level2.py`, and
`static/level2.js` picks the volume at the visitor's clock. For KUEX from 21:30
to 01:00 UTC that is 39 volumes and about 520 MB; the downloaded volumes stay
in `DIR/.cache/level2` (another 530 MB), which a deployment doesn't need. A
browser downloads only the sweep on screen, and while playing the next one.

Trails that need a storm track (storm-relative winds, time-to-space) are left
out, as there is no TRACK.

Observed soundings and lidar wind profiles are in ARCHIVE too, built offscreen without Qt by
`web/replay/profiles.py` (`--only soundings`, `--only winds`). SOUNDING puts
the radiosonde sites on the map; a click shows the launches up to the visitor's
clock, each rendered ahead via `FigureCanvasAgg` and Pillow (for 17 May, 182
soundings from 71 stations, ~36 MB). VAD in the radar drawer shows the lidars'
wind profiles as the desktop's window does. `static/winds.js` draws them and the
build works out the parameters with `core/vad.py` at each position of the
minimum intensity slider. A provider's own soundings (NSSL: truck sondes,
TROPoe) and comparisons between sources are left out; the day has none.

Lidar scans are ARCHIVE's too, built by `web/replay/lidar.py` (`--only lidar`)
with the desktop's own reading, truck placement and sweep finding (for 17 May,
13 PPI sweeps from two deployments of the lidar truck, 5 MB; the CLAMPS1 trailer ran
none). LIDAR marks those places on the map; picking one moves the clock to its
first sweep and opens the scan window. `static/lidar.js` draws both the window
and "draw on map", following `ui/map/lidar_overlay.py`. Lidar stares are not
here.

## Map controls

The layers pill and the keys are the desktop's (`ui/layer_order.py`,
`core/shortcut_table.py`); the keys listed are the ones for what the viewer has. Layer
order and text size are each visitor's, kept in their browser. APPLY ORDER only ever
moves a layer up (past roads if it has to), and the place names stay on top;
the browser's radar layer (`radar-gl`) is part of Radar. There is no route
(the desktop's viewer has none) and no LANDCOVER or SAT base map, which need
tile files the server doesn't have.

## Deploying the replay

`web/deploy/Dockerfile` makes an image with only what the replay imports (no
Qt). It takes committed files, and the day's data is mounted, not copied in:

```bash
git archive HEAD | docker build -f web/deploy/Dockerfile -t storm-web -
docker run --read-only --tmpfs /tmp -v /path/to/20260517:/replay:ro -p 127.0.0.1:8765:8765 storm-web
```

Put a proxy in front for TLS and compression, give the server the address
browsers use (`--public-url`) and cap what one address can hold open
(`--max-per-address`; the address is the last one in `X-Forwarded-For`, so use
it only behind a proxy that sets it). The replay needs no network of its own;
the base map comes to the browser from OpenFreeMap.

The page's scripts and stylesheets are named by their content (`?v=`), so
browsers keep them until a new version changes them.

## Public viewer limits

The server operator selects the live radar site. The public viewer supports
surface observations in prepared replays, and live shared items require a
broker that delivers retained messages to wildcard subscriptions. Use the
full STORM app to edit shared items, open other archive sources, view
lidar stares, or work with storm tracks.
