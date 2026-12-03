#!/usr/bin/env python3
"""Watch a Plex DVR record, read only, and write down what it does.

Run it on the host that runs the CouchElephant container, against the library
share the container mounts, while a short show records through Plex. It GETs
Plex and reads the library folder. It never writes, renames, moves or deletes
anything there, and nothing it calls changes Plex.

    plex_probe.py --plex URL --token-env NAME --library PATH --out FILE
                  [--every 10] [--until-quiet 600]
    plex_probe.py --summary --out FILE

The token is read from the environment variable NAME and never reaches the log
or the output. `--summary` prints the answers the plan needs from a finished log.
"""
import argparse
import json
import os
import subprocess
import sys
import time

import httpx

RECENT = 10


def _get(client, base, path, params=None, headers=None):
    """One GET. Returns the parsed MediaContainer, or {"error": ...}."""
    try:
        r = client.get(base + path, params=params or {}, headers=headers or {})
        if r.status_code >= 400:
            return {"error": f"HTTP {r.status_code}"}
        return r.json().get("MediaContainer", {})
    except Exception as e:                      # noqa: BLE001 - recorded, not hidden
        return {"error": type(e).__name__}


def _stat(path, rel):
    try:
        st = os.stat(path)
    except OSError as e:
        return {"name": rel, "error": type(e).__name__}
    return {"name": rel, "size": st.st_size, "mtime": st.st_mtime,
            "ctime": st.st_ctime, "inode": st.st_ino, "dev": st.st_dev}


def section_folder(library: str, location: str) -> str | None:
    """Where a Plex library folder is on this machine.

    The longest tail of Plex's own path that exists under `library`; the
    library path itself when it already is that folder.
    """
    parts = [p for p in location.split("/") if p]
    for i in range(len(parts)):
        cand = os.path.join(library, *parts[i:])
        if os.path.isdir(cand):
            return cand
    return library if os.path.isdir(library) else None


def local_path(folder: str, location: str, plex_file: str) -> str | None:
    loc = location.rstrip("/") + "/"
    if plex_file.startswith(loc):
        return os.path.join(folder, plex_file[len(loc):])
    return None


def grab_tree(folder: str) -> list[dict]:
    """Every file under `.grab`: relative name, size, times, inode, device."""
    root = os.path.join(folder, ".grab")
    out = []
    for d, _subs, files in os.walk(root):
        for f in files:
            p = os.path.join(d, f)
            out.append(_stat(p, os.path.relpath(p, root)))
    return sorted(out, key=lambda e: e["name"])


def ffprobe(path: str) -> dict:
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_programs",
                            "-show_streams", "-of", "json", path],
                           capture_output=True, text=True, timeout=30)
        return json.loads(r.stdout or "{}") if r.returncode == 0 else {
            "error": f"ffprobe exit {r.returncode}"}
    except Exception as e:                      # noqa: BLE001
        return {"error": type(e).__name__}


