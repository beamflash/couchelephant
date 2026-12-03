"""Live TV with every tuner busy says so at once, in the player."""
from app import tunerbox  # noqa: F401  (the tuner fixture sets the box)


def test_live_tv_with_every_tuner_busy_says_so_at_once(page, tuner):
    tuner.plex_holds = ["5.1", "9.1", "41.1", "62.1"]
    page.goto("/home")
    page.wait_for_function("window.CE && CE.Player")
    page.evaluate("CE.Player.watch('5.1')")
    page.wait_for_selector("text=No free tuner for 5.1.", timeout=3000)
