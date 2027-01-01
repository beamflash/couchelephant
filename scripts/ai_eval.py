#!/usr/bin/env python3
"""Measure AI ad detection on real recordings: accuracy, tokens and time.

Runs the code in /app/app (bind-mount a working tree there) in a throwaway
container, on a COPY of the server's database, so the real server is never
touched. Results go to /data/eval/results.jsonl.

  ai_eval.py run --ids 10,11 --model haiku --label haiku
  ai_eval.py follow --model haiku --label live-haiku     # follow recordings as they grow
  ai_eval.py strip --id 10 --at 3605                      # frames around a time, to look at
  ai_eval.py report --truth sonnet-full

"""
import argparse
import glob
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time

sys.path.insert(0, "/app")
from app import adskip, advision, aiservices, db, recorder  # noqa: E402

OUT = "/data/eval"
PROD_DB = "/prod/couchelephant.db"
log = logging.getLogger("ai_eval")


# ---------- the standard detector's breaks, as the AI's hints ----------

def std_breaks(rec, src) -> list[tuple[float, float]]:
    """The standard detector's breaks. Once the AI checked a recording the
    server keeps only the AI's rows, so they come from comskip's own EDL, or
    a fresh comskip run into /data/eval."""
    cache = f"{OUT}/std-{rec['id']}.json"
    if os.path.exists(cache):
        return [tuple(x) for x in json.load(open(cache))]
    edls = glob.glob(os.path.join(recorder.rec_dir(rec["uid"]), "ads", "*.edl"))
    if edls:
        breaks = adskip.read_edl(edls[0])
    else:
        work = f"{OUT}/cs-{rec['id']}"
        os.makedirs(work, exist_ok=True)
        ini = os.path.join(work, "comskip.ini")
        open(ini, "w").write(adskip._INI)
        subprocess.run(["nice", "-n", "19", adskip.COMSKIP, f"--ini={ini}", f"--output={work}", src],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=work)
        found = glob.glob(os.path.join(work, "*.edl"))
        breaks = adskip.read_edl(found[0]) if found else []
    json.dump(breaks, open(cache, "w"))
    return breaks


def seed_std(rec_id: int, breaks) -> None:
    with db.tx() as c:
        c.execute("DELETE FROM ad_breaks WHERE recording_id = ?", (rec_id,))
        c.executemany("INSERT INTO ad_breaks (recording_id, start_s, end_s, final, source) "
                      "VALUES (?, ?, ?, 1, 'comskip')", [(rec_id, s, e) for s, e in breaks])


# ---------- counting calls, tokens and skipped steps ----------

class Meter:
    def __init__(self):
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        self.calls = {"pass1": 0, "pass2": 0, "expand": 0}
        self.tin = self.tout = 0
        self.skipped = []

    def kind(self, prompt: str) -> str:
        return "pass1" if prompt.startswith("PASS 1") else "pass2" if prompt.startswith("PASS 2") else "expand"


meter = Meter()
_real_analyze = aiservices.analyze_vision
_real_usage = aiservices._record_usage


def _analyze(provider_id, chosen_model, image_bytes, prompt, schema, **kw):
    k = meter.kind(prompt)
    with meter.lock:
        meter.calls[k] += 1
    return _real_analyze(provider_id, chosen_model, image_bytes, prompt, schema, **kw)


def _usage(provider_id, tin, tout):
    with meter.lock:
        meter.tin += int(tin or 0)
        meter.tout += int(tout or 0)
    return _real_usage(provider_id, tin, tout)


class _SkipLog(logging.Handler):
    def emit(self, record):
        msg = record.getMessage()
        if "skipped" in msg:
            meter.skipped.append(msg)


aiservices.analyze_vision = _analyze
aiservices._record_usage = _usage
logging.getLogger("couchelephant.advision").addHandler(_SkipLog())


def set_model(model: str) -> None:
    for k in ("adskip_ai_recorded_model", "adskip_ai_live_model"):
        db.set_setting(k, model)
    db.set_setting("adskip_ai_live_provider", "same")
    # The test copy never learns or shares fingerprints.
    db.set_setting("adrecon_enabled", "0")
    db.set_setting("adrecon_share", "0")
    with db.tx() as c:
        c.execute("UPDATE ai_providers SET paused_reason = '', paused_until = NULL, consecutive_fails = 0")


def _rev() -> str:
    """Which prompt a run used, so results from different prompts never mix."""
    import hashlib
    import inspect
    text = getattr(advision, "_WHAT_IS_AN_AD", "") + "".join(
        inspect.getsource(getattr(advision, f)) for f in ("_tiles_prompt", "_edges_prompt", "_scan_tiles")
        if hasattr(advision, f))
    return hashlib.md5(text.encode()).hexdigest()[:6]


def emit(row: dict) -> None:
    os.makedirs(OUT, exist_ok=True)
    with open(f"{OUT}/results.jsonl", "a") as f:
        f.write(json.dumps(row) + "\n")
    print(json.dumps(row), flush=True)


