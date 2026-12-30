"""Browser tests for generated, standalone graph visualizations."""

from __future__ import annotations

import re
from pathlib import Path

from playwright.sync_api import sync_playwright


def _open_graph(path: Path):
    """Open a generated graph and collect browser failures for assertions."""
    playwright = sync_playwright().start()
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page()
    console_errors: list[str] = []
    failed_requests: list[str] = []
    page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
    page.on("pageerror", lambda error: console_errors.append(str(error)))
    page.on("requestfailed", lambda req: failed_requests.append(req.url))
    page.goto(path.as_uri(), wait_until="load")
    return playwright, browser, page, console_errors, failed_requests


def test_generated_graph_renders_and_supports_interaction(analyzed):
    repo, _ = analyzed
    graph_html = repo / ".kitehut" / "visualization" / "graph.html"
    assert graph_html.is_file()
    playwright, browser, page, console_errors, failed_requests = _open_graph(graph_html)
    try:
        assert page.locator("#c").is_visible()
        assert "node" in page.locator("#counts").inner_text().lower()
        assert page.locator("input[data-node]").count() >= 1

        page.fill("#q", "Engine")
        assert page.locator("#right").is_visible()
        page.locator("input[data-node]").first.uncheck()
        page.locator("input[data-node]").first.check()
        page.click("#fitbtn")
        page.locator("#c").focus()
        page.keyboard.press("+")
        page.keyboard.press("ArrowRight")
        page.keyboard.press("0")
        page.click("#reset")

        html = graph_html.read_text(encoding="utf-8")
        assert "Content-Security-Policy" in html
        assert "default-src 'none'" in html
        assert "innerHTML" not in html
        assert not console_errors, console_errors
        assert not failed_requests, failed_requests
    finally:
        browser.close()
        playwright.stop()


def test_empty_graph_loads_with_empty_state(tmp_path):
    from app.code_graph.builder import CodeGraphBuilder
    from app.knowledge.visualize import render_html

    graph = CodeGraphBuilder(str(tmp_path)).build().graph
    html_path = tmp_path / "empty.html"
    html_path.write_text(render_html(graph), encoding="utf-8")
    playwright, browser, page, console_errors, failed_requests = _open_graph(html_path)
    try:
        assert page.locator("#c").is_visible()
        assert page.locator("#empty").is_visible()
        assert not console_errors, console_errors
        assert not failed_requests, failed_requests
    finally:
        browser.close()
        playwright.stop()


def test_malformed_graph_data_shows_error_state(tmp_path):
    from app.code_graph.builder import CodeGraphBuilder
    from app.knowledge.visualize import render_html

    graph = CodeGraphBuilder(str(tmp_path)).build().graph
    html = render_html(graph)
    html = re.sub(
        r'(<script id="data" type="application/json">).*?(</script>)',
        r'\1{"nodes":[}\2',
        html,
        count=1,
        flags=re.DOTALL,
    )
    html_path = tmp_path / "malformed.html"
    html_path.write_text(html, encoding="utf-8")
    playwright, browser, page, console_errors, failed_requests = _open_graph(html_path)
    try:
        assert page.locator("#error").is_visible()
        assert not failed_requests, failed_requests
    finally:
        browser.close()
        playwright.stop()
