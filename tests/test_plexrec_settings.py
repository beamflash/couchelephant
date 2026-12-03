"""The "Plex recordings" settings block, shown only when Plex records."""
from app import db, plexrec, recorder
from app.routes import settings


def test_the_block_shows_only_in_mode_1(client, monkeypatch):
    # Mode 1: Plex records -> the tab and its three keys are present.
    db.set_setting("recorder_default", "plex")
    assert plexrec.mode() == 1
    for path in ("/settings", "/partial/settings"):
        html = client.get(path).text
        assert 'data-tab="plex-recordings"' in html
        assert 'data-tab-label="Plex recordings"' in html
        for key in ("plexrec_list", "plexrec_delete_in_plex", "plexrec_scan_finished"):
            assert key in html

    # Mode 2: CouchElephant records -> no tab, no key names in the page.
    db.set_setting("recorder_default", "couchelephant")
    assert plexrec.mode() == 2
    for path in ("/settings", "/partial/settings"):
        html = client.get(path).text
        assert "plex-recordings" not in html
        for key in ("plexrec_list", "plexrec_delete_in_plex", "plexrec_scan_finished"):
            assert key not in html

    # Mode 3: no Plex -> no tab, no key names in the page.
    db.set_setting("plex_url", "")
    db.set_setting("plex_token", "")
    assert plexrec.mode() == 3
    for path in ("/settings", "/partial/settings"):
        html = client.get(path).text
        assert "plex-recordings" not in html
        for key in ("plexrec_list", "plexrec_delete_in_plex", "plexrec_scan_finished"):
            assert key not in html


def test_toggles_save_through_apply(client):
    keys = ("plexrec_list", "plexrec_delete_in_plex", "plexrec_scan_finished")
    assert set(keys) <= set(settings.KEYS)

    # Defaults are all on.
    for key in keys:
        assert db.get_setting(key) == "1"

    # apply() coerces truthy/falsy forms cleanly.
    refused = settings.apply({
        "plexrec_list": "0",
        "plexrec_delete_in_plex": "false",
        "plexrec_scan_finished": "off",
    })
    assert refused == []
    for key in keys:
        assert db.get_setting(key) == "0"

    refused = settings.apply({
        "plexrec_list": "on",
        "plexrec_delete_in_plex": "true",
        "plexrec_scan_finished": "1",
    })
    assert refused == []
    for key in keys:
        assert db.get_setting(key) == "1"

    # Web form POST saves the three toggles (checkbox off -> "0", checked -> ["0", "1"]).
    r = client.post(
        "/settings/plex-recordings",
        data={
            "plexrec_list": "0",
            "plexrec_delete_in_plex": ["0", "1"],
            "plexrec_scan_finished": "0",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert db.get_setting("plexrec_list") == "0"
    assert db.get_setting("plexrec_delete_in_plex") == "1"
    assert db.get_setting("plexrec_scan_finished") == "0"

    # Television API reads and saves through the same KEYS and apply.
    r = client.post(
        "/api/tv/settings",
        data={"plexrec_list": "1", "plexrec_scan_finished": "1"},
    )
    assert r.status_code == 200 and r.json()["ok"] is True
    got = client.get("/api/tv/settings").json()["values"]
    for key in keys:
        assert got[key] == "1"


def test_why_off_is_shown_without_a_recordings_folder(client, monkeypatch):
    db.set_setting("recorder_default", "plex")
    # With a recordings folder, no why-off banner shows.
    assert recorder.why_unavailable() is None
    assert 'id="plexrecwhy"' not in client.get("/settings").text

    # Without a recordings folder, Mode 1 still renders the block and explains why.
    monkeypatch.setattr(recorder, "REC_DIR", "/nonexistent/recordings")
    why = recorder.why_unavailable()
    assert why is not None
    assert plexrec.mode() == 1
    for path in ("/settings", "/partial/settings"):
        html = client.get(path).text
        assert 'data-tab="plex-recordings"' in html
        assert why in html