# ---------- files: recordings the server no longer lists ----------

def cmd_files(a):
    """Put files in the test database as finished recordings: id=path,..."""
    db.init()
    for pair in a.map.split("|"):
        rid, path = pair.split("=", 1)
        name = os.path.basename(path)
        with db.tx() as c:
            c.execute("DELETE FROM recordings WHERE id = ?", (int(rid),))
            c.execute("INSERT INTO recordings (id, uid, kind, state, recorded_by, title, show_title, "
                      "section, library_path, ads_final) VALUES (?, ?, 'recording', 'finished', "
                      "'couchelephant', ?, ?, ?, ?, 1)",
                      (int(rid), f"file{rid}", name, name.split(" - ")[0],
                       "sports" if "NFL" in name else "shows", path))


# ---------- run: whole finished recordings ----------

def cmd_run(a):
    set_model(a.model)
    for rid in [int(x) for x in a.ids.split(",")]:
        rec = db.one("SELECT * FROM recordings WHERE id = ?", (rid,))
        src = advision._source_path(rec)
        dur = advision._recording_duration(rec, src)
        std = std_breaks(rec, src)
        seed_std(rid, std)
        meter.reset()
        began = time.monotonic()
        err, breaks = "", []
        try:
            breaks = advision.scan_recording(rec)
        except Exception as exc:  # noqa: BLE001
            err = str(exc)
        emit({"label": a.label, "model": a.model, "method": "tiles", "rev": _rev(), "id": rid,
              "title": rec["show_title"] or rec["title"], "dur": round(dur or 0),
              "secs": round(time.monotonic() - began), "tokens_in": meter.tin,
              "tokens_out": meter.tout, "calls": dict(meter.calls), "skipped": meter.skipped,
              "std": std, "breaks": breaks, "error": err, "at": int(time.time())})


# ---------- follow: recordings in progress, like the live lane ----------

def _sync_live() -> list[int]:
    """Copy the server's recordings in progress into the test database."""
    p = sqlite3.connect(f"file:{PROD_DB}?mode=ro", uri=True)
    p.row_factory = sqlite3.Row
    live = p.execute("SELECT * FROM recordings WHERE kind IN ('recording','live') "
                     "AND state = 'recording' AND live_source IS NULL").fetchall()
    cols = [r[1] for r in db.query("PRAGMA table_info(recordings)")]
    ids = []
    with db.tx() as c:
        for r in live:
            keep = [k for k in r.keys() if k in cols]
            c.execute(f"INSERT OR REPLACE INTO recordings ({','.join(keep)}) "
                      f"VALUES ({','.join('?' * len(keep))})", [r[k] for k in keep])
            ids.append(r["id"])
        # The server's own standard breaks, which can start a check early.
        for rid in ids:
            std = p.execute("SELECT start_s, end_s, final FROM ad_breaks WHERE recording_id = ? "
                            "AND COALESCE(source, 'comskip') != 'ai'", (rid,)).fetchall()
            c.execute("DELETE FROM ad_breaks WHERE recording_id = ? AND COALESCE(source, 'comskip') != 'ai'", (rid,))
            c.executemany("INSERT INTO ad_breaks (recording_id, start_s, end_s, final, source) "
                          "VALUES (?, ?, ?, ?, 'comskip')", [(rid, a, b, f) for a, b, f in std])
        # Finished on the server: finished here too, so the lane lets go.
        c.execute(f"UPDATE recordings SET state = 'finished' WHERE state = 'recording' "
                  f"AND id NOT IN ({','.join('?' * len(ids)) or 'NULL'})", ids)
    p.close()
    return ids


def cmd_follow(a):
    set_model(a.model)
    db.set_setting("adskip_ai_enabled", "1")
    db.set_setting("adskip_ai_live", "1")
    with db.tx() as c:
        c.execute("UPDATE recordings SET state = 'finished' WHERE state = 'recording'")
    idle_since = time.monotonic()
    seen: dict[int, float] = {}
    while True:
        ids = _sync_live()
        if a.watched and ids:
            # As if a player were on each one, the case Skip ad is for.
            with db.tx() as c:
                c.execute(f"UPDATE recordings SET watched_at = ? WHERE id IN ({','.join('?' * len(ids))})",
                          [int(time.time())] + ids)
        if ids:
            idle_since = time.monotonic()
        elif time.monotonic() - idle_since > a.idle_min * 60:
            print("nothing recording for", a.idle_min, "min; done", flush=True)
            return
        for rid in ids:
            rec = db.one("SELECT * FROM recordings WHERE id = ?", (rid,))
            have = recorder.view_info(rec["uid"]).get("seconds") or 0.0
            # What a player would be offered right now, and how far the
            # stream itself has got: the gap is how late Skip ad comes.
            offered = adskip.breaks_for(rec).get("breaks", [])
            key = json.dumps(offered)
            if seen.get(rid) != key:
                seen[rid] = key
                emit({"label": a.label, "kind": "offered", "id": rid, "title": rec["title"],
                      "stream_s": round(have), "offered": offered, "at": int(time.time())})
        meter.reset()
        began = time.monotonic()
        if advision._run_next(lane="live"):
            stat = (advision._load_stats() or [{}])[-1]
            emit({"label": a.label, "kind": "window", "secs": round(time.monotonic() - began),
                  "tokens_in": meter.tin, "tokens_out": meter.tout, "calls": dict(meter.calls),
                  "skipped": meter.skipped, "stat": stat, "at": int(time.time())})
        else:
            time.sleep(20)


