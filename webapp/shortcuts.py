"""The icon that starts STORM's app: a macOS app bundle, a Linux .desktop
file, a Windows shortcut. Each runs ``python -m webapp`` from the storm
environment, so a second click opens another tab on the running server."""
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "STORM"


def _python() -> str:
    return sys.executable


def mac_app(dest: Path) -> Path:
    """``STORM Web.app``: the launcher script is the bundle's executable, with
    the project and Python baked in as the desktop's launcher bakes them."""
    app = dest / f"{NAME}.app"
    macos, resources = app / "Contents" / "MacOS", app / "Contents" / "Resources"
    macos.mkdir(parents=True, exist_ok=True)
    resources.mkdir(parents=True, exist_ok=True)
    (app / "Contents" / "Info.plist").write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key><string>{NAME}</string>
    <key>CFBundleDisplayName</key><string>{NAME}</string>
    <key>CFBundleIdentifier</key><string>edu.ou.nssl.storm.web</string>
    <key>CFBundleExecutable</key><string>launch</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleIconFile</key><string>storm</string>
    <key>LSUIElement</key><true/>
</dict>
</plist>
""", encoding="utf-8")
    shutil.copy2(ROOT / "storm.icns", resources / "storm.icns")
    script = macos / "launch"
    # certifi's CA bundle: an app bundle doesn't inherit the system's certificates
    script.write_text(f"""#!/bin/bash
export PATH="{Path(_python()).parent}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
CERTS="$("{_python()}" -c 'import certifi; print(certifi.where())' 2>/dev/null)"
if [ -f "$CERTS" ]; then export SSL_CERT_FILE="$CERTS" REQUESTS_CA_BUNDLE="$CERTS"; fi
cd "{ROOT}"
exec "{_python()}" -m webapp "$@"
""", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return app


def linux_desktop(apps: Path) -> Path:
    apps.mkdir(parents=True, exist_ok=True)
    file = apps / "storm-web.desktop"
    icon = ROOT / "storm.png"
    file.write_text(
        "[Desktop Entry]\n"
        f"Name={NAME}\n"
        "Comment=Severe Thunderstorm Observation and Reconnaissance Monitor, in a browser\n"
        f'Exec="{_python()}" -m webapp\n'
        f"Path={ROOT}\n"
        f"Icon={icon if icon.is_file() else 'storm'}\n"
        "Terminal=false\nType=Application\nCategories=Science;\n", encoding="utf-8")
    file.chmod(0o755)
    return file


def windows_shortcut(desktop: Path) -> Path:
    """A .lnk to pythonw.exe (no console window) running the launcher."""
    pythonw = Path(_python()).with_name("pythonw.exe")
    target = pythonw if pythonw.is_file() else Path(_python())
    link = desktop / f"{NAME}.lnk"

    def q(text):
        return "'" + str(text).replace("'", "''") + "'"
    icon = ROOT / "storm.ico"
    script = (f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut({q(link)}); "
              f"$s.TargetPath = {q(target)}; $s.Arguments = '-m webapp'; "
              f"$s.WorkingDirectory = {q(ROOT)}; "
              + (f"$s.IconLocation = {q(icon)}; " if icon.is_file() else "") + "$s.Save()")
    subprocess.check_call(["powershell", "-NoProfile", "-NonInteractive", "-Command", script])
    return link


def install() -> int:
    home = Path.home()
    desktop = home / "Desktop"
    if sys.platform == "darwin":
        made = mac_app(ROOT)
        if desktop.is_dir():
            link = desktop / made.name
            if link.is_symlink() or link.exists():
                link.unlink()
            os.symlink(made, link)
    elif sys.platform == "win32":
        made = windows_shortcut(desktop if desktop.is_dir() else home)
    else:
        made = linux_desktop(home / ".local" / "share" / "applications")
        if desktop.is_dir():
            shutil.copy2(made, desktop / made.name)
    print(f"made {made}")
    return 0
