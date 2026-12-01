"""Linking a tuner channel to a guide channel, rule by rule."""
import pytest

from app import db
from app.guides import linking


@pytest.fixture(autouse=True)
def _no_plex():
    """These rules run in a house with no Plex; a Plex house's channels are
    never linked by a rule (tests/test_mixed_house.py)."""
    db.set_setting("plex_url", "")
    db.set_setting("plex_token", "")


@pytest.fixture(autouse=True)
def _sd_registered(monkeypatch):
    """Rule 2 reads SD rows, so SD is registered here as it is when it is on."""
    from app import guides
    from app.guides import sd
    monkeypatch.setitem(guides.KINDS, "sd", sd.SdSource)


def _source(kind):
    with db.tx() as c:
        return c.execute("INSERT INTO guide_sources (kind, name) VALUES (?, ?)",
                         (kind, kind)).lastrowid


def _gc(source_id, ext_id, name=None, callsign=None, number=None):
    with db.tx() as c:
        return c.execute(
            "INSERT INTO guide_channels (source_id, ext_id, name, callsign, "
            "number_hint) VALUES (?, ?, ?, ?, ?)",
            (source_id, ext_id, name, callsign, number)).lastrowid


def _ch(vcn, title=None, call_sign=None, tvg_id=None):
    with db.tx() as c:
        c.execute("INSERT INTO channels (vcn, title, call_sign, tvg_id) "
                  "VALUES (?, ?, ?, ?)", (vcn, title, call_sign, tvg_id))


def _link(vcn):
    return db.one("SELECT guide_channel_id AS g, guide_link_by AS b "
                  "FROM channels WHERE vcn = ?", (vcn,))


def test_normal_drops_case_spaces_and_punctuation():
    assert linking.normal("KCTV 5-HD!") == "kctv5hd"
    assert linking.normal(None) == ""


def test_rule_1_tvg_id_equals_xmltv_id():
    x = _source("xmltv")
    g = _gc(x, "kctv.us")
    _ch("5.1", tvg_id="kctv.us")
    assert linking.link_all() == {"linked": 1, "unlinked": 0}
    assert tuple(_link("5.1")) == (g, "tvg-id")


def test_rule_1_ignores_sd_sources():
    s = _source("sd")
    _gc(s, "kctv.us")
    _ch("5.1", tvg_id="kctv.us")
    linking.link_all()
    assert _link("5.1")["g"] is None


def test_rule_2_sd_number_equals_guide_number():
    s = _source("sd")
    g = _gc(s, "10001", number="5.1")
    _ch("5.1", title="Whatever")
    linking.link_all()
    assert tuple(_link("5.1")) == (g, "number")


def test_rule_3_name_or_callsign_ignoring_case_and_spaces():
    x = _source("xmltv")
    a = _gc(x, "a", name="KC TV 5")
    b = _gc(x, "b", callsign="wdaf")
    _ch("1", title="kc tv5")
    _ch("2", call_sign="WDAF")
    linking.link_all()
    assert tuple(_link("1")) == (a, "name")
    assert tuple(_link("2")) == (b, "name")


def test_rules_run_in_order():
    x = _source("xmltv")
    first = _gc(x, "id1", name="Other")
    _gc(x, "id2", name="Same Name")
    _ch("7", title="Same Name", tvg_id="id1")
    linking.link_all()
    assert tuple(_link("7")) == (first, "tvg-id")


def test_ambiguous_name_match_stays_unlinked():
    x = _source("xmltv")
    _gc(x, "a", name="News 9")
    _gc(x, "b", name="news9")
    _ch("9", title="News 9")
    assert linking.link_all() == {"linked": 0, "unlinked": 1}
    assert _link("9")["g"] is None


def test_an_unlinked_channel_stays_listed():
    _ch("3", title="Nobody Has This")
    linking.link_all()
    assert db.one("SELECT 1 FROM channels WHERE vcn = '3'")
    assert _link("3")["g"] is None


def test_a_user_link_survives_a_relink():
    x = _source("xmltv")
    mine = _gc(x, "mine", name="Mine")
    _gc(x, "auto", name="Auto")
    _ch("4", title="Auto")
    linking.set_link("4", mine)
    linking.link_all()
    assert tuple(_link("4")) == (mine, "user")


