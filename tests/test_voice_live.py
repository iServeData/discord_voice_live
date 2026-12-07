import json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import discord_voice_live as v

G = v.parse_groups("friday=000000000000000011;tactical=000000000000000021,000000000000000022")
CH = [{"id": "000000000000000011"}, {"id": "000000000000000021"}, {"id": "000000000000000022"}]
T0 = 1792000000.0

def w(*chans, channels=CH):
    return {"channels": channels, "members": [{"username": "x%d" % i, "id": str(i), "channel_id": c} for i, c in enumerate(chans)]
            + [{"username": "idle", "id": "99"}]}

def test_counts_and_no_names():
    d = v.compute(G, w("000000000000000011", "000000000000000021", "000000000000000022", "000000000000000022"), {}, T0, 600)
    assert d["groups"]["friday"]["count"] == 1 and d["groups"]["tactical"]["count"] == 3
    assert d["groups"]["tactical"]["channels"]["000000000000000022"] == 2
    s = json.dumps(d); assert "x0" not in s and "idle" not in s and '"99"' not in s
    assert d["groups"]["friday"]["occupied_since"] == v.iso(T0)

def test_session_survives_short_gap_and_ends_after_grace():
    d1 = v.compute(G, w("000000000000000011"), {}, T0, 600)
    d2 = v.compute(G, w(), d1, T0 + 300, 600)                       # empty 5 min
    assert d2["groups"]["friday"]["occupied_since"] == v.iso(T0)
    d3 = v.compute(G, w("000000000000000011"), d2, T0 + 540, 600)  # back within grace
    assert d3["groups"]["friday"]["occupied_since"] == v.iso(T0)
    d4 = v.compute(G, w(), d3, T0 + 540 + 601, 600)                 # empty > grace
    assert d4["groups"]["friday"]["occupied_since"] is None
    assert d4["groups"]["friday"]["last_occupied_at"] == v.iso(T0 + 540)
    d5 = v.compute(G, w("000000000000000011"), d4, T0 + 3000, 600) # new session
    assert d5["groups"]["friday"]["occupied_since"] == v.iso(T0 + 3000)

def test_fetch_failure_keeps_history_and_flags():
    d1 = v.compute(G, w("000000000000000011"), {}, T0, 600)
    d2 = v.compute(G, None, d1, T0 + 60, 600)
    assert d2["source_ok"] is False and d2["groups"]["friday"]["count"] is None
    assert d2["observed_at"] == v.iso(T0) and d2["groups"]["friday"]["occupied_since"] == v.iso(T0)

def test_unlisted_channel_flagged():
    d = v.compute(G, w(channels=CH[1:]), {}, T0, 600)
    assert d["groups"]["friday"]["listed"] is False and d["groups"]["tactical"]["listed"] is True

def test_bad_groups_rejected():
    for bad in ["", "friday=", "BAR=000000000000000011", "friday=123", "friday=000000000000000011,abc"]:
        try: v.parse_groups(bad); assert False, bad
        except ValueError: pass

def test_atomic_write(tmp_path):
    p = tmp_path / "voice.json"; v.write_atomic(str(p), {"version": 1}); assert json.loads(p.read_text()) == {"version": 1}
    assert oct(os.stat(p).st_mode & 0o777) == "0o644" and len(os.listdir(tmp_path)) == 1


# ---------------------------------------------------------------- shared schedule file
A, B, C = "000000000000000031", "000000000000000032", "000000000000000033"


def sched(tmp, events):
    p = tmp / "schedule.json"
    p.write_text(json.dumps({"timezone": "UTC", "events": events}))
    return str(p)


def test_groups_from_schedule_file(tmp_path):
    path = sched(tmp_path, {"seeds": {"channels": [A, B]}, "seeds-am": {"voice_group": "seeds", "channels": [B, C]},
                            "friday": {"channels": [C]}, "launch": {"slots": []}})
    guild, groups = v.load_settings({"VOICE_GUILD_ID": "0" * 17 + "1", "VOICE_SCHEDULE_FILE": path})
    assert groups == {"seeds": [A, B, C], "friday": [C]}


def test_schedule_file_and_env_groups_combine_but_never_overlap(tmp_path):
    path = sched(tmp_path, {"seeds": {"channels": [A]}})
    _, groups = v.load_settings({"VOICE_GROUPS": "other=%s" % C, "VOICE_SCHEDULE_FILE": path})
    assert groups == {"other": [C], "seeds": [A]}
    try:
        v.load_settings({"VOICE_GROUPS": "seeds=%s" % C, "VOICE_SCHEDULE_FILE": path})
        assert False, "overlap should fail"
    except ValueError as e:
        assert "keep each in one place" in str(e)


