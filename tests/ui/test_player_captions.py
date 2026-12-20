"""Captions in the web player (owner, 12-16): the Captions button opens a menu
with on or off, five caption sizes (Default is the size captions always had)
and Clear captions, which takes a stuck line off and starts fresh."""
import io

from PIL import Image

from tests.ui.test_player_guide import _captions, _live_page, _media

SIZES = ["Smallest", "Small", "Default", "Large", "Largest"]


def _cues(page, cues):
    """Gives the captions track these (start, end, words) cues."""
    page.evaluate("""cues => { const v = document.getElementById('tvvideo');
        const t = Array.from(v.textTracks).filter(t => t.kind === 'captions').pop();
        for (const [a, b, w] of cues) t.addCue(new VTTCue(a, b, w)); }""", cues)


def _at(page, seconds):
    page.evaluate("""s => new Promise(done => { const v = document.getElementById('tvvideo');
        v.addEventListener('seeked', () => setTimeout(done, 300), {once: true}); v.currentTime = s; })""",
                  seconds)


def _shown(page):
    """The words of the caption lines the browser has on screen now."""
    return page.evaluate("""() => { const v = document.getElementById('tvvideo');
        const t = Array.from(v.textTracks).filter(t => t.kind === 'captions').pop();
        return t.mode === 'showing' ? Array.from(t.activeCues || []).map(c => c.text) : []; }""")


def _text_height(page):
    """How tall the white caption letters are on the picture, in pixels."""
    page.wait_for_timeout(300)
    img = Image.open(io.BytesIO(page.locator("#tvvideo").screenshot())).convert("RGB")
    w, h = img.size
    rows = [y for y in range(h)
            if any(min(img.getpixel((x, y))) >= 250 for x in range(0, w, 2))]
    return rows[-1] - rows[0] + 1 if rows else 0


def _menu(page, pick):
    page.get_by_role("button", name="Captions").click()
    page.locator("#tvccmenu").wait_for(state="visible")
    role = "menuitem" if pick == "Clear captions" else "menuitemradio"
    page.locator("#tvccmenu").get_by_role(role, name=pick, exact=True).click()


def _playing(page, tmp_path):
    page.emulate_media(color_scheme="dark")
    _live_page(page)
    _media(page, tmp_path, 100)
    _captions(page)


def test_caption_size_has_five_steps_default_in_the_middle_and_is_kept(page, tmp_path):
    _playing(page, tmp_path)
    _cues(page, [[0, 100, "CAPTION SIZE TEST"]])
    _menu(page, "CC")
    _at(page, 1)
    default = _text_height(page)
    assert default > 4, "the caption line is on the picture"

    page.get_by_role("button", name="Captions").click()
    group = page.get_by_role("group", name="Caption size")
    assert group.get_by_role("menuitemradio").all_inner_texts() == SIZES
    assert group.get_by_role("menuitemradio", name="Default").get_attribute("aria-checked") == "true"
    group.get_by_role("menuitemradio", name="Largest").click()
    largest = _text_height(page)
    assert largest > default * 1.3, (default, largest)

    _menu(page, "Smallest")
    smallest = _text_height(page)
    assert 0 < smallest < default * 0.8, (default, smallest)
    _menu(page, "Large")
    assert default < _text_height(page) < largest

    # Kept in this browser for the next video.
    _menu(page, "Small")
    _playing(page, tmp_path)
    page.get_by_role("button", name="Captions").click()
    group = page.get_by_role("group", name="Caption size")
    assert group.get_by_role("menuitemradio", name="Small", exact=True).get_attribute("aria-checked") == "true"
    assert page.evaluate("document.getElementById('tvvideo').dataset.ccsize") == "small"


def test_clear_captions_takes_a_stuck_line_off_and_new_lines_still_show(page, tmp_path):
    _playing(page, tmp_path)
    # A line the source never takes down, sent again cue after cue, then a new line.
    _cues(page, [[0, 5, "STUCK LINE"], [5, 10, "STUCK LINE"], [10, 60, "STUCK LINE"],
                 [70, 80, "A NEW LINE"]])
    page.get_by_role("button", name="Captions").click()
    assert page.get_by_role("menuitem", name="Clear captions").count() == 0, "not offered with captions off"
    page.get_by_role("menuitemradio", name="CC", exact=True).click()
    _at(page, 2)
    assert _shown(page) == ["STUCK LINE"]
    assert _text_height(page) > 4

    _menu(page, "Clear captions")
    assert page.locator("#tvccmenu").is_hidden()
    assert _shown(page) == []
    assert _text_height(page) == 0, "the line is off the picture"
    _at(page, 7)
    assert _shown(page) == [], "the same line sent again stays off"
    _at(page, 30)
    assert _shown(page) == []
    _at(page, 72)
    assert _shown(page) == ["A NEW LINE"], "a new line shows as usual"
    assert _text_height(page) > 4
    page.get_by_role("button", name="Captions").click()
    assert page.get_by_role("menuitemradio", name="CC", exact=True).get_attribute("aria-checked") == "true", \
        "captions stay on"
