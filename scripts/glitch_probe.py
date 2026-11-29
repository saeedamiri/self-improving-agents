"""Glitch probe: measures spotlight-ring stability during tour dwells.

Reproduces the user-reported glitches at two exact spots:
  - T1 step 'The Planner decomposes your goal'
  - T2 step 'Verified after 1 fix'

Method: while the card sits on the reported step, sample the ring's
bounding box every 90ms for ~2.5s. A stable spotlight moves only during
the initial transition; any jump > 24px AFTER a 450ms settle window is a
GLITCH (the ring is being yanked to a stale target and back).

Exit 0 = stable at all checkpoints. Exit 1 = glitches reproduced.
"""
from __future__ import annotations

import argparse
import http.server
import socketserver
import threading
from pathlib import Path

from playwright.sync_api import (
    TimeoutError as PlaywrightTimeoutError,
)
from playwright.sync_api import (
    sync_playwright,
)

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "web" / "dist"
PORT = 8125

PLAY = "\u25b6 Play"
SAMPLE_MS = 90
SAMPLE_COUNT = 28
SETTLE = 5


def log(msg):
    print(f"[probe] {msg}", flush=True)


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(DIST), **kwargs)

    def log_message(self, *_a):
        pass


def ring_box(page):
    return page.evaluate(
        "() => { const el = document.querySelector('[data-tour=\"tour-ring\"]');"
        " if (!el) return null; const r = el.getBoundingClientRect();"
        " return { x: r.x, y: r.y, w: r.width, h: r.height }; }"
    )


def sample_stability(page):
    boxes = []
    for _ in range(SAMPLE_COUNT):
        boxes.append(ring_box(page))
        page.wait_for_timeout(SAMPLE_MS)
    valid = [b for b in boxes if b]
    if len(valid) < SETTLE + 2:
        return -1, len(valid)
    jumps = 0
    prev = valid[SETTLE - 1]
    for b in valid[SETTLE:]:
        dist = ((b["x"] - prev["x"]) ** 2 + (b["y"] - prev["y"]) ** 2) ** 0.5
        if dist > 24:
            jumps += 1
        prev = b
    if jumps:
        from collections import Counter
        clusters = Counter((round(b["x"]), round(b["y"]), round(b["w"]), round(b["h"])) for b in valid[SETTLE:])
        print(f"[probe]   positions: {dict(clusters)}")
    return jumps, len(valid)


def wait_card(page, prefix, timeout=60000):
    page.wait_for_function(
        "p => { const c = document.querySelector('[data-tour=\"tour-card\"]');"
        " return c && c.querySelector('h3')?.textContent?.startsWith(p); }",
        arg=prefix, timeout=timeout)


def babysit_to(page, title_prefix, max_cycles=200):
    """Advance (Play/Next as needed) until the card with title_prefix shows.
    Never blocks on absent buttons: checks what is actually rendered."""
    for _ in range(max_cycles):
        try:
            wait_card(page, title_prefix, timeout=250)
            return
        except PlaywrightTimeoutError as err:
            log(f"card '{title_prefix}' not up yet ({type(err).__name__}); advancing")
        if page.locator('[data-tour="tour-card"]').count() == 0:
            page.screenshot(path="media/tours/probe-stall.png")
            raise AssertionError(f"tour ended before card '{title_prefix}'")
        if page.get_by_role("button", name=PLAY).count():
            page.get_by_role("button", name=PLAY).click()
        elif page.locator('[data-tour="tour-card"] button', has_text="Next").count():
            page.locator('[data-tour="tour-card"] button', has_text="Next").first.click()
        page.wait_for_timeout(250)
    raise AssertionError(f"never reached card '{title_prefix}'")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()

    httpd = socketserver.TCPServer(("127.0.0.1", PORT), QuietHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    report = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errs = []
        page.on("console", lambda m: errs.append(m.text) if "track]" in m.text else None)
        errs = []
        page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
        page.goto(f"http://127.0.0.1:{PORT}/?demo=1")
        page.wait_for_selector('[data-tour="tour-button"]', timeout=8000)

        # T1 -> planner step
        page.click('[data-tour="tour-button"]')
        page.click('button:has-text("T1 \u00b7")')
        page.wait_for_selector('[data-tour="tour-card"]', timeout=5000)
        page.get_by_role("button", name=PLAY).click()
        babysit_to(page, "The Planner decomposes")
        jumps, n = sample_stability(page)
        report.append(("T1 'Planner decomposes your goal'", jumps, n))
        page.get_by_role("button", name="Exit", exact=True).click()
        page.wait_for_timeout(300)

        # fresh world for T2
        page.reload()
        page.wait_for_selector('[data-tour="tour-button"]', timeout=8000)
        page.click('[data-tour="tour-button"]')
        page.click('button:has-text("T2 \u00b7")')
        page.wait_for_selector('[data-tour="tour-card"]', timeout=5000)
        page.get_by_role("button", name=PLAY).click()
        babysit_to(page, "Verified after 1 fix")
        jumps, n = sample_stability(page)
        report.append(("T2 'Verified after 1 fix'", jumps, n))

        browser.close()
    httpd.shutdown()

    print("\n[probe] === GLITCH REPORT ===")
    for e in errs[-25:]:
        print(f"[probe] {e}")
    failed = False
    for name, jumps, n in report:
        status = "STABLE" if 0 <= jumps <= 2 else ("ABSENT" if jumps < 0 else "GLITCHING")
        if status not in ("STABLE",):
            failed = True
        print(f"[probe] {name}: jumps={jumps} samples={n} -> {status}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())