class Probe:
    def __init__(self, base, token, library, out_path):
        self.base = base.rstrip("/")
        self.client = httpx.Client(timeout=20, headers={
            "Accept": "application/json", "X-Plex-Token": token})
        self.token = token
        self.library = library
        self.out_path = out_path
        self.first_keys = None      # item keys on the first tick
        self.watch = set()          # keys to read in full every tick
        self.probed = set()         # .grab files already ffprobed
        self.tick_no = 0

    def tick(self) -> dict:
        self.tick_no += 1
        g = lambda path, **kw: _get(self.client, self.base, path, **kw)  # noqa: E731
        rec = {"t": time.time(), "tick": self.tick_no}
        rec["scheduled"] = g("/media/subscriptions/scheduled").get("MediaGrabOperation")
        rec["subscriptions"] = g("/media/subscriptions").get("MediaSubscription")
        rec["dvrs"] = g("/livetv/dvrs").get("Dvr")
        secs = g("/library/sections")
        rec["sections"] = secs.get("Directory", secs)
        rec["recent"], rec["grab"], rec["final"], rec["ffprobe"] = {}, {}, [], {}
        keys_now = set()
        for s in (secs.get("Directory") or []):
            key = s.get("key")
            kind = 1 if s.get("type") == "movie" else 4
            page = g(f"/library/sections/{key}/all",
                     params={"type": kind, "sort": "addedAt:desc"},
                     headers={"X-Plex-Container-Start": "0",
                              "X-Plex-Container-Size": str(RECENT)})
            items = page.get("Metadata") or []
            rec["recent"][key] = items
            keys_now |= {i.get("ratingKey") for i in items}
            for loc in (s.get("Location") or []):
                folder = section_folder(self.library, loc.get("path", ""))
                if not folder:
                    continue
                tree = grab_tree(folder)
                rec["grab"][key] = tree
                for f in tree:
                    if f["name"] not in self.probed and "error" not in f:
                        self.probed.add(f["name"])
                        rec["ffprobe"][f["name"]] = ffprobe(
                            os.path.join(folder, ".grab", f["name"]))
                for i in items:
                    for m in (i.get("Media") or []):
                        for part in (m.get("Part") or []):
                            lp = local_path(folder, loc["path"], part.get("file", ""))
                            if lp:
                                rec["final"].append(_stat(lp, part["file"]))
        if self.first_keys is None:
            self.first_keys = keys_now
        else:
            self.watch |= keys_now - self.first_keys
        rec["metadata"] = {}
        for k in sorted(self.watch):
            rec["metadata"][k] = g(f"/library/metadata/{k}").get("Metadata")
        return rec

    def write(self, rec: dict) -> None:
        line = json.dumps(rec, default=str)
        # Belt and braces: the token is never put in a record, and if some
        # response ever echoed it, it still does not reach the file.
        line = line.replace(self.token, "***")
        with open(self.out_path, "a") as f:
            f.write(line + "\n")


def _signature(rec: dict) -> str:
    """What changes while a recording goes on, to tell when it has gone quiet."""
    sched = [(o.get("id"), o.get("status")) for o in (rec.get("scheduled") or [])]
    files = [(f["name"], f.get("size"), f.get("mtime"))
             for tree in rec["grab"].values() for f in tree]
    final = [(f["name"], f.get("size"), f.get("mtime"), f.get("inode"))
             for f in rec["final"]]
    return json.dumps([sched, files, final], default=str)


def _active(rec: dict) -> bool:
    return (any(rec["grab"].values())
            or any(o.get("status") == "inprogress" for o in (rec.get("scheduled") or [])))


def run(args, on_tick=None) -> int:
    token = os.environ.get(args.token_env, "")
    if not token:
        print(f"the environment variable {args.token_env} is empty", file=sys.stderr)
        return 2
    probe = Probe(args.plex, token, args.library, args.out)
    quiet_since, last_sig, seen_activity = None, None, False
    while True:
        started = time.time()
        rec = probe.tick()
        probe.write(rec)
        if on_tick:
            on_tick(probe.tick_no)
        if args.ticks and probe.tick_no >= args.ticks:
            return 0
        sig = _signature(rec)
        if _active(rec):
            seen_activity = True
        if sig != last_sig:
            last_sig, quiet_since = sig, time.time()
        elif seen_activity and time.time() - quiet_since >= args.until_quiet:
            return 0
        time.sleep(max(0.0, args.every - (time.time() - started)))


# ---------- the summary ----------

def _load(path):
    with open(path) as f:
        return [json.loads(x) for x in f if x.strip()]


