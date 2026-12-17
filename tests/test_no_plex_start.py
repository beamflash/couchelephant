"""A house with no Plex: nothing builds a Plex client, and every page loads."""
import json
import time

import pytest

from app import db, handover, recart, recorder, tunerbox
from app.routes import account
from tests.test_recorder import _record


def _guide_source():
    with db.tx() as c:
        c.execute("INSERT INTO guide_sources (kind, name, settings, enabled, added_at) "
                  "VALUES ('xmltv', 'Guide', ?, 1, ?)", (json.dumps({}), int(time.time())))


def test_configured_is_true_with_a_tuner_and_a_guide_source(no_plex, tuner):
    _guide_source()
    assert tunerbox.rows(enabled_only=True)
    assert account._configured() is True


def test_configured_is_false_with_only_a_tuner(no_plex, tuner):
    assert account._configured() is False


def test_configured_is_false_with_only_a_guide_source(no_plex):
    _guide_source()
    assert account._configured() is False


def test_configured_is_true_with_plex(plex_url):
    assert account._configured() is True


@pytest.mark.parametrize("path", ["/", "/guide", "/recordings", "/schedules", "/passes", "/settings",
                                  "/tv", "/api/tv/tuners"])
def test_every_page_loads_with_no_plex(no_plex, tuner, client, path):
    r = client.get(path, follow_redirects=True)
    assert r.status_code < 400, (path, r.status_code)


def test_recart_tick_builds_no_plex(no_plex):
    recart.tick()


def test_handover_delete_of_a_finished_recording_builds_no_plex(no_plex, tuner):
    rec = _record(show="NFL Football")
    assert rec["state"] == "finished"
    handover.delete(rec)
    assert recorder.get(rec["id"]) is None


def test_handover_delete_of_a_handed_over_row_builds_no_plex(no_plex, tuner):
    rec = _record(show="NFL Football")
    with db.tx() as c:
        c.execute("UPDATE recordings SET state = 'in_plex' WHERE id = ?", (rec["id"],))
    handover.delete(recorder.get(rec["id"]))
    assert recorder.get(rec["id"]) is None


def test_the_recorder_loop_runs_with_no_plex(no_plex, tuner):
    from app import web
    web._find_tuners()
    recorder.tick()
    handover.tick(wait=True)
    handover.tidy()
    handover.send_positions()


def test_passes_run_with_no_plex(no_plex, tuner):
    from app import passes
    with db.tx() as c:
        c.execute("INSERT INTO passes (kind, team_id, team_name, enabled, created_at) "
                  "VALUES ('team', 236, 'Kansas City Chiefs', 1, ?)", (int(time.time()),))
    passes.run_passes()
    passes.run_passes(force_dry_run=False)


def test_the_other_plex_sites_build_nothing(no_plex, tuner, client):
    from app import folders, overtime
    assert overtime._plex_starting(int(time.time())) is False
    folders._learn_plex_roots()
    assert client.get("/api/recorder/library-suggest").status_code < 500
    assert client.get("/api/tv/settings").status_code < 400


def test_a_finished_recording_stays_put_with_no_plex(no_plex, tuner):
    db.set_setting("recorder_shows_folder", "tv")
    db.set_setting("recorder_shows_section", "2")
    rec = _record(show="NFL Football")
    handover.tick(wait=True)       # files it in our own library, not Plex
    done = recorder.get(rec["id"])
    assert done["state"] == "finished" and not done["plex_path"]
    assert done["library_path"]
