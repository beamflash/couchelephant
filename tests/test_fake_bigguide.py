"""The large test guide: real-looking numbers, uneven programs, and it pages."""
import time

from app import db
from app.guides import index as guide_index
from tests import fake_bigguide


def test_big_lineup_is_sorted_and_unique():
    lineup = fake_bigguide.big_lineup(2000)
    nums = [c["number"] for c in lineup]
    assert len(nums) == 2000
    assert len(set(nums)) == 2000
    assert nums == sorted(nums, key=guide_index.parse_vcn)
    assert any("." in n for n in nums) and any("." not in n for n in nums)
    assert all(2 <= guide_index.parse_vcn(n)[0] <= 999 for n in nums)


def test_program_lengths_are_uneven(client):
    with db.tx() as c:
        fake_bigguide.install(c, 2000)
    now = int(time.time())
    page = client.get("/api/tv/guide", params={"paged": 1, "limit": 50, "start": now}).json()
    rows = page["channels"]
    assert len(rows) == 50
    lengths = {(p["ends_at"] - p["begins_at"]) // 60 for r in rows for p in r["programs"]}
    assert len(lengths) >= 5, lengths
    for r in rows:
        assert any(p["begins_at"] <= now < p["ends_at"] for p in r["programs"]), r["channel"]


def test_paged_guide_pages_past_the_first_window(client):
    with db.tx() as c:
        fake_bigguide.install(c, 2000)
        lineup = fake_bigguide.numbers(c)
    now = int(time.time())
    page = client.get("/api/tv/guide", params={"paged": 1, "limit": 60, "start": now}).json()
    assert len(page["channels"]) == 60
    assert page["next_cursor"]
    seen = [r["channel"]["number"] for r in page["channels"]]
    for _ in range(3):
        page = client.get("/api/tv/guide", params={
            "limit": 60, "cursor": page["next_cursor"], "direction": "after",
            "start": now}).json()
        seen += [r["channel"]["number"] for r in page["channels"]]
    assert len(seen) == 240
    assert seen == lineup[:240]          # in order, no gaps, no repeats

    around = client.get("/api/tv/guide", params={
        "limit": 60, "direction": "around", "anchor": lineup[30], "start": now}).json()
    assert around["has_prev"] is True
    assert lineup[30] in [r["channel"]["number"] for r in around["channels"]]


def test_uninstall_brings_the_other_channels_back(client):
    with db.tx() as c:
        c.execute("INSERT INTO channels (vcn, title) VALUES ('7.1', 'Local')")
        guide_index.sync_channel_metadata(c)
        fake_bigguide.install(c, 100)
    shown = db.one("SELECT shown FROM channels WHERE vcn = '7.1'")["shown"]
    assert shown == 0
    with db.tx() as c:
        fake_bigguide.uninstall(c)
    assert db.one("SELECT shown FROM channels WHERE vcn = '7.1'")["shown"] == 1
    assert db.one("SELECT COUNT(*) n FROM channels WHERE made_by = 'bigguide'")["n"] == 0
