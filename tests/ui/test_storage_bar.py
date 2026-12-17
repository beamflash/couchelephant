"""The storage bar in the header, and Settings, Storage's Biggest recordings."""
import shutil

GB = 1024 ** 3


def _usage(monkeypatch, total_gb=1000, free_gb=400):
    monkeypatch.setattr(shutil, "disk_usage",
                        lambda p: shutil._ntuple_diskusage(total_gb * GB, (total_gb - free_gb) * GB,
                                                           free_gb * GB))


def _seed(rows):
    from app import db
    with db.tx() as c:
        for i, (title, size) in enumerate(rows):
            c.execute(
                "INSERT INTO recordings (uid, kind, state, title, show_title, section, ptype, "
                "begins_at, ends_at, bytes) VALUES (?, 'recording', 'finished', ?, ?, 'movies', "
                "'movie', ?, ?, ?)",
                (f"big-{i}", title, title, 1_800_000_000 - i * 7200,
                 1_800_000_000 - i * 7200 + 3600, size))


def _storage_tab(page):
    page.goto("/settings#recording/storage")
    page.wait_for_selector("#storagebar")
    page.wait_for_selector("#bigrecs .bigrow, #bigrecs .help")


def test_bar_hidden_by_default(page, monkeypatch):
    _usage(monkeypatch)
    page.goto("/")
    page.wait_for_selector("#gearbtn")
    page.wait_for_timeout(500)
    assert not page.is_visible("#storebar")


def test_turning_it_on_shows_the_bar_with_percent(page, monkeypatch):
    _usage(monkeypatch)
    _storage_tab(page)
    page.click("#storagebar")
    page.wait_for_selector("#storebar", state="visible")
    assert page.inner_text("#storebar .sb-pct") == "60%"
    assert page.get_attribute("#storebar", "title") == "60% full, 400 GB free"
    assert page.get_attribute("#storebar", "aria-label") == "60% full, 400 GB free"
    assert "low" not in page.get_attribute("#storebar", "class")
    # It survives a new page, and tapping it goes to Settings, Storage.
    page.goto("/")
    page.wait_for_selector("#storebar", state="visible")
    page.click("#storebar")
    page.wait_for_selector("#storagebar")
    assert page.url.endswith("/settings#recording/storage")
    page.click("#storagebar")
    page.wait_for_selector("#storebar", state="hidden")


def test_bar_is_amber_when_low(page, monkeypatch):
    from app import db
    _usage(monkeypatch, total_gb=1000, free_gb=20)
    db.set_setting("storage_bar", "1")
    page.goto("/")
    page.wait_for_selector("#storebar.low")
    assert page.inner_text("#storebar .sb-pct") == "98%"


def test_biggest_list_biggest_first(page):
    _seed([("Small One", 2 * GB), ("Huge One", 30 * GB), ("Middle One", 9 * GB)])
    _storage_tab(page)
    names = [t.strip() for t in page.locator("#bigrecs .bigname b").all_inner_texts()]
    assert names == ["Huge One", "Middle One", "Small One"]
    assert page.locator("#bigrecs .bigsize").first.inner_text() == "30 GB"


def test_delete_from_biggest_removes_the_row_in_place(page):
    from app import db
    _seed([("Small One", 2 * GB), ("Huge One", 30 * GB)])
    _storage_tab(page)
    row = page.locator('#bigrecs .bigrow', has_text="Huge One")
    row.locator("[data-bigdel]").click()
    # The first press only asks.
    assert page.locator("#bigrecs .bigrow").count() == 2
    row.locator("[data-bigdel]").click()
    page.wait_for_function("document.querySelectorAll('#bigrecs .bigrow').length === 1")
    assert page.locator("#bigrecs .bigname b").all_inner_texts() == ["Small One"]
    assert page.inner_text("#bigmsg") == "Deleted."
    assert db.query("SELECT 1 FROM recordings WHERE title = 'Huge One'") == []


def test_biggest_confirm_says_what_goes(page):
    _seed([("Huge One", 30 * GB)])
    _storage_tab(page)
    page.click("#bigrecs [data-bigdel]")
    assert page.inner_text("#bigrecs .bigsay") == "Deletes Huge One for good."


def test_biggest_says_when_it_cannot_load(page):
    page.route("**/api/storage/biggest", lambda route: route.abort())
    page.goto("/settings#recording/storage")
    page.wait_for_selector("#bigmsg.bad")
    assert "Could not load the biggest recordings" in page.inner_text("#bigmsg")


def test_a_second_press_while_deleting_sends_one_delete(page):
    _seed([("Huge One", 30 * GB), ("Small One", 2 * GB)])
    _storage_tab(page)
    sent = []
    page.on("request", lambda r: sent.append(r.url) if r.url.endswith("/delete") else None)
    row = page.locator('#bigrecs .bigrow', has_text="Huge One")
    row.locator("[data-bigdel]").click()
    page.evaluate("""() => { const b = document.querySelector('#bigrecs .sure[data-bigdel]');
                             b.click(); b.click(); }""")
    page.wait_for_function("document.querySelectorAll('#bigrecs .bigrow').length === 1")
    assert len(sent) == 1
