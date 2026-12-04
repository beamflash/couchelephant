"""A Plex DVR that records into a library folder, moves the file and cuts it.

It drives `fake_plex.STATE` (the schedule and the library listing) and the
files on disk together, so what the server says and what the folder holds never
disagree unless a test makes them.

What it reproduces:
  - a recording grows in `<library>/<folder>/.grab/<odd name>/` while its grab
    is `inprogress`, and `.grab` is never listed as library content
  - at the end Plex moves the file to its final place. `rename` keeps the inode,
    `copy_delete` gives a new one, `cut` and `reencode` write a new file, and
    `replace_late` swaps the file for a cut one after the item exists
  - a finished grab has no `Metadata.title`, only the library item does
  - the library item (`Media/Part/file`) exists only once the file has moved
"""
import os
import shutil
import time
import uuid

from tests import fake_plex, teststreams

# Section key to the folder under the library. The fake's /library/sections
# says the same: "1" is films, "2" is tv.
FOLDERS = {"1": "films", "2": "tv"}
PLEX_ROOT = "/media/video"
TS = 188


class PlexDvr:
    def __init__(self, library: str):
        self.library = library
        self.state = fake_plex.STATE
        self._src = {}          # grab id -> source file to grow from
        self._pos = {}          # grab id -> bytes written so far
        self._seconds = {}      # grab id -> seconds the source covers
        self._truth = {}
        self._next = 0

    # ---------- recording ----------

    def start(self, grab_id: str, vcn: str, title: str, section: str = "2",
              seconds: int = 120, odd_name: bool = True,
              source: str | None = None) -> str:
        """Add an `inprogress` grab and return its `.grab` file's path."""
        folder = os.path.join(self.library, FOLDERS[section], ".grab")
        if odd_name:
            folder = os.path.join(folder, uuid.uuid4().hex[:12] + "-grab")
            name = "0.ts"
        else:
            name = f"{title}.ts"
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, name)
        open(path, "wb").close()
        now = int(time.time())
        self.state.grabs[grab_id] = {
            "id": grab_id, "mediaSubscriptionID": str(900 + len(self.state.grabs)),
            "mediaIndex": "0", "status": "inprogress",
            "Metadata": {
                "guid": f"plex://episode/{grab_id}",
                "title": title, "grandparentTitle": title,
                "Media": [{"id": f"{vcn}-{now}", "channelVcn": vcn,
                           "beginsAt": now, "endsAt": now + seconds,
                           "protocol": "livetv"}]},
            "_path": path, "_section": section, "_title": title,
            "_seconds": seconds, "_begins": now,
        }
        self._src[grab_id] = source
        self._pos[grab_id] = 0
        self._grown: dict[str, float] = getattr(self, "_grown", {})
        self._grown[grab_id] = 0.0
        self._seconds[grab_id] = seconds
        return path

    def grow(self, grab_id: str, seconds: float) -> None:
        """Append `seconds` of recording, in whole 188-byte packets."""
        g = self.state.grabs[grab_id]
        src = self._src.get(grab_id)
        if src:
            total = os.path.getsize(src)
            self._grown = getattr(self, "_grown", {})
            self._grown[grab_id] = self._grown.get(grab_id, 0.0) + float(seconds)
            if self._grown[grab_id] >= self._seconds[grab_id]:
                target = total
            else:
                target = int(total * self._grown[grab_id] / self._seconds[grab_id])
            start = self._pos[grab_id]
            with open(src, "rb") as f:
                f.seek(start)
                data = f.read(max(0, min(target - start, total - start)))
            if start + len(data) < total:
                data = data[:len(data) // TS * TS]
        else:
            # Null packets: a valid transport stream that carries nothing.
            n = max(1, int(seconds * 50))
            data = (b"\x47\x1f\xff\x10" + b"\xff" * (TS - 4)) * n
        with open(g["_path"], "ab") as f:
            f.write(data)
        self._pos[grab_id] += len(data)

    # ---------- ending ----------

    def finish(self, grab_id: str, how: str, **kw) -> str:
        """End the recording one way. Returns the final file's path ('' if none)."""
        g = self.state.grabs[grab_id]
        if how == "cancel":
            # Plex drops the grab and the partial file with it.
            if os.path.exists(g["_path"]):
                os.remove(g["_path"])
            del self.state.grabs[grab_id]
            return ""
        if how == "delete":
            if os.path.exists(g["_path"]):
                os.remove(g["_path"])
            key = g.get("_item")
            if key:
                self.state.items.pop(key, None)
            del self.state.grabs[grab_id]
            return ""
        final = self._final_path(g)
        os.makedirs(os.path.dirname(final), exist_ok=True)
        src = g["_path"]
        if how == "rename":
            os.rename(src, final)
        elif how == "copy_delete":
            shutil.copy(src, final)
            os.remove(src)
        elif how == "cut":
            self._truth[grab_id] = teststreams.cut(src, final, kw["remove"])
            os.remove(src)
        elif how == "reencode":
            teststreams.reencode(src, final)
            os.remove(src)
        elif how == "replace_late":
            # The item exists with the whole file, then Plex swaps in the cut
            # one. The new file has a new inode and a new size.
            os.rename(src, final)
            self._item(grab_id, g, final)
            tmp = final + ".new"
            self._truth[grab_id] = teststreams.cut(final, tmp, kw["remove"])
            os.replace(tmp, final)
            self._refresh_item(g)
            self._complete(g)
            return final
        else:
            raise ValueError(f"unknown way to finish: {how}")
        self._item(grab_id, g, final)
        self._complete(g)
        return final

    def _final_path(self, g) -> str:
        day = time.strftime("%Y-%m-%d %H %M %S", time.localtime(g["_begins"]))
        title = g["_title"]
        folder = FOLDERS[g["_section"]]
        return os.path.join(self.library, folder, title, "Season 1",
                            f"{title} - {day} - {title}.ts")

    def _item(self, grab_id: str, g, final: str) -> None:
        self._next += 1
        key = str(7000 + self._next)
        rel = os.path.relpath(final, self.library)
        now = int(time.time())
        dur = int(g["_seconds"])
        self.state.items[key] = {
            "ratingKey": key, "type": "episode", "guid": g["Metadata"]["guid"],
            "title": g["_title"], "grandparentTitle": g["_title"],
            "parentIndex": 1, "index": self._next,
            "addedAt": now, "originallyAvailableAt": time.strftime("%Y-%m-%d"),
            "duration": dur * 1000, "viewCount": 0,
            "Media": [{"container": "mpegts", "origin": "dvr", "videoCodec": "mpeg2video",
                       "audioCodec": "ac3", "audioChannels": 6,
                       "duration": dur * 1000,
                       "Part": [{"file": f"{PLEX_ROOT}/{rel}",
                                 "container": "mpegts",
                                 "size": os.path.getsize(final)}]}],
            "_section": g["_section"], "_local": final,
        }
        g["_item"] = key

    def _refresh_item(self, g) -> None:
        item = self.state.items[g["_item"]]
        part = item["Media"][0]["Part"][0]
        part["size"] = os.path.getsize(item["_local"])

    def _complete(self, g) -> None:
        # A finished grab carries no title, as the real schedule's do.
        g["status"] = "complete"
        g["Metadata"].pop("title", None)

    # ---------- reading back ----------

    def item_for(self, grab_id: str) -> str:
        """The rating key once the item exists, else an empty string."""
        return self.state.grabs.get(grab_id, {}).get("_item", "")

    def truth(self, grab_id: str) -> list[tuple]:
        """The true segments `(final_start, final_end, copy_start)` of a `cut`."""
        return self._truth.get(grab_id, [])
