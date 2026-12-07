"""Headless-Chromium smoke test of edits/review.html over file:// (needs `pip install playwright`).

usage: smoke_review_page.py PATH/review.html [OUT_DECISIONS.jsonl]
Checks: page renders cards, no console/page errors, keyboard accept/reject/undo, filters, tab switch,
localStorage survives reload, decisions.jsonl export has exactly the decided ids."""
import json
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

page_path = Path(sys.argv[1]).resolve()
out = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(tempfile.mkdtemp()) / "decisions.jsonl"
errors = []
with sync_playwright() as p:
    import os
    exe = os.environ.get("CHROME_PATH")
    try:
        b = p.chromium.launch(executable_path=exe) if exe else p.chromium.launch()
    except Exception:
        b = p.chromium.launch(executable_path="/usr/bin/google-chrome")
    ctx = b.new_context(accept_downloads=True, viewport={"width": 1100, "height": 900})
    pg = ctx.new_page()
    pg.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(page_path.as_uri())
    cards = pg.locator("article.card")
    has_cands = pg.locator("#tabC").is_visible()
    pg.select_option("#fSrc", "A")               # Pass A rows are never blocked; blocked Gemini rows have no buttons
    assert cards.count() == 100, cards.count()
    total = pg.inner_text("#cnt")
    assert "pending" in total, total
    def edit_id(card):
        return card.locator(".meta span").evaluate_all("els => els.map(e => e.textContent).find(t => /^[ABC]-/.test(t))")
    first_id = edit_id(cards.nth(0))
    second_id = edit_id(cards.nth(1))
    assert first_id and first_id[0] in "AB" and second_id, (first_id, second_id)
    cards.nth(0).focus()
    pg.keyboard.press("a")                      # accept first
    pg.keyboard.press("j"); pg.keyboard.press("r")   # move on, reject second
    classes = pg.locator("article.card").evaluate_all("els => els.slice(0,3).map(e => e.className)")
    assert "accepted" in classes[0] and "rejected" in classes[1], classes
    pg.keyboard.press("u")                      # undo the second
    assert "rejected" not in pg.locator("article.card").nth(1).get_attribute("class")
    # filter by category
    cats = pg.eval_on_selector("#fCat", "e => [...e.options].map(o => o.value).filter(Boolean)")
    assert cats, cats
    pg.select_option("#fCat", cats[0])
    shown = pg.inner_text("#cnt")
    pg.select_option("#fCat", "")
    if pg.locator("#fSrc").count():
        pg.select_option("#fSrc", "B")
        src_shown = pg.inner_text("#cnt")
        assert "Gemini" in src_shown or "shown" in src_shown, src_shown
        # cards should be marked Gemini
        badge = pg.locator("article.card").nth(0).locator(".src-b")
        assert badge.count() == 1, "expected a Gemini badge on a Pass B card"
        pg.select_option("#fSrc", "")
    # search
    pg.fill("#fQ", first_id); assert pg.locator("article.card").count() == 1
    pg.fill("#fQ", "")
    # persistence across reload
    pg.reload()
    pg.select_option("#fSrc", "A")
    assert "accepted" in pg.locator("article.card").nth(0).get_attribute("class")
    # export
    with pg.expect_download() as dl:
        pg.click("#bExp")
    dl.value.save_as(out)
    lines = [json.loads(l) for l in out.read_text().splitlines() if l.strip()]
    assert lines == [{"id": first_id, "status": "accepted"}], lines
    # candidates tab is read-only (per-volume pages have none)
    if has_cands:
        pg.click("#tabC")
        assert pg.locator("article.card").count() == 100 and pg.locator("article.card button").count() == 0
        assert pg.is_disabled("#bAccAll")
    # blocked rows cannot be decided
    pg.select_option("#fSrc", "")
    pg.select_option("#fSt", "blocked")
    if pg.locator("article.card").count():
        assert pg.locator("article.card button").count() == 0
        pg.locator("article.card").nth(0).focus(); pg.keyboard.press("a")
        assert "accepted" not in pg.locator("article.card").nth(0).get_attribute("class")
    # layout: no horizontal overflow at phone width
    pg.set_viewport_size({"width": 390, "height": 800})
    assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
    pg.screenshot(path=str(out.with_suffix(".png")))
    b.close()
assert not errors, errors
print("review page smoke OK; export:", out, "| filter sample:", shown)
