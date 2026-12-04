"""python -m web: serve the viewer. Settings come from storm.toml as for the
desktop app ([mqtt] for the vehicles, [map] for where the map opens)."""
import argparse
import logging
import signal
import threading
from pathlib import Path

import settings
from data.hazards.feed import HazardFeed
from data.radar.feed import normalize_site
from network.annotation_sync import AnnotationSync
from network.broker import BrokerClient
from network.drawing_sync import DrawingSync
from network.scan_sector_sync import ScanSectorSync
from network.storm_cone_sync import StormConeSync
from network.vehicle_sync import VehicleSync
from web.hazard_text import HazardText
from web.hub import Hub
from web.plots import RenderedPlots
from web.radar import start_radar
from web.relay import ItemBoard, VehicleBoard, relay_broker, relay_hazards
from web.replay.archive import Archive
from web.replay.play import Day, Replay
from web.satellite import start_satellite
from web.server import load_about, make_server

log = logging.getLogger("web")
TICK_S = 5


def serve(server, args, public_url: str) -> None:
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: threading.Thread(target=server.shutdown, daemon=True).start())
    log.info("serving %s (listening on %s:%d)", public_url, args.host, args.port)
    server.serve_forever()


def play_replay(args, public_url: str, about: dict | None) -> None:
    """The prepared day in place of the broker and every feed."""
    hub = Hub(max_clients=args.max_clients)
    replay = Replay(Day(args.replay), hub, icon_for=settings.SETTINGS.archive.vehicle_icon,
                    speed=args.replay_speed)
    satellite = None if args.no_satellite or not replay.day.satellite else replay
    replay.start()
    archive = Archive(replay.day, icon_for=settings.SETTINGS.archive.vehicle_icon)
    archive.start()
    server = make_server(hub, args.host, args.port, public_url, replay, replay.day.site,
                         satellite, replay.texts, replay=True,
                         plots=replay.day.plots, history=replay.history,
                         station_plot=replay.station_plot if replay.day.surface and replay.day.plots else None,
                         archive=archive, about=about,
                         max_per_address=args.max_per_address)
    try:
        serve(server, args, public_url)
    finally:
        replay.stop()


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m web", description=__doc__)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--public-url", help="where browsers reach this, including any path a "
                    "proxy adds (default http://HOST:PORT)")
    ap.add_argument("--max-clients", type=int, default=500)
    ap.add_argument("--max-per-address", type=int, default=0,
                    help="open pages allowed from one address, as a proxy in front reports "
                    "it in X-Forwarded-For (default 0: no cap)")
    ap.add_argument("--radar-site", default="KTLX",
                    help='the radar every visitor sees (default KTLX; "" for no radar)')
    ap.add_argument("--no-satellite", action="store_true",
                    help="no GOES imagery (the server renders the MESO sectors itself)")
    ap.add_argument("--replay", type=Path, metavar="DIR",
                    help="play a day prepared by web.replay.build instead of live data")
    ap.add_argument("--replay-speed", type=float, default=1.0, help="replay seconds per second")
    ap.add_argument("--about", type=Path, metavar="FILE",
                    help="JSON saying what a visitor is looking at, shown on a first visit "
                    "and under ABOUT (web/demo/about-20260517.json)")
    args = ap.parse_args()
    radar_site = normalize_site(args.radar_site)
    if args.radar_site and not radar_site:
        ap.error(f"--radar-site: {args.radar_site!r} isn't a station ID such as KTLX")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not args.public_url and args.host in ("", "0.0.0.0", "::"):
        ap.error("--public-url is needed when listening on all interfaces: "
                 "the page links to its assets at the address browsers use")
    public_url = args.public_url or f"http://{args.host}:{args.port}"
    try:
        about = load_about(args.about) if args.about else None
    except (OSError, ValueError) as error:
        ap.error(f"--about: {error}")
    if args.replay:
        if args.replay_speed <= 0:
            ap.error("--replay-speed must be above 0")
        play_replay(args, public_url, about)
        return

    hub = Hub(max_clients=args.max_clients)
    feed = HazardFeed()
    texts = HazardText()
    relay_hazards(feed, hub, texts)
    feed.start()

    plots = RenderedPlots()
    board = VehicleBoard(hub, icon_for=settings.SETTINGS.archive.vehicle_icon, plots=plots)
    broker = settings.SETTINGS.mqtt_for(viewer=True)
    client = BrokerClient(client_id=broker.client_id("web"), read_only=True,
                          topic_root=broker.topic_root, daily_reset_utc=broker.daily_reset_utc)
    sync = VehicleSync(client)
    sync.vehicle_received.connect(board.on_obs)
    items = ItemBoard(hub, broker.daily_reset_utc)
    items.listen(AnnotationSync(client, read_only=True), DrawingSync(client, read_only=True),
                 StormConeSync(client, read_only=True), ScanSectorSync(client, read_only=True))
    relay_broker(client, hub, broker.configured)
    client.connected.connect(lambda: log.info("broker connected"))
    client.connect_failed.connect(lambda why: log.warning("broker: %s", why))
    if broker.configured:
        client.connect_to_broker(broker)
    else:
        log.warning("no [mqtt] host in storm.toml: no vehicles")

    stop = threading.Event()

    def tick():
        while not stop.wait(TICK_S):
            board.tick()
            items.tick()
    threading.Thread(target=tick, daemon=True).start()

    radar, radar_feed = start_radar(radar_site, hub, board.positions_at) if radar_site else (None, None)
    satellite, satellite_feed = (None, None) if args.no_satellite else start_satellite(hub, board.positions_at)
    server = make_server(hub, args.host, args.port, public_url, radar, radar_site, satellite, texts,
                         plots=plots, history=board.history, about=about,
                         max_per_address=args.max_per_address)
    try:
        serve(server, args, public_url)
    finally:
        stop.set()
        feed.stop()
        if radar_feed:
            radar_feed.stop()
        if satellite_feed:
            satellite_feed.stop()
        client.disconnect()


if __name__ == "__main__":
    main()
