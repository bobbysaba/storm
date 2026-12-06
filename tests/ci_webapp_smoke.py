"""Start STORM as a subprocess, optionally exercising ARCHIVE in Chromium."""
import argparse
from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.request import HTTPCookieProcessor, Request, build_opener, urlopen


ROOT = Path(__file__).resolve().parents[1]


def run_chromium(url):
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 1200, "height": 850})
            page.goto(url, wait_until="domcontentloaded")
            clock = page.locator("#ar-clock")
            expect(clock).to_contain_text("20:00:00Z", timeout=20_000)

            speed = page.get_by_role("combobox", name="Archive playback speed")
            with page.expect_response(
                lambda response: response.url.endswith("/cmd")
                and response.request.method == "POST"
                and response.request.post_data_json.get("args", {}).get("action") == "speed"
            ) as change_speed:
                speed.select_option(label="30x")
            assert change_speed.value.json()["ok"]
            expect(speed).to_have_value("3")

            page.get_by_role("button", name="JUMP", exact=True).click()
            dialog = page.get_by_role("dialog")
            dialog.locator('input[type="datetime-local"]').fill("2024-04-27T20:17:03")
            dialog.get_by_role("button", name="Jump", exact=True).click()
            expect(clock).to_contain_text("20:17:03Z")

            timeline = page.locator("#ar-timeline")
            expect(timeline).to_be_visible()
            bounds = timeline.bounding_box()
            y = bounds["y"] + bounds["height"] / 2
            page.mouse.move(bounds["x"] + bounds["width"] * 0.5, y)
            page.mouse.down()
            page.mouse.move(bounds["x"] + bounds["width"] * 0.75, y)
            expect(clock).not_to_contain_text("20:17:03Z")
            with page.expect_response(
                lambda response: response.url.endswith("/cmd")
                and response.request.method == "POST"
                and response.request.post_data_json.get("args", {}).get("action") == "scrub"
            ) as scrub:
                page.mouse.up()
            assert scrub.value.ok and scrub.value.json()["ok"]

            page.get_by_text("Help", exact=True).click()
            page.get_by_role("button", name="About STORM", exact=True).click()
            about = page.get_by_role("dialog", name="About STORM")
            expect(about).to_contain_text("Severe Thunderstorm Observation and Reconnaissance Monitor")
            about.get_by_role("button", name="OK", exact=True).click()

            page.get_by_text("File", exact=True).click()
            page.keyboard.press("Escape")
            expect(page.get_by_role("button", name="Video Studio", exact=True)).to_be_hidden()
            page.get_by_text("File", exact=True).click()
            page.get_by_role("button", name="Video Studio", exact=True).click()
            expect(page.get_by_role("button", name="Add Keyframe")).to_be_visible()
            export = page.get_by_role("button", name="Export Movie…")
            expect(export).to_be_disabled()
            page.evaluate("""async () => {
                const studio = (action, args) => StormShell.command("studio", {action, ...args});
                const view = {lon: -97.5, lat: 35.2, zoom: 8, bearing: 0, pitch: 0};
                await studio("add_keyframe", {view});
                await studio("add_keyframe", {view: {...view, lon: -97.4}});
                StormStudio.onState(await studio("settings", {resolution: "4K (3840×2160)"}));
                StormMp4Muxer.pickH264Config = async (width, height, fps) => {
                    if (width > 1920) throw new Error("Simulated 4K encoder limit");
                    return {width, height, framerate: fps};
                };
            }""")
            expect(export).to_be_enabled()
            export.click()
            fallback = page.get_by_role("dialog", name="MP4 resolution unavailable")
            expect(fallback).to_be_visible()
            expect(page.get_by_role("dialog", name="Export Movie", exact=True)).to_be_hidden()
            fallback.get_by_role("button", name="Use 1080p").click()
            picker = page.get_by_role("dialog", name="Export Movie", exact=True)
            expect(picker).to_be_visible()
            expect(page.get_by_role("combobox", name="Export resolution")).to_have_value("1080p (1920×1080)")
            picker.get_by_role("button", name="Cancel").click()

            page.evaluate("""() => {
                StormMp4Muxer.pickH264Config = async () => { throw new Error("Simulated missing encoder"); };
            }""")
            export.click()
            unavailable = page.get_by_role("dialog", name="MP4 unavailable")
            expect(unavailable).to_contain_text("Choose GIF or PNG")
            expect(picker).to_be_hidden()
            unavailable.get_by_role("button", name="OK").click()
        finally:
            browser.close()


def wait_for_server(process, instance_file):
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline and process.poll() is None:
        if instance_file.is_file():
            return json.loads(instance_file.read_text(encoding="utf-8"))
        time.sleep(0.1)
    raise RuntimeError(f"STORM did not write {instance_file} (exit code {process.poll()})")


def smoke(profile, chromium):
    from webapp.launcher import INSTANCE, LOCK, InstanceLock

    # Exercise the OS defaults in an isolated profile, including Windows' APPDATA.
    environment = dict(os.environ, HOME=str(profile), USERPROFILE=str(profile),
                       APPDATA=str(profile / "AppData" / "Roaming"),
                       XDG_DATA_HOME=str(profile / ".local" / "share"))
    environment.pop("STORM_HOME", None)
    if sys.platform == "darwin":
        settings = profile / "Library" / "Application Support"
    elif sys.platform == "win32":
        settings = profile / "AppData" / "Roaming"
    else:
        settings = profile / ".local" / "share"
    settings = settings / "STORM" / "STORM"

    args = [sys.executable, "-m", "webapp", "--no-browser", "--disable-mqtt"]
    if chromium:
        from core.case_package import build

        case = build(profile / "ci.storm", case={
            "session_date": "2024-04-27",
            "archive_time": "2024-04-27T20:00:00Z",
            "clock_time": "2024-04-27T20:00:00Z",
        }, tracks=[], sources=[])
        args.extend(["--disable-radar", "--case", str(case)])

    with subprocess.Popen(args, cwd=ROOT, env=environment) as process:
        try:
            path = settings / INSTANCE
            instance = wait_for_server(process, path)
            port, token = instance["port"], instance["token"]
            origin = f"http://127.0.0.1:{port}"
            with urlopen(f"{origin}/healthz", timeout=15) as response:
                health = json.load(response)
            assert health["app"] == "storm" and health["pid"] == process.pid
            lock = InstanceLock(settings / LOCK)
            assert not lock.acquire(), "STORM did not hold the instance lock"
            url = f"{origin}/?token={token}"
            if chromium:
                run_chromium(url)
            else:
                opener = build_opener(HTTPCookieProcessor(CookieJar()))
                with opener.open(url, timeout=15) as response:
                    assert b"/app/launch.js" in response.read()

            quit_request = Request(f"{origin}/cmd", data=b'{"cmd":"quit","args":{}}', headers={
                "Content-Type": "application/json",
                "Origin": origin,
                "X-Storm-Token": token,
                "Cookie": f"storm_token_{port}={token}",
            })
            with urlopen(quit_request, timeout=15) as response:
                assert json.load(response)["ok"]
            assert process.wait(timeout=30) == 0
            assert not path.exists()
            assert lock.acquire(), "STORM did not release the instance lock"
            lock.release()
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium", action="store_true")
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    with TemporaryDirectory(prefix="storm-ci-") as folder:
        smoke(Path(folder).resolve(), args.chromium)
