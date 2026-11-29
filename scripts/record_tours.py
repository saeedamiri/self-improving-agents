"""Record the demo tours as video assets (docs/DEMO_TOUR_PLAN.md P4).

Playwright drives the real dashboard in demo mode and records each tour to
WebM (built-in, no ffmpeg needed). If ffmpeg IS on PATH, each WebM is also
converted to MP4 + a looping GIF for embeds.

Output: media/tours/T1-quickstart.webm (etc.)

Usage:
    .venv\\Scripts\\python.exe scripts\\record_tours.py [--headed] [--only T1]
"""

from __future__ import annotations

import argparse
import http.server
import shutil
import socketserver
import subprocess
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "web" / "dist"
PORT = 8124
OUT = ROOT / "media" / "tours"

NAMES = {
    "T1": "quickstart",
    "T2": "self-repair",
    "T3": "orgs-security",
    "T4": "flywheel",
    "T5": "grand-tour",
}

# reuse the E2E babysitter
import importlib.util

_spec = importlib.util.spec_from_file_location(
    "tour_smoke", Path(__file__).resolve().parent / "tour_smoke.py")
_smoke = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_smoke)


def log(msg: str) -> None:
    print(f"[record] {msg}", flush=True)


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(DIST), **kwargs)

    def log_message(self, *_a):
        pass


def convert_with_ffmpeg(webm: Path) -> None:
    if shutil.which("ffmpeg") is None:
        log("ffmpeg not on PATH - keeping WebM only")
        return
    mp4 = webm.with_suffix(".mp4")
    subprocess.run(["ffmpeg", "-y", "-i", str(webm),
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "23",
                    str(mp4)], check=True, capture_output=True)
    gif = webm.with_suffix(".gif")
    subprocess.run(["ffmpeg", "-y", "-i", str(mp4), "-vf",
                    "fps=12,scale=720:-1:flags=lanczos,split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse",
                    str(gif)], check=True, capture_output=True)
    log(f"ffmpeg -> {mp4.name} + {gif.name}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--only", default=None)
    args = ap.parse_args()
    only = args.only.upper() if args.only else None

    OUT.mkdir(parents=True, exist_ok=True)
    httpd = socketserver.TCPServer(("127.0.0.1", PORT), QuietHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed)
        for tid, name in NAMES.items():
            if only and tid != only:
                continue
            ctx = browser.new_context(
                viewport={"width": 1280, "height": 720},
                record_video_dir=str(OUT),
                record_video_size={"width": 1280, "height": 720},
            )
            page = ctx.new_page()
            page.goto(f"http://127.0.0.1:{PORT}/?demo=1")
            page.wait_for_selector('[data-tour="tour-button"]', timeout=8000)
            log(f"recording {tid} ({name})...")
            _smoke.play_tour(page, tid)
            page.wait_for_timeout(800)   # let the final frame breathe
            video = page.video
            ctx.close()
            raw = video.path()
            dest = OUT / f"{tid}-{name}.webm"
            shutil.move(raw, dest)
            log(f"saved {dest.name} ({dest.stat().st_size // 1024} KB)")
            convert_with_ffmpeg(dest)
        browser.close()
    httpd.shutdown()
    log("done - assets in media/tours/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
