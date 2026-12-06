"""Server routes and persistence for household-wide saved multiview layouts."""
import json

from app import auth, backups, db


def _seed_channels():
    with db.tx() as c:
        for vcn, title, call_sign in (
            ("5.1", "KCTV", "KCTV"),
            ("9.1", "KMBC", "KMBC"),
            ("41.1", "KSHB", "KSHB"),
            ("62.1", "KSMO", "KSMO"),
            ("19.1", "KCPT", "KCPT"),
            ("50.1", "KPXE", "KPXE"),
            ("4.1", "WDAF", "WDAF"),
            ("38.1", "KMCI", "KMCI"),
            ("29.1", "KCWE", "KCWE"),
            ("11.1", "KPLR", "KPLR"),
        ):
            c.execute(
                "INSERT INTO channels (vcn, title, call_sign) VALUES (?, ?, ?)",
                (vcn, title, call_sign),
            )


def _create(client, name, channels, focus=0, featured=None, replace="", headers=None):
    data = {
        "name": name,
        "channels": json.dumps(channels),
        "focus": str(focus),
    }
    if featured is not None:
        data["featured"] = str(featured)
    if replace:
        data["replace"] = replace
    return client.post("/api/tv/multiview/layouts", data=data, headers=headers or {})


def test_create_and_list_newest_first(client):
    _seed_channels()
    assert client.get("/api/tv/multiview/layouts").json() == {"ok": True, "layouts": []}

    r1 = _create(client, "First", ["5.1", "9.1"], focus=0)
    assert r1.status_code == 200 and r1.json()["ok"] is True

    r2 = _create(client, "Second", ["41.1", "62.1", "5.1"], focus=1, featured=2)
    assert r2.status_code == 200 and r2.json()["ok"] is True

    # Make First strictly older in updated_at, then verify order.
    first_id = r1.json()["layout"]["id"]
    second_id = r2.json()["layout"]["id"]
    with db.tx() as c:
        c.execute("UPDATE multiview_layouts SET updated_at = 1000 WHERE id = ?", (first_id,))
        c.execute("UPDATE multiview_layouts SET updated_at = 2000 WHERE id = ?", (second_id,))

    got = client.get("/api/tv/multiview/layouts").json()
    assert got["ok"] is True
    layouts = got["layouts"]
    assert [item["name"] for item in layouts] == ["Second", "First"]
    assert layouts[0]["channels"] == [
        {"number": "41.1", "name": "KSHB"},
        {"number": "62.1", "name": "KSMO"},
        {"number": "5.1", "name": "KCTV"},
    ]
    assert layouts[0]["focus"] == 1
    assert layouts[0]["featured"] == 2
    assert layouts[0]["updated_at"] == 2000
    assert layouts[1]["focus"] == 0
    assert layouts[1]["featured"] is None


def test_name_collision_409_then_replace(client):
    _seed_channels()
    r1 = _create(client, "Game Night", ["5.1", "9.1"], focus=0)
    assert r1.status_code == 200
    row1 = db.one("SELECT id, created_at FROM multiview_layouts WHERE name = 'Game Night'")

    dup = _create(client, "Game Night", ["41.1", "62.1"], focus=1, featured=0)
    assert dup.status_code == 409
    body = dup.json()
    assert body == {
        "ok": False,
        "exists": True,
        "error": 'A layout named "Game Night" exists.',
    }

    rep = _create(client, "Game Night", ["41.1", "62.1"], focus=1, featured=0, replace="1")
    assert rep.status_code == 200 and rep.json()["ok"] is True
    row2 = db.one("SELECT * FROM multiview_layouts")
    assert row2["id"] == row1["id"]
    assert row2["created_at"] == row1["created_at"]
    assert json.loads(row2["channels"]) == ["41.1", "62.1"]
    assert row2["focus"] == 1
    assert row2["featured"] == 0
    assert db.one("SELECT COUNT(*) c FROM multiview_layouts")["c"] == 1


