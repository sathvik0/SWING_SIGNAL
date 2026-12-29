"""Run the app on this computer: refresh the data, then open it in the browser.

refresh.bat starts this on Windows; on Mac or Linux run `python scripts/local_app.py`.
While the window stays open, the app also refreshes by itself (day trading every 5 minutes
in market hours, the swing scan after the close) and its Refresh buttons work.

  --history      load the whole 10-year futures and delivery history first (over an hour, once)
  --no-browser   don't open the browser
  --once         stop when the refresh is done
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
import zipfile
from io import BytesIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "frontend" / "dist"
PORT = 8000
UI_ZIP = os.environ.get("SWING_UI_ZIP", "https://sathvik0.github.io/SWING_SIGNAL/ui.zip")


def say(text: str) -> None:
    print(f"  {text}", flush=True)


def call(path: str, method: str = "GET", timeout: float = 10):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def app_running() -> bool:
    """Is our app on the port? Raises if another program is."""
    try:
        ours = call("/openapi.json", timeout=5).get("info", {}).get("title") == "Swing Scanner"
    except urllib.error.URLError as e:
        if isinstance(e, urllib.error.HTTPError):
            ours = False
        else:
            return False  # nothing there
    except (OSError, ValueError, AttributeError):
        ours = False
    if not ours:
        raise SystemExit(f"  Another program is using port {PORT}. Close it and try again.")
    return True


# ------------------------------------------------------------------ the web pages
def ui_version() -> str:
    """Changes whenever the source of the pages changes."""
    h = hashlib.sha1()
    for f in sorted((ROOT / "frontend" / "src").rglob("*")):
        if f.is_file():
            h.update(f.relative_to(ROOT).as_posix().encode() + f.read_bytes())
    return h.hexdigest()


def download_ui() -> bool:
    """The ready-made pages that the website publishes, so Node.js isn't needed."""
    try:
        with urllib.request.urlopen(UI_ZIP, timeout=60) as r:
            z = zipfile.ZipFile(BytesIO(r.read()))
        if "index.html" not in z.namelist():
            return False
        shutil.rmtree(DIST, ignore_errors=True)
        z.extractall(DIST)
        return True
    except (OSError, zipfile.BadZipFile):
        return False


def build_ui() -> bool:
    npm = shutil.which("npm")
    if not npm:
        return False
    run = lambda *a: subprocess.run([npm, *a], cwd=ROOT / "frontend").returncode == 0  # noqa: E731
    return run("ci", "--no-audit", "--no-fund") and run("run", "build")


def ensure_ui() -> None:
    stamp, version = DIST / ".version", ui_version()
    if (DIST / "index.html").exists() and stamp.exists() and stamp.read_text() == version:
        return
    say("Getting the web pages...")
    if download_ui() or build_ui():
        stamp.write_text(version)
    elif (DIST / "index.html").exists():
        say("Could not get the newest pages. Using the ones from last time.")
    else:
        raise SystemExit("  Could not get the web pages. Check the internet connection and try "
                         "again.")


# ------------------------------------------------------------------ the app
def start_server() -> subprocess.Popen:
    (ROOT / "logs").mkdir(exist_ok=True)
    log = open(ROOT / "logs" / "local_app.log", "w", encoding="utf-8")  # noqa: SIM115
    p = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.api.app:app", "--host", "127.0.0.1",
         "--port", str(PORT)],
        cwd=ROOT, env={**os.environ, "PYTHONUTF8": "1", "AUTO_BOOTSTRAP": "0"},
        stdout=log, stderr=subprocess.STDOUT)
    for _ in range(120):
        if p.poll() is not None:
            raise SystemExit("  The app could not start. Details: logs/local_app.log")
        try:
            call("/api/health", timeout=2)
            return p
        except OSError:
            time.sleep(1)
    p.terminate()
    raise SystemExit("  The app did not start within 2 minutes. Details: logs/local_app.log")


def refresh() -> bool:
    try:
        job = call("/api/scan", "POST", timeout=30)
    except urllib.error.HTTPError as e:
        if e.code != 409:
            raise
        say("A refresh is already running. Its progress is at the top of the page.")
        return True
    t0 = shown = time.time()
    while True:
        time.sleep(2)
        try:
            j = call(f"/api/jobs/{job['id']}", timeout=60)
        except TimeoutError:  # busy calculating
            continue
        if j["status"] != "running":
            break
        if time.time() - shown >= 60:
            shown = time.time()
            say(f"...still working, {round((shown - t0) / 60)} min")
    if j["status"] == "error":
        say(f"The refresh failed: {j['error']}")
        say("The last good data is still there. Details: logs/swing.log")
        return False
    say(f"Refreshed in {max(1, round((time.time() - t0) / 60))} min: "
        f"{(j.get('result') or {}).get('signals', 0)} signals.")
    return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="refresh")
    ap.add_argument("--history", action="store_true")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--once", action="store_true")
    a = ap.parse_args(argv)
    url = f"http://localhost:{PORT}"
    running = app_running()
    if a.history:
        if running:
            raise SystemExit("  Close the other Swing Scanner window first.")
        say("Loading the futures and delivery history. Over an hour the first time; you can "
            "stop and carry on later.")
        subprocess.run([sys.executable, "-m", "backend.data.fno_cli", "update"], cwd=ROOT)
    ensure_ui()
    server = None if running else start_server()
    try:
        first = not (ROOT / "data" / "snapshot" / "summary.json").exists()
        if first:
            say("First run: downloading 10 years of prices and testing every strategy.")
            say("This can take 30 minutes or more. The page opens when it is ready.")
        else:
            say("Refreshing. This takes a few minutes, and longer about once a week, when the "
                "strategies are tested again.")
            if not a.no_browser:
                say("The page is opening now. It updates itself when this is done.")
                webbrowser.open(url)
        ok = refresh()
        if first and ok and not a.no_browser:
            webbrowser.open(url)
        if a.once or server is None:
            return 0 if ok else 1
        say("")
        say(f"The app is at {url}")
        say("Keep this window open while you use it. Close it to stop the app.")
        server.wait()
        return 0
    except KeyboardInterrupt:
        return 0
    finally:
        if server and server.poll() is None:
            server.terminate()
            server.wait(20)


if __name__ == "__main__":
    sys.exit(main())
