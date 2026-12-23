"""Browser smoke test of the Streamlit work surface (drives the locally installed Google Chrome via Playwright).

Usage (API and UI already running):
    uv run --group e2e python scripts/ui_smoke.py [--url http://127.0.0.1:8506] [--screenshots docs/screenshots]

Flow: load → draft plan for the default seeded scenario → approve → start → wait for brief → inspect evidence →
check for tracebacks → optional screenshots at desktop and narrow widths.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright

_CONTENT_HEIGHT_JS = """() => {
  const el = document.querySelector('[data-testid="stMain"]')
    || document.querySelector('[data-testid="stAppViewContainer"]');
  return el ? el.scrollHeight : document.body.scrollHeight;
}"""


def capture(page: Page, path: Path, max_height: int = 4800) -> None:
    """Screenshot the whole Streamlit page.

    Streamlit scrolls inside its own container, so Playwright's full_page only sees the first viewport.
    Grow the viewport to the content height instead, capture, then restore it.
    """
    size = page.viewport_size or {"width": 1440, "height": 1000}
    height = min(max(int(page.evaluate(_CONTENT_HEIGHT_JS)) + 40, size["height"]), max_height)
    page.set_viewport_size({"width": size["width"], "height": height})
    page.wait_for_timeout(800)
    page.screenshot(path=str(path))
    page.set_viewport_size(size)


def run(page: Page, url: str, shots: Path | None) -> None:
    page.goto(url, wait_until="networkidle")
    expect(page.get_by_text("FIXTURE · no LLM")).to_be_visible(timeout=30_000)
    page.get_by_role("button", name="Draft research plan").click()
    expect(page.get_by_text("2 · Review and approve the plan")).to_be_visible(timeout=20_000)
    expect(page.get_by_text("draft — needs approval")).to_be_visible()
    if shots:
        capture(page, shots / "plan-review.png")
    page.get_by_role("button", name="Approve plan v1").click()
    expect(page.get_by_text("approved", exact=True)).to_be_visible(timeout=20_000)
    page.get_by_role("button", name="Start research").click()
    expect(page.get_by_text("3 · Research progress")).to_be_visible(timeout=20_000)
    page.wait_for_timeout(2500)  # mid-run: workers and budget meters are live
    if shots:
        capture(page, shots / "progress.png")
    expect(page.get_by_text("4 · Decision brief")).to_be_visible(timeout=90_000)
    expect(page.get_by_role("button", name="⬇ Export Markdown brief")).to_be_visible()
    expect(page.get_by_text("Evidence inspector")).to_be_visible()
    page.wait_for_timeout(1500)
    body = page.inner_text("body")
    for bad in ("Traceback", "StreamlitAPIException", "Could not "):
        if bad in body:
            raise AssertionError(f"UI shows an error marker: {bad!r}")
    page.get_by_role("tab", name="Evaluation").click()
    expect(page.get_by_text("holdout split", exact=False)).to_be_visible(timeout=10_000)
    if "Traceback" in page.inner_text("body"):
        raise AssertionError("Evaluation tab shows a Traceback")
    page.get_by_role("tab", name="Research").click()
    if shots:
        capture(page, shots / "brief.png")
        page.get_by_role("tab", name="Corpus").click()
        page.wait_for_timeout(1000)
        capture(page, shots / "corpus.png", max_height=1800)
        page.get_by_role("tab", name="Research").click()
        page.set_viewport_size({"width": 430, "height": 900})
        page.wait_for_timeout(1500)
        page.screenshot(path=str(shots / "narrow.png"), full_page=False)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8506")
    ap.add_argument("--screenshots", type=Path, default=None)
    args = ap.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        try:
            run(page, args.url, args.screenshots)
        finally:
            browser.close()
    print("UI smoke passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