def test_name_is_unique_ignoring_case(client):
    _seed_channels()
    r1 = _create(client, "Game Night", ["5.1", "9.1"])
    assert r1.status_code == 200
    first_id = r1.json()["layout"]["id"]

    dup = _create(client, "game night", ["41.1", "62.1"])
    assert dup.status_code == 409
    assert dup.json()["exists"] is True
    assert dup.json()["error"] == 'A layout named "game night" exists.'

    rep = _create(client, "game night", ["41.1", "62.1"], replace="1")
    assert rep.status_code == 200
    got = client.get("/api/tv/multiview/layouts").json()["layouts"]
    assert len(got) == 1
    assert got[0]["id"] == first_id
    assert got[0]["name"] == "game night"


def test_layout_name_edges(client):
    _seed_channels()
    assert _create(client, "", ["5.1", "9.1"]).status_code == 400
    assert _create(client, "   \t  ", ["5.1", "9.1"]).status_code == 400
    assert _create(client, "X" * 41, ["5.1", "9.1"]).status_code == 400

    forty = _create(client, "A" * 40, ["5.1", "9.1"])
    assert forty.status_code == 200

    trimmed = _create(client, "  Sunday Sports  ", ["5.1", "9.1"])
    assert trimmed.status_code == 200
    assert trimmed.json()["layout"]["name"] == "Sunday Sports"

    quoted = _create(client, 'Watch "Big" \'Game\'', ["5.1", "9.1"])
    assert quoted.status_code == 200

    unicode_name = _create(client, "Fútbol", ["5.1", "9.1"])
    assert unicode_name.status_code == 200

    names = {item["name"] for item in client.get("/api/tv/multiview/layouts").json()["layouts"]}
    assert names == {"A" * 40, "Sunday Sports", 'Watch "Big" \'Game\'', "Fútbol"}


def test_rename_and_rename_collision(client):
    _seed_channels()
    a_id = _create(client, "Alpha", ["5.1", "9.1"]).json()["layout"]["id"]
    _create(client, "Beta", ["41.1", "62.1"])

    r = client.post(f"/api/tv/multiview/layouts/{a_id}/rename", data={"name": "  Gamma  "})
    assert r.status_code == 200
    assert r.json()["layout"]["name"] == "Gamma"

    dup = client.post(f"/api/tv/multiview/layouts/{a_id}/rename", data={"name": "beta"})
    assert dup.status_code == 409
    assert dup.json()["exists"] is True

    # Renaming the same row to different casing is fine.
    same = client.post(f"/api/tv/multiview/layouts/{a_id}/rename", data={"name": "gamma"})
    assert same.status_code == 200
    assert same.json()["layout"]["name"] == "gamma"

    assert client.post(f"/api/tv/multiview/layouts/{a_id}/rename", data={"name": "   "}).status_code == 400
    assert client.post(f"/api/tv/multiview/layouts/{a_id}/rename", data={"name": "Z" * 41}).status_code == 400
    assert client.post("/api/tv/multiview/layouts/99999/rename", data={"name": "Nope"}).status_code == 404


def test_delete(client):
    _seed_channels()
    lid = _create(client, "Temp", ["5.1", "9.1"]).json()["layout"]["id"]
    assert len(client.get("/api/tv/multiview/layouts").json()["layouts"]) == 1

    r = client.post(f"/api/tv/multiview/layouts/{lid}/delete")
    assert r.status_code == 200 and r.json()["ok"] is True
    assert client.get("/api/tv/multiview/layouts").json()["layouts"] == []

    again = client.post(f"/api/tv/multiview/layouts/{lid}/delete")
    assert again.status_code == 404


def test_31st_layout_refused(client):
    _seed_channels()
    for i in range(1, 31):
        assert _create(client, f"Layout {i}", ["5.1", "9.1"]).status_code == 200

    r31 = _create(client, "Layout 31", ["5.1", "9.1"])
    assert r31.status_code == 400
    assert "Delete one first" in r31.json()["error"]

    # Replacing an existing name when 30 exist must succeed.
    rep = _create(client, "Layout 1", ["41.1", "62.1"], focus=1, replace="1")
    assert rep.status_code == 200
    assert db.one("SELECT COUNT(*) c FROM multiview_layouts")["c"] == 30