def test_a_user_can_unlink_and_it_stays_unlinked():
    x = _source("xmltv")
    _gc(x, "auto", name="Auto")
    _ch("4", title="Auto")
    linking.link_all()
    linking.set_link("4", None)
    linking.link_all()
    assert tuple(_link("4")) == (None, "user")


def test_two_xmltv_sources_sharing_an_id_stay_unlinked():
    g1, g2 = _gc(_source("xmltv"), "dup"), _gc(_source("xmltv"), "dup")
    assert g1 != g2
    _ch("5.1", tvg_id="dup")
    linking.link_all()
    assert _link("5.1")["g"] is None


def test_a_relink_keeps_a_link_after_a_duplicate_appears():
    x1, x2 = _source("xmltv"), _source("xmltv")
    g = _gc(x1, "a", name="News 9")
    _ch("9", title="News 9")
    linking.link_all()
    _gc(x2, "b", name="News 9")
    linking.link_all()
    assert tuple(_link("9")) == (g, "name")


def test_scoped_runs_match_a_full_run():
    def build():
        x1, x2 = _source("xmltv"), _source("xmltv")
        _gc(x1, "a", name="One")
        _gc(x1, "d", name="Dup")
        _gc(x2, "e", name="Dup")
        _gc(x2, "b", name="Two")
        for v, t in (("1", "One"), ("2", "Two"), ("3", "Dup")):
            _ch(v, title=t)
        return x1, x2

    x1, x2 = build()
    linking.link_all(x1)
    linking.link_all(x2)
    scoped = [tuple(_link(v)) for v in "123"]
    with db.tx() as c:
        c.execute("UPDATE channels SET guide_channel_id = NULL, guide_link_by = NULL")
    linking.link_all()
    assert scoped == [tuple(_link(v)) for v in "123"]
    assert scoped[2][0] is None


def test_a_link_into_a_deleted_source_is_dropped():
    x = _source("xmltv")
    _gc(x, "a", name="Gone")
    _ch("6", title="Gone")
    linking.link_all()
    with db.tx() as c:
        c.execute("DELETE FROM guide_sources WHERE id = ?", (x,))
    linking.link_all()
    assert _link("6")["g"] is None


def test_a_user_link_to_a_deleted_channel_goes_back_to_automatic():
    x = _source("xmltv")
    mine = _gc(x, "m", name="Other")
    _gc(x, "auto", name="Auto")
    _ch("4", title="Auto")
    linking.set_link("4", mine)
    with db.tx() as c:
        c.execute("DELETE FROM guide_channels WHERE id = ?", (mine,))
    linking.link_all()
    assert _link("4")["b"] == "name"


def test_a_user_link_into_a_disabled_source_survives_and_is_there_on_re_enable():
    x = _source("xmltv")
    g = _gc(x, "m", name="Mine")
    _ch("4", title="Other")
    linking.set_link("4", g)
    with db.tx() as c:
        c.execute("UPDATE guide_sources SET enabled = 0 WHERE id = ?", (x,))
    linking.link_all()
    assert tuple(_link("4")) == (g, "user")
    with db.tx() as c:
        c.execute("UPDATE guide_sources SET enabled = 1 WHERE id = ?", (x,))
    linking.link_all()
    assert tuple(_link("4")) == (g, "user")


def test_an_automatic_link_into_a_disabled_source_is_cleared():
    x = _source("xmltv")
    _gc(x, "a", name="Auto")
    _ch("4", title="Auto")
    linking.link_all()
    with db.tx() as c:
        c.execute("UPDATE guide_sources SET enabled = 0 WHERE id = ?", (x,))
    linking.link_all()
    assert _link("4")["g"] is None


def test_a_stale_automatic_link_is_dropped_when_its_guide_channel_goes():
    x = _source("xmltv")
    g = _gc(x, "a", name="Gone")
    _ch("6", title="Gone")
    linking.link_all()
    with db.tx() as c:
        c.execute("DELETE FROM guide_channels WHERE id = ?", (g,))
    assert linking.link_all() == {"linked": 0, "unlinked": 1}
    assert _link("6")["g"] is None


def test_link_all_for_one_source_leaves_other_links_alone():
    x1, x2 = _source("xmltv"), _source("xmltv")
    g1 = _gc(x1, "a", name="One")
    _gc(x2, "b", name="Two")
    _ch("1", title="One")
    _ch("2", title="Two")
    linking.link_all(x1)
    assert _link("1")["g"] == g1
    assert _link("2")["g"] is None
