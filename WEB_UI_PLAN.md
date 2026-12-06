# Web UI plan: what is left

Replace the Qt desktop window with a browser UI that does everything the
desktop does, then take PyQt out of the environment.

**Shape:** each person runs STORM on their own computer. Python runs a local
server on `127.0.0.1`, and the UI opens in a browser tab pointed at it. One
user per server. `headless/` is not affected. `web/` is the hosted, read-only
demo; it should end up as a configuration of the app (D1).

**Status (2026-12-05):** steps 1 to 10 are complete. PyQt6/QtWebEngine code, `qt_compat.py`, Qt adapters, and Qt environment dependencies are removed; `python main.py` and app icons now launch the browser UI directly. The full history of steps 1 to 4 was in the earlier version of this file; what reference notes matter is below.

**Working rules (from the project owner):**

- Leave work uncommitted. Never commit unless told.
- Do not run pytest; the user runs the suite. Say what to run.
- Each step leaves both UIs working, updates docs and `CHANGELOG.md` in the same
  change, and comes with tests.
- New behavior goes in `session/` (Qt-free) so it is written once; the web UI and
  the Qt window both drive it. Nothing outside `ui/` may import PyQt6 or
  `qt_compat` (`tests/test_qt_free_core.py` guards this).
- Keep the classic layout (top toolbar + drawers + bottom loop timeline). No
  redesign.
- `certs/` viewer key is public on purpose (read-only on MQTT); don't flag it.

---

## Decisions (settled)

| # | Question | Decision |
|---|----------|----------|
| D1 | Does the demo share the app's UI? | Yes. Reusable parts of `web/` (hub, server, JS windows, radar textures, station plots) move into the app. `web/` keeps the replay builder and hosting flags (`--public-url`, `--max-per-address`, About panel). A hosted run turns off editing, file access and publishing. |
| D2 | Where does the app live? | `webapp/`, alongside `ui/` until the Qt UI is removed. |
| D3 | Browser to server? | Stdlib server, no new dependencies. Server to browser: the event stream. Browser to server: `POST /cmd` `{"cmd": name, "args": {...}}`, checked against an allow list. |
| D4 | Protection? | Listen on `127.0.0.1` only; random token in the opened URL, sent with every request; foreign `Origin` refused. |
| D5 | Window? | A normal tab in the default browser. No app window, PWA or embedded view. |
| D6 | When does the server stop? | About 2 min after the last tab closes. In VEHICLE mode it keeps publishing with no tab and stops only on QUIT in the page (asks first). |
| D7 | Settings? | JSON file in STORM's settings folder owned by the server, copied once from `QSettings`. `storm.toml` stays hand-edited. Layer order and text size move there from `localStorage`. |
| D8 | Overlap with Qt? | Both run until every mode matches. `python main.py` stays Qt; the web UI has its own command (`python -m webapp`). Switch in step 10. |
| D9 | STUDIO MP4? | In the browser: render each frame at export size, wait until complete (as `ui/studio/capture.py`), draw overlays on a canvas, encode H.264 with WebCodecs, mux with a small vendored JS library; the server saves the file. GIF and PNG stay server-side (Pillow). Trial in step 9 checks Chrome, Safari, Firefox first. |

---

## What exists (built in steps 1 to 4)

**Data layer is Qt-free (step 1).** Each fetcher is a plain `XFeed` (same module)
firing `core.events.Event`s named in `EVENTS`; its Qt side lives in `ui/feeds/`
under the old name (`ui.feeds.fetchers`, `.archive`, `.ingest`, `.radar`,
`.hazards`, `.broker`, `.item_sync`) on `QtFeed`. `core/timers.py` has
`RepeatingTimer` and `call_later`; `TimeControllerFeed` takes a
`timer_factory` (desktop: GUI-thread `QTimer`; server: a timer thread).
`archive/combined.py`, the NSSL drawer and provider instrument hooks are plain;
`ui/feeds/instruments.py` wraps what a hook returns for Qt. Feeds with shared
state have locks.