def test_one_and_ten_channels_refused(client):
    _seed_channels()
    assert _create(client, "Zero", []).status_code == 400
    assert _create(client, "One", ["5.1"]).status_code == 400
    ten = ["5.1", "9.1", "41.1", "62.1", "19.1", "50.1", "4.1", "38.1", "29.1", "11.1"]
    assert _create(client, "Ten", ten).status_code == 400
    assert _create(client, "EmptyItem", ["5.1", ""]).status_code == 400
    assert client.post(
        "/api/tv/multiview/layouts",
        data={"name": "BadJSON", "channels": "not-json", "focus": "0"},
    ).status_code == 400
    assert _create(client, "BadFocus", ["5.1", "9.1"], focus=2).status_code == 400
    assert _create(client, "BadFeatured", ["5.1", "9.1"], focus=0, featured=2).status_code == 400

    assert _create(client, "Two", ["5.1", "9.1"]).status_code == 200
    assert _create(client, "Nine", ten[:9]).status_code == 200


def test_missing_channel_is_flagged(client):
    _seed_channels()
    assert _create(client, "Mixed", ["5.1", "9.1", "41.1"]).status_code == 200

    with db.tx() as c:
        c.execute("DELETE FROM channels WHERE vcn = '9.1'")
        c.execute("UPDATE channels SET hidden = 1, shown = 0 WHERE vcn = '41.1'")

    layouts = client.get("/api/tv/multiview/layouts").json()["layouts"]
    assert len(layouts) == 1
    chans = layouts[0]["channels"]
    assert chans[0] == {"number": "5.1", "name": "KCTV"}
    assert chans[1] == {"number": "9.1", "name": "Channel 9.1", "missing": True}
    assert chans[2]["number"] == "41.1"
    assert chans[2]["missing"] is True


def test_backup_and_restore_round_trip(client, tmp_path):
    _seed_channels()
    assert _create(client, "Game Night", ["5.1", "9.1"], focus=1, featured=0).status_code == 200
    assert _create(client, "News", ["41.1", "62.1"], focus=0).status_code == 200

    dest = str(tmp_path / "backups")
    jid = backups.save_job(None, name="Test", dest_path=dest, raw_db=True, with_secrets=False)
    out = backups.run_job(jid)
    assert out["ok"], out.get("error")

    with db.tx() as c:
        c.execute("DELETE FROM multiview_layouts")
    assert client.get("/api/tv/multiview/layouts").json()["layouts"] == []

    report = backups.restore(dest, out["file"])
    assert report["ok"]

    layouts = client.get("/api/tv/multiview/layouts").json()["layouts"]
    by_name = {item["name"]: item for item in layouts}
    assert set(by_name) == {"Game Night", "News"}
    assert [c["number"] for c in by_name["Game Night"]["channels"]] == ["5.1", "9.1"]
    assert by_name["Game Night"]["focus"] == 1
    assert by_name["Game Night"]["featured"] == 0
    assert [c["number"] for c in by_name["News"]["channels"]] == ["41.1", "62.1"]
    assert by_name["News"]["featured"] is None


def test_backup_and_restore_survives_case_only_rename(client, tmp_path):
    _seed_channels()
    r = _create(client, "Game Night", ["5.1", "9.1"], focus=1, featured=0)
    assert r.status_code == 200
    lid = r.json()["layout"]["id"]

    dest = str(tmp_path / "backups")
    jid = backups.save_job(None, name="Test", dest_path=dest, raw_db=True, with_secrets=False)
    out = backups.run_job(jid)
    assert out["ok"], out.get("error")

    assert client.post(
        f"/api/tv/multiview/layouts/{lid}/rename", data={"name": "game night"}
    ).status_code == 200
    assert _create(client, "Extra", ["41.1", "62.1"]).status_code == 200

    report = backups.restore(dest, out["file"], replace=True)
    assert report["ok"]

    layouts = client.get("/api/tv/multiview/layouts").json()["layouts"]
    assert len(layouts) == 1
    assert layouts[0]["name"] == "Game Night"
    assert [c["number"] for c in layouts[0]["channels"]] == ["5.1", "9.1"]
    assert layouts[0]["focus"] == 1
    assert layouts[0]["featured"] == 0