def summarize(path: str) -> dict:
    """The answers the plan needs, from a finished log."""
    ticks = _load(path)
    t0 = ticks[0]["t"] if ticks else 0
    ans = {"ticks": len(ticks)}

    names = set()
    for r in ticks:
        for tree in r["grab"].values():
            names |= {f["name"] for f in tree}
    ans["grab_names"] = sorted(names)

    status = {}
    for r in ticks:
        for o in (r.get("scheduled") or []):
            status.setdefault(o.get("status"), round(r["t"] - t0))
    ans["status_first_seen_s"] = status

    # The item: when it first shows in the library, and whether the library
    # gives Media/Part/file for it before the file has left .grab.
    first_item = first_gone = None
    in_progress_part = None
    last_grab = {}
    for r in ticks:
        have_grab = any(r["grab"].values())
        for tree in r["grab"].values():
            for f in tree:
                last_grab[f["name"]] = f
        for md in (r.get("metadata") or {}).values():
            if first_item is None and md:
                first_item = round(r["t"] - t0)
            for m in (md or []):
                for med in (m.get("Media") or []):
                    for part in (med.get("Part") or []):
                        if have_grab and part.get("file"):
                            in_progress_part = part["file"]
        if first_gone is None and last_grab and not have_grab:
            first_gone = round(r["t"] - t0)
    ans["item_first_seen_s"] = first_item
    ans["grab_file_gone_s"] = first_gone
    ans["part_file_while_in_grab"] = in_progress_part

    # Move: same inode and device as the last .grab sighting means a rename.
    finals = [f for r in ticks for f in r["final"] if "inode" in f]
    if last_grab and finals:
        g = max(last_grab.values(), key=lambda f: f.get("size") or 0)
        f = finals[-1]
        ans["move"] = ("rename (same inode)" if (g["inode"], g["dev"]) == (f["inode"], f["dev"])
                       else "copy (new inode)")
    # Removal: the final file changing after it first appeared.
    seen, changes = {}, []
    for r in ticks:
        for f in r["final"]:
            if "inode" not in f:
                continue
            was = seen.get(f["name"])
            sig = (f["inode"], f["size"], f["mtime"])
            if was and was != sig:
                changes.append({"at_s": round(r["t"] - t0), "name": f["name"],
                                "new_inode": was[0] != f["inode"],
                                "size": [was[1], f["size"]]})
            seen[f["name"]] = sig
    ans["final_changes"] = changes

    # The DVR flag and the removal setting.
    flag = None
    for r in ticks:
        for items in r["recent"].values():
            for i in items:
                for m in (i.get("Media") or []):
                    flag = {"container": m.get("container"),
                            "file_ext": os.path.splitext(
                                (m.get("Part") or [{}])[0].get("file") or "")[1],
                            "top_level_fields": sorted(i)}
    ans["dvr_item_shape"] = flag
    ans["dvr_settings"] = {}
    ans["subscription_settings"] = {}
    for r in ticks:
        for d in (r.get("dvrs") or []):
            for s in (d.get("Setting") or []):
                ans["dvr_settings"][s.get("id")] = s.get("value")
            ans["dvr_fields"] = sorted(d)
        for sub in (r.get("subscriptions") or []):
            for s in (sub.get("Setting") or []):
                if "ffset" in s.get("id", "") or "adding" in s.get("id", ""):
                    ans["subscription_settings"][s["id"]] = s.get("value")
    return ans


def main(argv=None, on_tick=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--plex")
    ap.add_argument("--token-env")
    ap.add_argument("--library")
    ap.add_argument("--out", required=True)
    ap.add_argument("--every", type=float, default=10)
    ap.add_argument("--until-quiet", type=float, default=600)
    ap.add_argument("--ticks", type=int, default=0, help="stop after N ticks (tests)")
    ap.add_argument("--summary", action="store_true")
    args = ap.parse_args(argv)
    if args.summary:
        print(json.dumps(summarize(args.out), indent=2, default=str))
        return 0
    for need in ("plex", "token_env", "library"):
        if not getattr(args, need):
            ap.error(f"--{need.replace('_', '-')} is required")
    return run(args, on_tick)


if __name__ == "__main__":
    sys.exit(main())
