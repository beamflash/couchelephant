import sqlite3

from app import db


def _create_pre_ai_db(path):
    """Build a pre-AI schema with recordings and ad_breaks lacking AI columns."""
    con = sqlite3.connect(path)
    con.executescript(db.SCHEMA)
    # Strip any AI tables/columns so this DB mirrors a pre-upgrade install.
    con.execute("DROP TABLE IF EXISTS ai_providers")
    con.execute("DROP TABLE IF EXISTS ai_usage_daily")
    rec_cols = {r[1] for r in con.execute("PRAGMA table_info(recordings)")}
    for col in ("ads_ai_state", "ads_ai_tried_at", "ads_ai_error"):
        if col in rec_cols:
            con.execute(f"ALTER TABLE recordings DROP COLUMN {col}")
    brk_cols = {r[1] for r in con.execute("PRAGMA table_info(ad_breaks)")}
    if "source" in brk_cols:
        con.execute("ALTER TABLE ad_breaks DROP COLUMN source")
    con.execute(
        "INSERT INTO recordings (uid, kind, state, title) VALUES ('u-fin', 'recording', 'finished', 'Show A')"
    )
    con.execute(
        "INSERT INTO recordings (uid, kind, state, title) VALUES ('u-mov', 'recording', 'moving', 'Show B')"
    )
    con.execute(
        "INSERT INTO recordings (uid, kind, state, title) VALUES ('u-plx', 'recording', 'in_plex', 'Show C')"
    )
    con.execute(
        "INSERT INTO recordings (uid, kind, state, title) VALUES ('u-sch', 'recording', 'scheduled', 'Show D')"
    )
    con.execute(
        "INSERT INTO ad_breaks (recording_id, start_s, end_s, final) VALUES (1, 10.0, 90.0, 1)"
    )
    con.commit()
    con.close()


def test_ai_tables_defaults_and_preexisting_recordings_marked_skipped(tmp_path, monkeypatch):
    path = tmp_path / "pre_ai.db"
    _create_pre_ai_db(path)

    monkeypatch.setattr(db, "DB_PATH", str(path))
    if hasattr(db._local, "conn"):
        del db._local.conn

    try:
        db.init()

        # Tables and defaults on ai_providers / ai_usage_daily.
        with db.tx() as c:
            c.execute("INSERT INTO ai_providers (id) VALUES ('openai_compat')")
            c.execute(
                "INSERT INTO ai_usage_daily (provider_id, day, tokens_in, tokens_out, calls) "
                "VALUES ('openai_compat', '2026-12-14', 100, 20, 1)"
            )
        prov = db.one("SELECT * FROM ai_providers WHERE id = 'openai_compat'")
        assert prov["api_key"] == ""
        assert prov["base_url"] == ""
        assert prov["cli_path"] == ""
        assert prov["cli_version"] == ""
        assert prov["extra_json"] == "{}"
        assert prov["daily_tokens_in_limit"] == 0
        assert prov["daily_tokens_out_limit"] == 0
        assert prov["models_json"] == "[]"
        assert prov["auth_state"] == ""
        assert prov["paused_reason"] == ""
        assert prov["consecutive_fails"] == 0

        usage = db.one("SELECT * FROM ai_usage_daily WHERE provider_id = 'openai_compat'")
        assert usage["tokens_in"] == 100 and usage["tokens_out"] == 20 and usage["calls"] == 1

        # Pre-existing finished/moving/in_plex recordings marked skipped; scheduled left NULL.
        states = {r["uid"]: r["ads_ai_state"] for r in db.query("SELECT uid, ads_ai_state FROM recordings")}
        assert states == {
            "u-fin": "skipped",
            "u-mov": "skipped",
            "u-plx": "skipped",
            "u-sch": None,
        }

        # Pre-existing ad_breaks default to 'comskip'.
        brk = db.one("SELECT source FROM ad_breaks WHERE recording_id = 1")
        assert brk["source"] == "comskip"

        # Newly inserted finished recordings keep NULL across subsequent db.init() runs.
        with db.tx() as c:
            c.execute(
                "INSERT INTO recordings (uid, kind, state, title) VALUES ('u-new', 'recording', 'finished', 'Show New')"
            )
        db.init()
        new_rec = db.one("SELECT ads_ai_state FROM recordings WHERE uid = 'u-new'")
        assert new_rec["ads_ai_state"] is None

        # AI settings defaults.
        assert db.get_setting("adskip_ai_enabled") == "0"
        assert db.get_setting("adskip_ai_onboarded") == "0"
        assert db.get_setting("adskip_ai_recorded_provider") == ""
        assert db.get_setting("adskip_ai_recorded_model") == "auto:fast"
        assert db.get_setting("adskip_ai_live") == "0"
        assert db.get_setting("adskip_ai_live_provider") == "same"
        assert db.get_setting("adskip_ai_live_model") == "auto:fast"
        assert db.get_setting("adskip_ai_auto_backfill_failed") == "1"

        # Verify cli_version and extra_json column migrations on an existing ai_providers table.
        with db.tx() as c:
            c.execute("ALTER TABLE ai_providers DROP COLUMN cli_version")
            c.execute("ALTER TABLE ai_providers DROP COLUMN extra_json")
        db.init()
        prov_after = db.one("SELECT cli_version, extra_json FROM ai_providers WHERE id = 'openai_compat'")
        assert prov_after["cli_version"] == ""
        assert prov_after["extra_json"] == "{}"
    finally:
        if hasattr(db._local, "conn"):
            del db._local.conn
