"""Browser E2E for ALL demo-mode tours (P3/P4 acceptance).

Plays every tour headlessly against the real UI + story transport and
asserts each arc's terminal state. Screenshots land in media/tours/.

Usage:
    .venv\\Scripts\\python.exe scripts\\tour_smoke.py [--headed] [--only T1]
"""

from __future__ import annotations

import argparse
import http.server
import socketserver
import threading
from pathlib import Path

from playwright.sync_api import Page, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "web" / "dist"
PORT = 8123
SHOTS = ROOT / "media" / "tours"

PLAY = "▶ Play"
NEXT = "Next →"


def log(msg: str) -> None:
    print(f"[tour-smoke] {msg}", flush=True)


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(DIST), **kwargs)

    def log_message(self, *_a):
        pass


def close_modals(page: Page) -> None:
    """Close any governance consoles left open by a finished tour."""
    for _ in range(4):
        btns = page.get_by_role("button", name="close", exact=True)
        if btns.count() == 0:
            return
        btns.first.click()
        page.wait_for_timeout(250)


def play_tour(page: Page, tour_id: str, *, max_steps: int = 80) -> None:
    """Open the picker, start `tour_id`, then babysit: press Play/Next
    whenever the card parks, until the overlay closes or steps run out."""
    page.click('[data-tour="tour-button"]')
    page.click(f'button:has-text("{tour_id} ·")')
    page.wait_for_selector('[data-tour="tour-card"]', timeout=5000)
    for _ in range(max_steps):
        if page.locator('[data-tour="tour-card"]').count() == 0:
            return
        label = page.locator('[data-tour="tour-card"] button').first.inner_text()
        if PLAY in label:
            page.get_by_role("button", name=PLAY).click()
        elif "Next" in label:
            page.wait_for_timeout(900)
            if page.locator('[data-tour="tour-card"]').count() == 0:
                return
            label2 = page.locator('[data-tour="tour-card"] button').first.inner_text()
            if PLAY in label2:
                page.get_by_role("button", name=PLAY).click()
            else:
                page.get_by_role("button", name=NEXT).click()
        page.wait_for_timeout(800)
    card = page.locator('[data-tour="tour-card"]')
    if card.count():
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"stall-{tour_id}.png"))
        log(f"stalled at: {card.inner_text()[:200]}")
    raise AssertionError(f"tour {tour_id} did not finish within {max_steps} babysit cycles")


def wait_badge(page: Page, status: str, timeout: int = 40000) -> None:
    page.wait_for_function(
        "s => document.querySelector('[data-tour=\"run-status-badge\"]')?.textContent?.trim() === s",
        arg=status, timeout=timeout,
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--only", default=None, help="run a single tour id, e.g. T2")
    args = ap.parse_args()

    httpd = socketserver.TCPServer(("127.0.0.1", PORT), QuietHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    log(f"serving dist on :{PORT}")

    failures: list[str] = []
    only = args.only.upper() if args.only else None

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors: list[str] = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

        page.goto(f"http://127.0.0.1:{PORT}/?demo=1")
        page.wait_for_selector('[data-tour="tour-button"]', timeout=8000)

        if not only or only == "T1":
            play_tour(page, "T1")
            wait_badge(page, "completed")
            feed = page.inner_text('[data-tour="feed-panel"]')
            for m in ("plan.created", "approval.received", "deploy.completed", "run.finished"):
                if m not in feed:
                    failures.append(f"T1 feed missing {m}")
            page.screenshot(path=str(SHOTS / "t1-04-completed.png"))
            log("T1 Quickstart OK")

        if not only or only == "T2":
            play_tour(page, "T2")
            wait_badge(page, "completed")
            feed = page.inner_text('[data-tour="feed-panel"]')
            for m in ("test.completed round 1: FAILED", "bug.found", "fix.applied",
                      "test.completed round 2: PASSED"):
                if m not in feed:
                    failures.append(f"T2 feed missing '{m}'")
            page.screenshot(path=str(SHOTS / "t2-completed.png"))
            log("T2 Self-repair OK (fail -> fix -> retest -> completed)")

        if not only or only == "T3":
            play_tour(page, "T3")
            page.wait_for_selector('[data-tour="org-ledger"]', timeout=10000)
            ledger = page.inner_text('[data-tour="org-ledger"]')
            if "succeeded" not in ledger:
                failures.append("T3 ledger missing succeeded refund entry")
            page.screenshot(path=str(SHOTS / "t3-ledger.png"))
            log("T3 Orgs & security OK (refund approved, ledger written)")
            close_modals(page)

        if not only or only == "T4":
            play_tour(page, "T4")
            page.wait_for_selector('[data-tour="autonomy-program-1"]', timeout=10000)
            prog = page.inner_text('[data-tour="autonomy-program-1"]')
            if "active" not in prog:
                failures.append("T4 program not active after review continue")
            page.screenshot(path=str(SHOTS / "t4-autonomy.png"))
            log("T4 Flywheel OK (proposal -> promote -> models -> program active)")
            close_modals(page)

        if not only or only == "T5":
            play_tour(page, "T5")
            log("T5 Grand tour OK")
            close_modals(page)

        # ---- REPLAY regression: the story world must reset per tour start ----
        if not only:
            page.click('[data-tour="tour-button"]')
            page.click('button:has-text("T4 ·")')
            page.wait_for_selector('[data-tour="tour-card"]', timeout=5000)
            page.get_by_role("button", name=PLAY).click()
            try:
                page.wait_for_selector('[data-tour="skill-proposal-1"]', timeout=20000)
                log("REPLAY OK: T4 restarted from a pristine world")
            except PlaywrightTimeoutError:
                failures.append("REPLAY: second T4 run found no fresh proposal (world not reset)")
            page.get_by_role("button", name="Exit", exact=True).click()
            page.wait_for_timeout(300)
            close_modals(page)

        real_errors = [e for e in errors if "favicon" not in e]
        if real_errors:
            failures.append(f"console errors: {real_errors[:3]}")
        browser.close()
    httpd.shutdown()

    if failures:
        for f in failures:
            log(f"FAIL: {f}")
        return 1
    log("ALL TOURS OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
