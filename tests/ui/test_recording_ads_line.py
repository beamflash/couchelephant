"""A recording's row says which detector found its ad breaks, and why an AI
check failed. The apps say the same words (Recording.adsLine)."""
from app import adskip
from tests.test_recording_art import _finished


def _line(page, rec_id):
    return page.locator(f'.recrow[data-rec="{rec_id}"] + .recin.adsline')


def test_a_row_says_which_detector_found_its_breaks_and_why_ai_failed(page):
    std_id = _finished("ui-ads-std", state="finished", title="Standard Night",
                       show_title="Standard Night",
                       ads_ai_reason="the AI service sign-in expired")
    ai_id = _finished("ui-ads-ai", state="finished", title="AI Night", show_title="AI Night")
    none_id = _finished("ui-ads-none", state="finished", title="Quiet Night",
                        show_title="Quiet Night")
    adskip._store(std_id, [(100.0, 200.0)], final=True, source="comskip")
    adskip._store(ai_id, [(100.0, 200.0)], final=True, source="ai")

    page.goto("/recordings")
    page.wait_for_selector(f'.recrow[data-rec="{none_id}"]')
    assert _line(page, std_id).inner_text() == (
        "Ad breaks found by the standard detector. "
        "AI check failed: the AI service sign-in expired.")
    assert _line(page, ai_id).inner_text() == "Ad breaks found by AI."
    assert _line(page, none_id).count() == 0
