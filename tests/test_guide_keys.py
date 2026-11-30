"""Program keys that say which source they came from."""
from app import db
from app.guides import keys


def test_guid_source_reads_the_prefix():
    assert keys.guid_source("plex://show/abc") == "plex"
    assert keys.guid_source("sd:EP0123") == "sd"
    assert keys.guid_source("xmltv:3:abc") == "xmltv"


def test_guid_source_defaults_to_plex():
    assert keys.guid_source("local://1") == "plex"
    assert keys.guid_source("") == "plex"
    assert keys.guid_source(None) == "plex"


def test_make_helpers():
    assert keys.make_xmltv(3, "abc") == "xmltv:3:abc"
    assert keys.make_sd("EP0123") == "sd:EP0123"


def test_existing_plex_airing_ids_do_not_change(synced):
    rows = db.query("SELECT id, program_guid, channel_vcn, begins_at FROM airings")
    assert rows
    for r in rows:
        assert r["id"] == f"{r['program_guid']}#{r['channel_vcn']}@{r['begins_at']}"
        assert keys.guid_source(r["program_guid"]) == "plex"


def test_plex_programs_carry_the_plex_source_id(plex):
    from app import guides, sync
    db.init()
    guides.ensure_plex_source()
    want = db.query("SELECT id FROM guide_sources WHERE kind='plex'")[0]["id"]
    ok, detail = sync.full_sync()
    assert ok, detail
    rows = db.query("SELECT source_id FROM programs")
    assert rows
    assert all(r["source_id"] == want for r in rows)