**Session layer (step 2).** `session/<concern>.py`: a class with `EVENTS`, takes
its feed (and a small store) in `__init__`, one command method per user action,
reports as events; never touches a widget, map call or `QSettings`.
`ui/feeds/sessions.py` wraps each with `QtFeed`. Done: hazards, radar (live),
satellite (live), vehicles, shared_items (annotations, drawings, storm cones,
scan sectors, drag-to-move steps), track, trails, sounding, surface
(`SurfaceSession`, `ArchiveAsosSession`), archive_clock, status, context_menu,
contour, base_layers, map_tools (measure, prompts), archive_radar, lidar,
provider_drawer, case, launch, state (session state over any
get/set/remove store). Notes that matter:

- `web/radar.py`'s board is still its own; it should move onto
  `session/radar.py` when the server takes radar (step 5).
- VAD (a dialog) and damage paths stay window-side in Qt; the web needs its own
  front end for them.
- `_init_data_inputs` (GPS, obs files) is hardware and moves to the server's
  launcher (step 7).
- ARCHIVE's hazard handlers (`_on_archive_*` in `main_window_archive.py`) and the
  legend's button-reading branch were left in the window; they come with the
  archive clock in step 8.

**App server (step 3).** `python -m webapp`.

- `web/server.py` `make_server(..., app=App)` is the one server. With no `app` it
  is the hosted viewer. With one: `public_url` may be None, the guard runs on
  every request, `POST /cmd` goes to `app.commands`, `app.get(path, query)`
  answers first (tiles).
- `webapp/guard.py` (D4): `Host` must be `127.0.0.1:PORT`; an `Origin` must match;
  `/static/`, `/web/`, `/app/`, `/healthz` and favicon are open, everything else
  needs the token (`/?token=...` becomes an `HttpOnly; SameSite=Strict` cookie
  and a redirect). A command also needs `X-Storm-Token`, JSON, and no
  cross-site `Sec-Fetch-Site`.
- `webapp/commands.py` (D3): `Commands.register(name, fn)` is the allow list;
  `fn(**args)`. Built in: `ping`, `bridge`, `quit`, `settings_get/set/remove`,
  `session_load/save/clear`. `webapp/app.py` `App.on_slot(slot, fn)` attaches to
  a map-page bridge slot (`BRIDGE_SLOTS`, kept equal to `ui/map/bridge.py` by a
  test). D1's hosted flags (no editing, file access, publishing) are not there
  yet; add them with the first command that needs one.
- `web/static/shim.js`: with `STORM_WEB.token` set, every bridge slot also goes
  to `/cmd` (`on_map_move` at most every 500 ms); `window.stormCommand(cmd, args)`
  sends any command.
- `webapp/store.py` (D7): `SettingsStore` over `settings.json` (`webapp/paths.py`;
  `STORM_HOME` overrides). `copy_once` imports through
  `ui.settings_store.export_all`.
- `webapp/tiles.py`: `/tiles`, `/nlcdtiles`, `/satellitetiles`,
  `/contourtiles/KEY`, `/fonts`; `Tiles.set_contour_tiles(key, path)` is what the
  contour session calls.
- `webapp/launcher.py`: `InstanceLock`, `server.json`, `open_existing`, `watch`
  (stops `GRACE_S`=120 after the last tab and on `quit`), `keep_running` hook for
  VEHICLE mode. `webapp/shortcuts.py` (`--install-shortcuts`) makes
  `STORM Web.app`, `storm-web.desktop`, a Windows `.lnk`.
- Nothing yet starts feeds or sessions in the server.

**Shell (step 4).**

- `/` is the launch page (`webapp/static/launch.*`) until `launch_start`, then
  the map page with the shell (`webapp/page.py`, `App.get`); `launch_reset` goes
  back. Shell files `webapp/static/shell.js` / `shell.css` are served from
  `/app/`. The hosted viewer's `viewer.js` is not loaded in the app.
- `webapp/shell.py` (`Shell`): toolbar per mode, palette (the desktop's
  `CommandRegistry`, ranked by the server), right-click menu
  (`ContextMenuSession` with `MenuInputs`, to be filled by steps 5 to 8), pins,
  text size, layer order, logs. Store keys are the desktop's.
