"""Also send recordings to Plex: a house with no Plex that only hands its
finished recordings to a Plex server. Plex is never its guide or recorder."""
import os

import pytest

from app import db, guides, handover, passes, recorder, sync
from app.routes import record
from tests.test_recorder import _record


def _standalone():
    """A house set up with no Plex, as Welcome's No Plex leaves it."""
    guides.forget_plex()
    db.set_setting("recorder_default", "couchelephant")
    with db.tx() as c:
        c.execute("DELETE FROM guide_sources WHERE kind = 'plex'")


@pytest.fixture
def library_house(plex_url, tuner):
    _standalone()
    guides.save_plex(plex_url, "test-token", "library")
    os.makedirs(os.path.join(handover.LIB_DIR, "tv"), exist_ok=True)
    db.set_setting("recorder_shows_folder", "tv")
    db.set_setting("recorder_shows_section", "2")
    return plex_url


def _plex_rows():
    return db.query("SELECT * FROM guide_sources WHERE kind = 'plex'")


# ---------- the role itself ----------

def test_a_plex_house_is_full(plex_url):
    assert guides.plex_role() == "full"
    assert guides.plex_set_up() and guides.plex_connected()


def test_no_plex_has_no_role(no_plex):
    assert guides.plex_role() == ""
    assert not guides.plex_set_up() and not guides.plex_connected()


def test_a_role_without_a_server_is_no_plex(plex_url):
    db.set_setting("plex_role", "library")
    db.set_setting("plex_token", "")
    assert guides.plex_role() == ""


def test_an_old_database_with_plex_becomes_full(plex_url):
    db.set_setting("plex_role", "")
    db.init()
    assert db.get_setting("plex_role") == "full"
    assert guides.plex_set_up()


def test_an_old_database_without_plex_stays_without(no_plex):
    db.set_setting("plex_role", "")
    db.init()
    assert db.get_setting("plex_role") == ""


def test_the_role_is_written_before_the_server(monkeypatch, no_plex):
    order = []
    real = db.set_setting
    monkeypatch.setattr(db, "set_setting", lambda k, v: (order.append(k), real(k, v)))
    guides.save_plex("http://x", "t", "library")
    assert order == ["plex_role", "plex_url", "plex_token"]
    order.clear()
    guides.forget_plex()
    assert order.index("plex_token") < order.index("plex_role")


# ---------- the library role turns nothing else on ----------

def test_library_role_adds_no_plex_guide_source(library_house):
    guides.ensure_plex_source()
    db.init()
    assert not _plex_rows()
    assert guides.plex_role() == "library"
    assert not guides.plex_set_up()


def test_library_role_never_pulls_plex_guide(library_house):
    before = db.one("SELECT COUNT(*) n FROM sync_log")["n"]
    assert sync.full_sync() == (1, "Plex is not set up.")
    assert db.one("SELECT COUNT(*) n FROM sync_log")["n"] == before


def test_library_role_keeps_couchelephant_the_recorder(library_house):
    db.set_setting("recorder_default", "plex")      # even a stale choice
    assert recorder.default_choice() == "couchelephant"
    assert record._who_records("plex") == "couchelephant"
    assert passes.pass_recorder({"recorder": "plex"}) == "couchelephant"


def test_library_role_settings_offer_no_plex_recorder(library_house, client):
    html = client.get("/settings").text
    assert 'id="recdef"' not in html
    assert 'id="plexlibon" checked' in html
    assert 'id="recsf"' in html
    st = client.get("/api/recorder/status").json()
    assert st["plex"] is False and st["plex_library"] is True
    assert {s["key"] for s in st["library"]["sections"]} >= {"2"}


def test_library_role_hands_a_recording_to_plex(library_house):
    rec = _record(show="NFL Football")
    handover.tick(wait=True)
    done = recorder.get(rec["id"])
    assert done["state"] == "in_plex", done["error"]
    assert os.path.isfile(done["plex_path"])
    assert not done["library_path"]


# ---------- turning it on and off ----------

def test_turning_it_on_saves_the_library_role(plex_url, tuner, client):
    _standalone()
    r = client.post("/settings/plex-library",
                    data={"on": "1", "plex_url": plex_url, "plex_token": "test-token"}).json()
    assert r["ok"], r
    assert guides.plex_role() == "library"
    assert not _plex_rows()


def test_a_server_that_does_not_answer_is_not_saved(plex_url, tuner, client):
    _standalone()
    r = client.post("/settings/plex-library",
                    data={"on": "1", "plex_url": "http://127.0.0.1:1",
                          "plex_token": "x"}).json()
    assert not r["ok"]
    assert guides.plex_role() == ""
    assert not db.get_setting("plex_url")


def test_a_plex_house_cannot_take_the_library_role(plex_url, client):
    r = client.post("/settings/plex-library",
                    data={"on": "1", "plex_url": plex_url, "plex_token": "test-token"})
    assert r.status_code == 409
    assert guides.plex_role() == "full"


def test_turning_it_off_files_new_recordings_in_our_library(library_house, client):
    first = _record(show="NFL Football")
    handover.tick(wait=True)
    moved = recorder.get(first["id"])
    assert moved["state"] == "in_plex"
    r = client.post("/settings/plex-library", data={"on": "0"}).json()
    assert r["ok"]
    assert guides.plex_role() == "" and not db.get_setting("plex_token")
    nxt = _record(vcn="9.1", show="Evening News")
    handover.tick(wait=True)
    filed = recorder.get(nxt["id"])
    assert filed["state"] == "finished" and filed["library_path"]
    assert os.path.isfile(filed["library_path"])
    # What already went to Plex is left where it is.
    again = recorder.get(first["id"])
    assert again["state"] == "in_plex" and os.path.isfile(again["plex_path"])


def test_a_move_cut_off_by_turning_it_off_comes_back(library_house):
    rec = _record(show="NFL Football")
    recorder._set(rec["id"], state="moving")
    guides.forget_plex()
    handover.tick(wait=True)
    done = recorder.get(rec["id"])
    assert done["state"] == "finished"
    assert done["library_path"] and os.path.isfile(done["library_path"])