def test_broken_schedule_file_keeps_last_groups(tmp_path, monkeypatch, capsys):
    out = tmp_path / "voice.json"
    out.write_text(json.dumps({"version": 1, "groups": {"seeds": {"listed": True, "count": 0, "channels": {A: 0, B: 0}}}}))
    (tmp_path / "schedule.json").write_text("{ not json")
    monkeypatch.setattr(v, "fetch_widget", lambda g: {"channels": [{"id": A}, {"id": B}], "members": [{"channel_id": A}]})
    for k, val in {"VOICE_GUILD_ID": "0" * 17 + "1", "VOICE_OUT": str(out), "VOICE_GROUPS": "",
                   "VOICE_SCHEDULE_FILE": str(tmp_path / "schedule.json")}.items():
        monkeypatch.setenv(k, val)
    assert v.main() == 0
    doc = json.loads(out.read_text())
    assert doc["groups"]["seeds"]["count"] == 1 and set(doc["groups"]["seeds"]["channels"]) == {A, B}
    assert "using the groups from the last voice.json" in capsys.readouterr().err


# ------------------------------------------------------------------ 1.3 VOICE_DEFER
QB = {"version": 1, "counted_by": "questersboard", "source_ok": True, "observed_at": v.iso(T0),
      "groups": {"tactical": {"listed": True, "count": 4, "channels": {"000000000000000021": 4},
                              "occupied_since": v.iso(T0 - 600), "last_occupied_at": v.iso(T0),
                              "counted_by": "questersboard"}}}


def test_parse_defer():
    assert v.parse_defer("bar=https://community.example.org/bar/quester/voice.json") == {
        "bar": "https://community.example.org/bar/quester/voice.json"}
    for bad in ("bar=http://community.example.org/x", "Bad=https://x.example.org", "bar"):
        try:
            v.parse_defer(bad)
        except ValueError:
            continue
        raise AssertionError(bad)


def test_deferred_group_is_relayed_not_counted():
    d = v.compute({"friday": G["friday"]}, w("000000000000000011"), {}, T0, 600)
    v.apply_defer(d, {"tactical": "https://x"}, {"tactical": QB}, {}, T0, 900)
    g = d["groups"]["tactical"]
    assert g["count"] == 4 and g["counted_by"] == "questersboard" and g["deferred_at"] == v.iso(T0)
    assert g["occupied_since"] == v.iso(T0 - 600) and d["groups"]["friday"]["count"] == 1


def test_only_a_fresh_questersboard_document_counts():
    assert v.deferred_group(QB, "tactical", T0) is not None
    assert v.deferred_group(dict(QB, counted_by=None), "tactical", T0) is None
    assert v.deferred_group(dict(QB, source_ok=False), "tactical", T0) is None
    assert v.deferred_group(QB, "tactical", T0 + 301) is None               # stale
    assert v.deferred_group(QB, "friday", T0) is None


def test_hold_then_fall_back_to_counting():
    d1 = {"version": 1, "groups": {}}
    v.apply_defer(d1, {"tactical": "https://x"}, {"tactical": QB}, {}, T0, 900)
    d2 = v.compute({"friday": G["friday"]}, w(), d1, T0 + 600, 600)          # counter quiet 10 min: hold
    v.apply_defer(d2, {"tactical": "https://x"}, {}, d1, T0 + 600, 900)
    assert d2["groups"]["tactical"]["count"] is None and d2["groups"]["tactical"]["counted_by"] == "questersboard"
    d3 = v.compute(G, w("000000000000000021"), d2, T0 + 1000, 600)          # past the hold: count it here
    v.apply_defer(d3, {"tactical": "https://x"}, {}, d2, T0 + 1000, 900)
    assert d3["groups"]["tactical"]["count"] == 1 and "counted_by" not in d3["groups"]["tactical"]
    d4 = {"version": 1, "groups": {}}                                        # not counted here at all
    v.apply_defer(d4, {"tactical": "https://x"}, {}, d2, T0 + 1000, 900)
    assert d4["groups"]["tactical"] == {"listed": False, "count": None, "channels": {},
                                        "occupied_since": d2["groups"]["tactical"]["occupied_since"],
                                        "last_occupied_at": d2["groups"]["tactical"]["last_occupied_at"]}


def test_main_skips_counting_a_deferred_group(tmp_path, monkeypatch):
    out = tmp_path / "voice.json"
    monkeypatch.setenv("VOICE_OUT", str(out))
    monkeypatch.setenv("VOICE_GUILD_ID", "000000000000000001")
    monkeypatch.setenv("VOICE_GROUPS", "friday=000000000000000011;tactical=000000000000000021")
    monkeypatch.setenv("VOICE_DEFER", "tactical=https://community.example.org/fixture/quester/voice.json")
    monkeypatch.delenv("VOICE_SCHEDULE_FILE", raising=False)
    monkeypatch.setattr(v.time, "time", lambda: T0)
    monkeypatch.setattr(v, "fetch_widget", lambda g: w("000000000000000011", "000000000000000021"))
    monkeypatch.setattr(v, "fetch_doc", lambda url: QB)
    assert v.main() == 0
    d = json.loads(out.read_text())
    assert d["groups"]["tactical"]["count"] == 4 and d["groups"]["tactical"]["counted_by"] == "questersboard"
    assert d["groups"]["friday"]["count"] == 1

    def down(url):
        raise OSError("fixture: not answering")
    monkeypatch.setattr(v, "fetch_doc", down)
    monkeypatch.setattr(v.time, "time", lambda: T0 + 1000)                  # past the 900 s hold
    assert v.main() == 0
    d = json.loads(out.read_text())
    assert d["groups"]["tactical"]["count"] == 1 and "counted_by" not in d["groups"]["tactical"]