def test_backingstore_sync_handles_case_only_rename(client, tmp_path):
    from app import backingstore

    _seed_channels()
    r = _create(client, "Game Night", ["5.1", "9.1"], focus=1, featured=0)
    assert r.status_code == 200
    lid = r.json()["layout"]["id"]

    db.set_setting("backingstore_backend", "sqlite")
    db.set_setting("sqlite_path", str(tmp_path / "remote.db"))
    assert backingstore.sync_all()["ok"]

    assert client.post(
        f"/api/tv/multiview/layouts/{lid}/rename", data={"name": "game night"}
    ).status_code == 200
    res = backingstore.sync_all()
    assert res["ok"]
    assert res["stores"]["multiview_layouts"]["push"] == 1
    assert res["stores"]["multiview_layouts"]["delete_remote"] == 0

    remote = backingstore.chosen().read_all("multiview_layouts")
    assert len(remote) == 1
    assert next(iter(remote.values()))["name"] == "game night"

    # Simulate remote having "Game Night" while local has "game night".
    with db.tx() as c:
        c.execute("DELETE FROM sync_shadow WHERE store = 'multiview_layouts'")
    remote_key = next(iter(remote))
    remote_rec = dict(remote[remote_key], name="Game Night", updated_at=9999999999)
    backingstore.chosen().write("multiview_layouts", {remote_key: remote_rec}, [])
    backingstore.sync_all()
    layouts = client.get("/api/tv/multiview/layouts").json()["layouts"]
    assert len(layouts) == 1
    assert layouts[0]["name"] == "Game Night"


def test_paired_device_key_reaches_all_four(client):
    _seed_channels()
    db.set_setting("auth_mode", "local")
    admin = auth.create_user("owner", "a-good-password")

    assert client.get("/api/tv/multiview/layouts").status_code == 401
    assert _create(client, "Unauth", ["5.1", "9.1"]).status_code == 401
    assert client.post("/api/tv/multiview/layouts/1/rename", data={"name": "X"}).status_code == 401
    assert client.post("/api/tv/multiview/layouts/1/delete").status_code == 401

    asked = client.post("/api/tv/pair", data={"name": "Living room"}).json()
    client.cookies.set(auth.SESSION_COOKIE, auth.create_session(admin))
    client.post("/api/tv/devices/approve", data={"code": asked["code"]})
    client.cookies.clear()
    key = client.post("/api/tv/pair/poll", data={"secret": asked["secret"]}).json()["key"]
    tv = {"Authorization": f"Bearer {key}"}

    r_create = _create(client, "TV Saved", ["5.1", "9.1"], headers=tv)
    assert r_create.status_code == 200
    lid = r_create.json()["layout"]["id"]

    r_list = client.get("/api/tv/multiview/layouts", headers=tv)
    assert r_list.status_code == 200 and len(r_list.json()["layouts"]) == 1

    r_ren = client.post(f"/api/tv/multiview/layouts/{lid}/rename", data={"name": "Renamed"}, headers=tv)
    assert r_ren.status_code == 200 and r_ren.json()["layout"]["name"] == "Renamed"

    r_del = client.post(f"/api/tv/multiview/layouts/{lid}/delete", headers=tv)
    assert r_del.status_code == 200 and r_del.json()["ok"] is True


def test_works_with_no_plex(client, no_plex):
    _seed_channels()
    r = _create(client, "No Plex", ["5.1", "9.1"])
    assert r.status_code == 200
    lid = r.json()["layout"]["id"]
    assert client.get("/api/tv/multiview/layouts").json()["layouts"][0]["name"] == "No Plex"
    assert client.post(f"/api/tv/multiview/layouts/{lid}/rename", data={"name": "Antenna"}).status_code == 200
    assert client.post(f"/api/tv/multiview/layouts/{lid}/delete").status_code == 200