# ---------- strip: frames around a time, to look at by eye ----------

def cmd_strip(a):
    rec = db.one("SELECT * FROM recordings WHERE id = ?", (a.id,))
    src = advision._source_path(rec)
    t0 = max(0.0, a.at - a.span)
    frames = advision._extract_frames(a.id, src, t0, 2 * a.span, a.step, nokey=False)
    img = advision.build_sheet(frames, start_s=t0, step_s=a.step, cols=6,
                               title=f"{rec['title']} {int(t0)}..{int(a.at + a.span)}s")
    path = f"{OUT}/strip-{a.id}-{int(a.at)}.jpg"
    open(path, "wb").write(img)
    print(path)


# ---------- report: compare each run with the reference ----------

def _overlap(a, b):
    return max(0.0, min(a[1], b[1]) - max(a[0], b[0]))


def score(ref, got):
    ref_ad = sum(e - s for s, e in ref)
    hit = sum(_overlap(r, g) for r in ref for g in got)
    got_ad = sum(e - s for s, e in got)
    edges = []
    for r in ref:
        best = max(got, key=lambda g: _overlap(r, g), default=None)
        if best and _overlap(r, best) > 0:
            edges.append((best[0] - r[0], best[1] - r[1]))
    return {
        "missed_s": round(ref_ad - hit), "extra_s": round(got_ad - hit),
        "found": f"{len(edges)}/{len(ref)}",
        "start_err": round(sum(abs(x) for x, _ in edges) / len(edges), 1) if edges else None,
        "end_err": round(sum(abs(y) for _, y in edges) / len(edges), 1) if edges else None,
        # Skip ad lands in the show (end too late) or in an ad (end too early).
        "end_late_max": round(max((y for _, y in edges), default=0), 1),
        "end_early_max": round(-min((y for _, y in edges), default=0), 1),
    }


def cmd_report(a):
    rows = [json.loads(x) for x in open(f"{OUT}/results.jsonl") if '"breaks"' in x]
    truth = {}
    for path in glob.glob(f"{OUT}/truth-*.json"):
        truth[int(re.search(r"truth-(\d+)", path).group(1))] = [tuple(x) for x in json.load(open(path))]
    for r in rows:
        if r["label"] == a.truth and r["id"] not in truth:
            truth[r["id"]] = [tuple(x) for x in r["breaks"]]
    for r in rows:
        ref = truth.get(r["id"])
        sc = score(ref, [tuple(x) for x in r["breaks"]]) if ref is not None else {}
        std = score(ref, [tuple(x) for x in r["std"]]) if ref is not None else {}
        print(f"{r['label']:<14} {r['id']:>4} {r['dur']:>6}s {r['secs']:>5}s "
              f"tok {r['tokens_in']:>8}/{r['tokens_out']:<6} calls {r['calls']} "
              f"skip {len(r['skipped'])} err {r['error'][:40]!r}\n      ai {sc}\n     std {std}")


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--ids", required=True)
    r.add_argument("--model", default="auto:fast")
    r.add_argument("--label", required=True)
    r.add_argument("--passes", default="full", help=argparse.SUPPRESS)   # older queue scripts
    f = sub.add_parser("follow")
    f.add_argument("--model", default="auto:fast")
    f.add_argument("--label", required=True)
    f.add_argument("--idle-min", type=float, default=30)
    f.add_argument("--watched", action="store_true", help="treat every recording as being watched")
    s = sub.add_parser("strip")
    s.add_argument("--id", type=int, required=True)
    s.add_argument("--at", type=float, required=True)
    s.add_argument("--span", type=float, default=30)
    s.add_argument("--step", type=float, default=2)
    m = sub.add_parser("files")
    m.add_argument("--map", required=True, help="id=path|id=path")
    p = sub.add_parser("report")
    p.add_argument("--truth", default="")
    a = ap.parse_args()
    db.init()
    {"run": cmd_run, "follow": cmd_follow, "strip": cmd_strip, "files": cmd_files,
     "report": cmd_report}[a.cmd](a)


if __name__ == "__main__":
    shutil.os.makedirs(OUT, exist_ok=True)
    main()
