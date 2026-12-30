"""Automated browser interaction tests for the offline graph.html visualization.

These tests use Playwright (Chromium) and a real generated graph.html so that
the full client-side interaction path is exercised.  They are *not* unit tests
of Python logic.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

try:
    from playwright.sync_api import sync_playwright
except Exception as exc:  # pragma: no cover - environment dependent
    pytest.skip(f"Playwright unavailable: {exc}", allow_module_level=True)

GRAPH_HTML = Path(
    r"C:\Users\Deepan B\AppData\Local\Temp\kh_test_repo\.kitehut\visualization\graph.html"
)


@pytest.fixture(scope="module")
def browser_page():
    if not GRAPH_HTML.exists():
        pytest.skip("graph.html fixture not present")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        console_errors: list[str] = []
        failed_requests: list[str] = []
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("requestfailed", lambda req: failed_requests.append(req.url))
        page.goto(GRAPH_HTML.as_uri(), wait_until="networkidle")
        yield page, console_errors, failed_requests
        browser.close()


def test_initial_render(browser_page):
    page, console_errors, failed_requests = browser_page
    assert page.locator("#c").is_visible()
    counts = page.locator("#counts").inner_text()
    assert "node" in counts.lower()
    assert not console_errors, console_errors
    assert not failed_requests, failed_requests


def test_search(browser_page):
    page, console_errors, failed_requests = browser_page
    page.fill("#q", "foo")
    page.wait_for_timeout(200)
    page.fill("#q", "")
    assert not console_errors, console_errors


def test_filters(browser_page):
    page, console_errors, failed_requests = browser_page
    checkboxes = page.locator("input[data-node], input[data-edge], input[data-cert]")
    assert checkboxes.count() >= 1
    for i in range(min(3, checkboxes.count())):
        checkboxes.nth(i).click()
    assert not console_errors, console_errors


def test_zoom_and_reset(browser_page):
    page, console_errors, failed_requests = browser_page
    page.click("#fitbtn")
    page.wait_for_timeout(100)
    page.click("#c")
    page.keyboard.press("+")
    page.wait_for_timeout(100)
    page.click("#reset")
    assert not console_errors, console_errors


def test_keyboard_pan(browser_page):
    page, console_errors, failed_requests = browser_page
    page.click("#c")
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("0")
    assert not console_errors, console_errors


def test_no_innerhtml_with_repo_data(browser_page):
    page, console_errors, failed_requests = browser_page
    html = GRAPH_HTML.read_text(encoding="utf-8")
    # The renderer must not use innerHTML with repository-controlled content.
    assert "innerHTML" not in html
    assert not console_errors, console_errors