- Page API: `StormShell.drawers.register(key, {build(panel), open, close})`,
  `.drawers.available(key, on)`, `.actions.register(name, fn)` (palette and keys
  run these), `.contextActions[action]` (items with no handler are dimmed),
  `.on(hook, fn)` for map-bridge calls (`mapClick`, `hazards`, `pointer`, ...),
  `.layerStatus.set`, `.timeline.set/on`, `.nav`, `.dialog.message/confirm/
  progress`, `.setLoopAvailable`. The server pushes `status_net`,
  `status_update`, `status_message`, `status_layer`, `status_dialog` through
  `hub.status`.
- Not done by choice: the layers pill (layer order is saved by `layer_order_set`
  but drawn in step 5 with MAP), the data directory's folder picker, ARCHIVE's
  date finder and Open case (step 8's file picker), GPS and broker badges
  (step 7).
- JS ports of desktop windows already exist in `web/static/`: `soundings.js`,
  `timeseries.js`, `winds.js`, `lidar.js`, `level2.js`, `trails.js`,
  `layers.js`, `archive.js`. Radar textures, station plot images and hazard
  text are in `web/`.

---

## Steps left

### 5. VIEWER

Mostly display; `web/` already covers much of it. Start by starting feeds and
sessions inside the server (nothing does yet) and moving `web/radar.py`'s board
onto `session/radar.py`.

- RADAR: site choice, every product, loop, overlays, contours, super-res, lite
  and PNG fallback.
- SATELLITE (CONUS and MESO), HAZARDS (with text and the outlook panel),
  SURFACE (live, with a drawn box), SOUNDING (HRRR point, radiosondes, source
  soundings).
- VEHICLES panel, station plots, timeseries, trails, PREV LOCS, deploy
  locations.
- MAP: measure, base layers, LANDCOVER, layer order (the layers pill),
  annotations switch.
- Display-only provider drawers.

**Done when:** a side-by-side check of every VIEWER control and window passes
(parity checklist below).

### 6. MONITOR

- Place, edit, drag and delete annotations, drawings, storm cones and scan
  sectors, with their dialogs (`annotation_dialog`, `drawing_dialog`,
  `storm_cone_dialog`, `scan_sector_dialog`).
- Storm track: track controls, track table, storm motion.
- Routing (`routing_controls.py`), private pins (copy goes to the clipboard API).
- Admin-only actions.

### 7. VEHICLE

- GPS reader and obs file watcher, run by the server. Publishing runs in the
  server, so a hidden or closed tab has no effect.
- Vehicle ID and logger settings from the launch page; GPS and broker badges.
- QUIT in the page, and publishing with no tab open (D6, `keep_running`).

### 8. ARCHIVE

- Launch: date finder and availability (`ui/launch/date_finder.py`,
  `availability.py`).
- Case packages: open and export through an in-page file picker that browses the
  local disk through the server (only under the user's home folder and the
  folders in `storm.toml`; must never read outside them). Export progress in the
  page. The data directory's folder picker uses the same picker.
- Archive controls, playback bar and keys, archive status, loading indicator.
- Level 2 with every product, elevation and DEALIAS; lidar scans and stares;
  VAD; soundings; surface playback; provider archive drawers (NSSL); ARCHIVE's
  hazard handlers and damage paths.
- Trails, including storm-relative ones that need TRACK.
- Unlike `web/replay`, this reads sources directly the way the desktop does,
  with no prebuilt replay folder.

### 9. STUDIO and debug

- STUDIO panel, timeline, capture and export. Start with the D9 trial: WebCodecs
  H.264 at 1080p and 4K in Chrome, Safari and Firefox.
- Debug panel, perf log, `--debug-run` profiles. Flags that only exist for
  QtWebEngine (`--webengine-flags`, safe map mode) are dropped or folded into a
  "no WebGL" setting.

### 10. Switch over and remove Qt

- The icon and `python main.py` start the web UI.
- Remove `ui/` Qt code, `qt_compat.py`, the Qt adapters from step 1, and PyQt6
  and QtWebEngine from `envs/`. `web/replay/profiles.py` (draws with QPainter) and
  `ui/settings_store.export_all` (the one-time settings copy) need replacements
  first.
- Rebase the `web/` demo on the app (D1) and retire `demo/` (the Xpra stream).
- Docs: user guide (screens, install, launching), setup docs, agent setup guide,
  CHANGELOG.

---

## Parity checklist

Build one table here as step 5 starts: one row per control, window and key from
the desktop, grouped by mode, with columns for desktop behavior, web status and
notes. Fill it from `ui/` (each drawer control, dialog, pill and
`ui/shortcuts.py`) so nothing is missed. A mode is done when every row is
checked side by side.

### VIEWER

| Group | Control / Window / Key | Desktop behavior | Web status | Notes |
|---|---|---|---|---|
| **Server** | Feeds & sessions lifecycle | MainWindow starts/stops feeds & sessions | Built | `webapp/live.py` (`LiveRuntime`) starts/stops on launch/unlaunch |
| **Server** | Radar board on `session/radar.py` | `RadarSession` + `radar_gl` / `radar_overlay` | Built | `RadarBoard` moved to `session/radar.py`; `web/radar.py` wraps it |
| **RADAR** | On/Off & layer health | Toggle radar layer; health in status pill | Built | `radar` command + `status_layer` |
| **RADAR** | Site selector & STATIONS button | Pick site or click NEXRAD marker on map | Built | `data/radar/stations.py` (Qt-free) + `on_radar_station_click` |
| **RADAR** | Product selector (`N0B`, `N0U`, `N0C`, `N0K`) | Switch product; show availability | Built | |
| **RADAR** | Opacity slider (0.1–1.0) | Adjust radar layer opacity | Built | |
| **RADAR** | Loop controls & timeline | Play/pause, step, jump, drag preview, direct speed selection, sync vehicles | Built | `Space`, `[`, `]`, `StormShell.timeline` |
| **RADAR** | WebGL + PNG fallback, super-res, lite | WebGL primary; PNG fallback on GL fail / lite | Built | `/radar/png` + `stormSetRadarPNG` |
| **RADAR** | Radar overlays / contours | Range rings, site marker, contours | Built | |
| **SATELLITE** | On/Off & mode (CONUS, MESO 1, MESO 2) | Toggle satellite; switch sector; meso boxes | Built | `S`, `satellite` command |
| **SATELLITE** | Band selector & IR legend | Switch GOES band; show IR color scale | Built | |
| **SATELLITE** | Opacity slider & loop | Adjust opacity; play/pause/step | Built | |
| **HAZARDS** | SPC Day (1/2/3) & Mode | Categorical, Tor, Wind, Hail, Prob, Sig | Built | `H`, `hazards` command |
| **HAZARDS** | SPC Watches, MDs, NWS Warnings, CWA | Toggle overlays; NWS warning filter; Refresh | Built | |
| **HAZARDS** | Outlook panel & Hazard text | Outlook summary panel; click feature for full text | Built | `/hazard/text` + dialog |
| **SURFACE** | Surface sources, ASOS & Draw Box | Toggle sources/ASOS; drag bbox on map; plots | Built | `O`, `on_asos_bbox` |
| **CONTOURS** | Contours drawer (if configured) | Visible toggle, product toggles, refresh/frame | Built | `/contourtiles` via `Tiles` |
| **SOUNDING** | Sounding mode & window | Click map (HRRR), radiosondes, source soundings | Built | `K`; Canvas Skew-T modal + `compute_params` |
| **VEHICLES** | Vehicles panel (list, follow, hide, focus) | Live MQTT vehicles, stale badge, follow/hide/focus | Built | `V`, `vehicles` command |
| **VEHICLES** | Station plots & Timeseries | Plot images on map; timeseries dialog | Built | `/vehicle/history` + Canvas chart |
| **VEHICLES** | Trails & PREV LOCS / deploy locations | Trail controls; deploy locations metric/filter/size | Built | `trails`, `deploy_locs` commands |
| **MAP** | Measure, Annotations switch | Distance/bearing tool; show/hide shared items | Built | `M`, `map_tool` command |
| **MAP** | Base layers, SAT basemap, LANDCOVER | Toggle basemap/landcover + opacity; `[[sources]]` overlays | Built | |
| **MAP** | Layer order pill | Reorder map layers, reset, persist to settings | Built | Bottom-right `LAYERS` pill + `layer_order_set` |
| **PROVIDERS** | Display-only provider drawers | Render configured `ui_drawer` items (toggles/actions) | Built | |
| **CHROME** | Context menu & Shortcuts | Right-click menu (`MenuInputs`); `Ctrl+S` screenshot, `Esc` | Built | `LiveMenuInputs` + `live.js` actions |
| **CHROME** | File, Edit, View, Help | Mode-specific commands grouped in menus and discoverable in the command palette | Built | Browser menu bar in `shell.js`; Edit is available in ARCHIVE |
| **CHROME** | Command palette map actions | Search radar sites and products, satellite settings, SPC and hazard layers, vehicles, nearby deployments, and places | Built | `webapp/palette.py` uses the existing layer and map commands. Place lookup starts with **Search places** or Enter when there is no matching command. |

### MONITOR

| Group | Control / Window / Key | Desktop behavior | Web status | Notes |
|---|---|---|---|---|
| **Server** | Writable MQTT syncs & recording | Bidirectional shared-item syncs; `File > Record Broker Traffic` | Built | `read_only=False` syncs + `recording` command + `REC` badge |
| **ANNOTATE** | Annotations, fork & pressure systems | Place, edit, move (drag + confirm), delete; `AnnotationPlaceDialog`/`EditDialog`/`MoveConfirm` | Built | `annotate` command + modal dialogs + MQTT sync |
| **ANNOTATE** | Drawings (fronts, polylines, polygons) | Click/dblclick draw, title/color/style, flip sides, move drag, delete | Built | Fixed `DrawingAnnotation.to_dict()` push + `drawing_*` modals |
| **ANNOTATE** | Storm cones | Two-fix radar storm motion cone, edit speed/heading, move drag, delete, 1h expiry | Built | Fixed `StormCone.build_geojson()` push + `cone_*` modals |
| **VEHICLES** | Scan sectors (`ScanSectorDialog`) | Start/update/stop `Point`/`Circle`/`Sector` footprint; live map sync | Built | `scan_sector` command + `ScanSectorDialog` modal |
| **TRACK** | Storm track controls, table & motion | `UNDO`/`REDO`/`CLEAR`, `TABLE` validation, CSV import/export, marker, mean/now motion | Built | `rows_to_points`/`parse_track_time` in `core/storm_track.py`; `track` command + table modal |
| **MAP** | Routing (`RoutingControls` + `NavPill`) | FROM/TO geocode or map/GPS/vehicle pick, turn-by-turn steps, off-route, `COPY ETA` | Built | `routing` command + `RoutingFeed` + `Shell.nav` |
| **MAP** | Private pins | Local pins, label/remove, `Route to pin`, clipboard copy via browser Clipboard API | Built | `on_private_pin_route` + `shim.js` `navigator.clipboard` |
| **ADMIN** | Admin-only actions | Admin vehicle ground-speed tooltip (`10s / 30s avg mph`), vehicle scan sector control | Built | `archive/vehicle_speed.py` + `Shell.config.admin` gates |

### VEHICLE

| Group | Control / Window / Key | Desktop behavior | Web status | Notes |
|---|---|---|---|---|
| **Server** | GPS reader & obs file watcher | `GPSReader` (Track B) / `ObsFileWatcher` (Track A) started in VEHICLE mode; stops on quit/unlaunch | Built | `LiveRuntime._start_vehicle_inputs()` runs `GPSFeed` / `ObsFileFeed` server-side |
| **Server** | Background MQTT publishing & D6 lifecycle | Throttled local telemetry publish + ignore own remote echoes; `keep_running` holds server with 0 tabs | Built | `VehicleSession.publish_local` + `App.keep_running()` wired to `launcher.watch` |
| **Launch** | Vehicle ID, logger settings & icon | Launch form supplies `vehicle_id`, `data_dir`, `obs_layout`, `vehicle_icon` | Built | Forwarded from `Launch` into `LiveRuntime` and `VehicleSync(default_icon=...)` |
| **CHROME** | GPS & broker badges + `QUIT` | Status pill GPS fix age (`● NO GPS FIX`/`STALE`/`GPS OK`), broker health & tooltip, confirm `QUIT` | Built | `StatusSession.gps`/`broker` wired to `shell.js` (`#st-gps`, `#st-broker`) & `quit` |
| **VEHICLES** | Vehicle self scan sector button | `SCAN` button available in VEHICLE mode even before first GPS fix | Built | `VEHICLES` drawer `SCAN` button synced via `local_scan` |

### ARCHIVE

| Group | Control / Window / Key | Desktop behavior | Web status | Notes |
|---|---|---|---|---|
| **Server** | Archive runtime & clock | `ArchiveSession`, `TimeController`, `ArchiveClockSession`, background loading & status | Built | `webapp/archive.py` (`ArchiveRuntime`), direct source readers (no prebuilt replay folder) |
| **Launch** | Date finder, availability & file picker | Availability calendar, `FindDatesDialog` case browser, Open Case ZIP, `DATA DIRECTORY` folder browse | Built | `session/availability.py`, `webapp/files.py` (enforced Home/`storm.toml`/packages roots), `file_picker.js`, `launch.js` |
| **Case** | Open, export, packages folder, Change Day | `File > Open/Export Case Package…` (progress + Cancel), `CaseSession` cross-day relaunch | Built | `case_pkg` command, `StormFilePicker` + progress bar modal, `Ctrl+O`/`Ctrl+Shift+E` |
| **Playback** | Archive controls, timeline & keys | Play/pause, step (`10s`/`1s`), skip (`1m`/`10s`), scan and exact UTC jumps, scrub preview, hour/scan ticks, direct speed selection, configured local clocks | Built | `#ar-controls` bar, `Space`, `Left`/`[`/`A`, `Right`/`]`/`D`, `Home`/`End`, `#ar-loading` |
| **RADAR** | Level 2 radar, tilts, dealias, sharp super-res | `ArchiveRadarFeed`, all products/tilts, `DEALIAS`, WebGL + sharp PNG render & GL fallback | Built | `ArchiveRadarSession` + `RadarSuperresCache` + `/radar/gl/*` + `/radar/png` |
| **LIDAR** | Lidar scans (`SCANS`), vertical stares (`STARES`), `WINDS` | Location markers, map sweep PNG, modeless PPI scans with clock following, zoom/pan, color limits and gate readouts, modeless vertical stare with zoom/pan and hover, move/resize/view history/PNG save for both lidar plots, VAD hodograph and time–height readouts with click-to-select | Built | `LidarSession`, `CombinedLidar`/`CombinedWinds`, `lidar` & `vad` commands & modals |
| **PROVIDERS** | Provider archive drawers (e.g. NSSL) | Per-provider `VEHICLES`/`LIDAR`/`SOUNDING`/`UAS`/`RETRIEVALS` items, availability grey-out, guest feeds | Built | `ProviderDrawerSession` + guest `ArchiveMQTTFeed`/`ArchiveVehicleObsFeed` + `provider_drawer` |
| **HAZARDS** | SPC/NWS hazards & `DAMAGE PATHS` | Archive SPC days/modes, watches, MDs, warnings, hazard text, box-drawn NWS/DAT damage paths | Built | `ArchiveHazardFeed` + `ArchiveDamagePathsFeed` + `stormSetDamagePaths` |
| **SURFACE** | ASOS replay & station plots | Box-drawn ASOS history aged to clock, new ASOS box, show/hide plots | Built | `ArchiveAsosSession` + `RenderedPlots` (`/plots/<id>.png`) |
| **SOUNDING** | Observed & provider soundings + Skew-T | Clickable RAOB stations, provider sounding/UAS sites, comparison slots & key params | Built | `ArchiveSoundingFeed` + `SoundingSession(archive=True)` |
| **VEHICLES & TRAILS** | Vehicles, timeseries, observation trails & `TRACK` | Recorded MQTT + 1-s vehicle obs, trails (incl. storm-relative/barbs/TTS via `TRACK`), track editor & CSV | Built | `TrailSession`, `TrackSession`, `T`/`P`/`Del`/`Ctrl+Z`/`Ctrl+Shift+Z`, `#ar-controls` coverage strip |

### STUDIO and debug

| Group | Control / Window / Key | Desktop behavior | Web status | Notes |
|---|---|---|---|---|
| **STUDIO** | Video Studio panel, timelines & inspector | `CaseStrip`, `MovieTimeline`, keyframe add/retake/delete/drag/duplicate/edit, undo/redo, JSON save/open | Built | `webapp/studio.py` (`StudioController`), `webapp/static/studio.js`, `Ctrl+Shift+V` / `K` / `[` / `]` |
| **STUDIO** | Frame capture & overlays (D9) | `MapCapture` offscreen render (`720p`/`1080p`/`4K`), settle wait, UTC/data/legend burn-in, `Save Frame…` | Built | Browser `#map` resize + `preserveDrawingBuffer` + 2D compositor (`studio.js`) |
| **STUDIO** | Movie export (MP4, GIF, PNG) | H.264 MP4 + Pillow GIF + numbered PNG sequence | Built | Studio checks H.264 support for the selected size and frame rate before opening the save picker. It offers 1080p when supported for a larger unavailable size. The `/studio/trial` page exercises the encoder and muxer. Pillow handles GIF and PNG in `WebFrameWriter`. |
| **Debug** | Debug pill & CLI profiles (`--debug-run`) | Floating `DEBUG` STATUS/LOG tabs (`Ctrl+D`), `--debug`, `--debug-run 0..6`, `--lite`, `--gpu-radar`, `--render-grid-size` | Built | `webapp/__main__.py`, `App._debug_status`, `LiveRuntime`/`ArchiveRuntime.debug_status_lines()` |
| **Debug** | Perf log (`--perf-log`) & No-WebGL | `core/perf_log.py` JSONL logging; QtWebEngine flags folded into `--no-webgl` / `NO WEBGL` setting | Built | `runtime_flags.no_webgl`, `no_webgl_set` (`map/no_webgl`), `perf_event` (`gpu`, `screen`) |

### Switchover & Qt removal (Step 10)

| Group | Item | Previous state | New state | Notes |
|---|---|---|---|---|
| **Entrypoint** | `python main.py` & launcher icons | Started Qt `LaunchDialog` + `MainWindow` | Delegates to `webapp.__main__.main` (`--case`, `--hosted`, shortcuts) | Updated `main.py`, `webapp/shortcuts.py`, `scripts/launch_storm.bat`, `setup.py` |
| **Settings** | One-time QSettings migration | `ui/settings_store.export_all` used PyQt6 | Pure-Python `webapp/store.py:export_desktop_settings()` | Reads macOS `.plist`, Windows registry, POSIX `.conf` INI via stdlib |
| **Replay builder** | `web/replay/profiles.py` & `lidar.py` | Rendered soundings with `SoundingDialog` / `QApplication`; used `MainWindowLidarMixin` | Renders offscreen with Matplotlib `FigureCanvasAgg` + Pillow; uses `LidarSession.heading_text` & `data.radar.stations.NEXRAD_SITES` | Qt-free (`ui/sounding/theme.py` also cleaned of PyQt6) |
| **Demo / D1** | `webapp.app.App(..., hosted=...)` | No server-side hosted flag enforcement | `hosted=True` / `--hosted` turns off editing, file browsing, Studio, and vehicle publishing | Shared modules (`web/server.py`, `hub.py`, `radar.py`, `plots.py`, `satellite.py`) + public replay live on `web/` |
| **Removal** | Qt code, `qt_compat.py`, `envs/storm.yml` | `ui/feeds/*`, `ui/dialogs/*`, `ui/controls/*`, `ui/widgets/*`, `ui/studio/*`, `qt_compat.py`, PyQt6 deps | Removed all Qt code, scripts, `envs/storm.yml` `pyqt6*` pip deps, and Qt CI steps | `tests/test_qt_free_core.py` enforces zero `PyQt6`/`qt_compat` imports repo-wide |

## Risks

- **File access in ARCHIVE:** the server-side file picker must not read outside
  the allowed folders.
- **Browser differences:** check Safari's WebGL whenever the radar layer changes.
- **Two UIs for a while:** every feature added during steps 5 to 9 has to land in
  both, or go into the session layer so it is written once.
- **Tests:** `python -m pytest -q` in the `storm` conda environment
  (`envs/storm.yml`); the user runs them.
