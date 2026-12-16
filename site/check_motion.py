"""Exercise the staged homepage offline at the production path."""

import sys
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error, Page, Route, expect, sync_playwright

ROOT = Path(sys.argv[1]).resolve()
PREFIX = "/pounce/"


def asset(route: Route) -> None:
    """Only serve files under the staged site. No fallback to the live site."""
    url = urlsplit(route.request.url)
    path = (ROOT / (url.path.removeprefix(PREFIX) or "index.html")).resolve()
    if url.path.startswith(PREFIX) and path.is_relative_to(ROOT) and path.is_file():
        route.fulfill(path=path)
    else:
        route.abort()


def exercise(page: Page) -> None:
    time = page.locator("#elapsed")
    time.fill("500")
    page.locator('[data-mode="buffer"]').click()
    expect(time).to_have_value("500")
    expect(page.locator("#first span")).to_have_text("waiting")
    page.locator("[data-plume-timeline]").evaluate("el => el.replaceWith(el.cloneNode(true))")
    page.wait_for_function(
        "!!PlumeMotion.getTimeline(document.querySelector('[data-plume-timeline]'))"
    )
    expect(time).to_have_value("500")
    expect(page.locator("#first span")).to_have_text("waiting")
    expect(page.locator("#explain")).to_contain_text("Buffered")
    page.locator('[data-mode="stream"]').click()
    expect(page.locator("#explain")).to_contain_text("Streaming")
    expect(page.locator("#first span")).to_have_text("0.00 s")
    expect(page.locator("#last span")).to_have_text("waiting")
    expect(time).to_have_attribute("aria-valuetext", "500 milliseconds, first received")
    if not page.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches"):
        page.locator("#play").evaluate("button => { button.click(); button.click(); }")
        expect(page.locator("#play")).to_have_text("Resume")
        expect(time).to_have_value("500")
    time.press("Home")
    page.locator("#play").click()
    if (
        page.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches")
        and time.input_value() != "1000"
    ):
        raise ValueError("The reduced-motion trace must finish immediately")
    expect(page.locator("#last span")).to_have_text("1.00 s")
    time.press("Home")
    expect(page.locator("#last span")).to_have_text("waiting")


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    for width, preference in [(1280, "no-preference"), (375, "reduce")]:
        tab = browser.new_page(viewport={"width": width, "height": 900}, reduced_motion=preference)
        errors: list[Error] = []
        tab.on("pageerror", lambda error, bucket=errors: bucket.append(error))
        tab.route("**/*", asset)
        tab.goto("https://localhost" + PREFIX)
        exercise(tab)
        if preference == "reduce":
            frames = tab.evaluate("""() => {
                const clock = PlumeMotion.getTimeline(document.querySelector('[data-plume-timeline]'));
                const frames = [];
                const unsubscribe = clock.subscribe(p => frames.push(p));
                clock.seek(1);
                frames.length = 0;
                document.querySelector('#play').click();
                unsubscribe();
                return frames;
            }""")
            if frames != [1]:
                raise ValueError("Reduced-motion replay must announce only the final state.")
        if tab.evaluate("document.documentElement.scrollWidth > innerWidth + 1"):
            raise ValueError(f"Horizontal overflow at {width}px")
        if errors:
            raise ExceptionGroup("Homepage script errors", errors)
        tab.close()
    browser.close()
