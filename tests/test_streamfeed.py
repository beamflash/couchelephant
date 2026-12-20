"""The reader that keeps a playlist stream's address off ffmpeg's command line."""
import logging
import os
import select
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app import backups, db, recorder, streamfeed
from tests.test_capture_m3u import SHIM, _real_ffmpeg  # noqa: F401


def _serve(routes):
    """routes: path -> callable(handler, hits) or (status, headers, body)."""
    hits = {}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            path = self.path.split("?")[0]
            hits[path] = hits.get(path, 0) + 1
            r = routes.get(path)
            if callable(r):
                return r(self, hits[path])
            status, headers, body = r or (404, {}, b"no")
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_address[1]}", srv, hits


def _feed(url, **kw):
    got = []
    stop = threading.Event()
    f = streamfeed.Feeder(url, "UA", {}, "", stop)
    kw.get("before", lambda: None)()
    f.run(got.append)
    return b"".join(got)


def test_importing_streamfeed_leaves_the_http_loggers_alone():
    assert logging.getLogger("httpx").level == logging.NOTSET
    assert logging.getLogger("httpcore").level == logging.NOTSET


def test_the_feed_logs_no_address_but_other_threads_still_log(caplog):
    base, srv, _ = _serve({"/a.ts": (200, {}, b"x" * 100)})
    caplog.set_level(logging.DEBUG)
    try:
        def work():
            with streamfeed.quiet_http():
                _feed(base + "/a.ts?key=SECRETKEY")
        t = threading.Thread(target=work)
        t.start()
        t.join()
        assert "SECRETKEY" not in caplog.text and "127.0.0.1" not in caplog.text
        # Another thread's httpx line is untouched.
        logging.getLogger("httpx").info("plex line")
        assert "plex line" in caplog.text
    finally:
        srv.shutdown()


def test_pump_run_through_the_recorder_logs_no_address(caplog, monkeypatch, tmp_path):
    base, srv, _ = _serve({"/a.ts": (200, {}, b"x" * 100)})
    caplog.set_level(logging.DEBUG)
    try:
        with db.tx() as c:
            pid = c.execute("INSERT INTO playlists (name, location, enabled) "
                            "VALUES ('Mine', ?, 1)", (base + "/l.m3u",)).lastrowid
        box = {"id": 1, "kind": "m3u", "address": f"playlist:{pid}"}
        cap = recorder.Capture(lambda: [], str(tmp_path / "f.ts"), 1)
        monkeypatch.setenv("COUCHELEPHANT_CAPTURE_FFMPEG", "cat")
        cap._stream_ffmpeg(box, base + "/a.ts?token=SECRETKEY")
    finally:
        srv.shutdown()
    assert "SECRETKEY" not in caplog.text and "127.0.0.1" not in caplog.text


def test_hls_links_resolve_against_the_address_after_a_redirect():
    media = b"#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXT-X-MEDIA-SEQUENCE:0\n#EXTINF:4,\nseg0.ts\n#EXT-X-ENDLIST\n"
    master = b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=100\nv/media.m3u8\n"
    base, srv, hits = _serve({
        "/start": (302, {"Location": "/deep/master.m3u8"}, b""),
        "/deep/master.m3u8": (200, {}, master),
        "/deep/v/media.m3u8": (200, {}, media),
        "/deep/v/seg0.ts": (200, {}, b"SEGMENT0"),
    })
    try:
        assert _feed(base + "/start") == b"SEGMENT0"
    finally:
        srv.shutdown()


def test_a_media_playlist_redirect_resolves_its_segments_too():
    media = b"#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\nseg0.ts\n#EXT-X-ENDLIST\n"
    master = b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=100\n/m/media.m3u8\n"
    base, srv, _ = _serve({
        "/master.m3u8": (200, {}, master),
        "/m/media.m3u8": (302, {"Location": "/other/media.m3u8"}, b""),
        "/other/media.m3u8": (200, {}, media),
        "/other/seg0.ts": (200, {}, b"OK"),
    })
    try:
        assert _feed(base + "/master.m3u8") == b"OK"
    finally:
        srv.shutdown()


def test_a_sequence_reset_is_a_new_run_and_a_discontinuity_is_fine(monkeypatch):
    def pl(seq, names, extra=""):
        body = f"#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXT-X-MEDIA-SEQUENCE:{seq}\n{extra}"
        for n in names:
            body += f"#EXTINF:1,\n{n}\n"
        return body.encode()

    def live(h, n):
        body = {1: pl(10, ["a10.ts", "a11.ts"]),
                2: pl(10, ["a10.ts", "a11.ts", "a12.ts"]),
                3: pl(0, ["b0.ts", "b1.ts"], "#EXT-X-DISCONTINUITY\n") + b"#EXT-X-ENDLIST\n"}.get(
            n, pl(0, ["b0.ts", "b1.ts"]) + b"#EXT-X-ENDLIST\n")
        h.send_response(200)
        h.send_header("Content-Length", str(len(body)))
        h.end_headers()
        h.wfile.write(body)
    routes = {"/live.m3u8": live}
    for n in ("a10", "a11", "a12", "b0", "b1"):
        routes[f"/{n}.ts"] = (200, {}, n.encode() + b"|")
    base, srv, _ = _serve(routes)
    monkeypatch.setattr(streamfeed.threading.Event, "wait",
                        lambda self, t=None: self.is_set(), raising=False)
    try:
        out = _feed(base + "/live.m3u8")
    finally:
        srv.shutdown()
    assert out == b"a10|a11|a12|b0|b1|"


def test_a_one_connection_provider_never_sees_two_at_once(monkeypatch, tmp_path):
    """The aac retry starts a second read right after the first copy fails;
    the first connection must be gone by then."""
    active, worst = [0], [0]
    lock = threading.Lock()

    def slow(h, n):
        with lock:
            active[0] += 1
            worst[0] = max(worst[0], active[0])
        try:
            h.send_response(200)
            h.end_headers()
            h.wfile.write(b"\x00" * 4096)
            h.wfile.flush()
            end = time.time() + 6
            while time.time() < end:
                r, _, _ = select.select([h.connection], [], [], 0.01)
                if r and not h.connection.recv(1, 0x2):     # peek: EOF means closed
                    break
        except OSError:
            pass
        finally:
            with lock:
                active[0] -= 1
    base, srv, hits = _serve({"/live.ts": slow})
    monkeypatch.setenv("COUCHELEPHANT_CAPTURE_FFMPEG", SHIM)
    monkeypatch.setenv("REAL_FFMPEG", _real_ffmpeg())
    monkeypatch.setattr(recorder, "NO_DATA_SECONDS", 3)
    monkeypatch.setattr(recorder, "PLAYLIST_FIRST_DATA_SECONDS", 3)
    monkeypatch.setattr(recorder, "PLAYLIST_QUIET_SECONDS", 3)
    try:
        with db.tx() as c:
            pid = c.execute("INSERT INTO playlists (name, location, enabled) "
                            "VALUES ('Mine', ?, 1)", (base + "/l.m3u",)).lastrowid
        box = {"id": 1, "kind": "m3u", "address": f"playlist:{pid}"}
        cap = recorder.Capture(lambda: [], str(tmp_path / "f.ts"), 1)
        def halt_after_the_retry():
            # Not a fixed time: a busy CI runner can take longer than 1.5 s
            # to get to the retry.
            end = time.time() + 15
            while hits["/live.ts"] < 2 and time.time() < end:
                time.sleep(0.05)
            time.sleep(0.5)
            cap._halt.set()
        threading.Thread(target=halt_after_the_retry, daemon=True).start()
        cap._stream_ffmpeg(box, base + "/live.ts")
        assert hits["/live.ts"] >= 2          # the copy, then the aac retry
        assert worst[0] == 1
    finally:
        srv.shutdown()


def test_the_snapshot_file_is_removed_when_stripping_fails(monkeypatch, synced):
    def boom(path):
        raise RuntimeError("no")
    monkeypatch.setattr(backups, "_strip_secrets", boom)
    with pytest.raises(RuntimeError):
        backups._consistent_copy(backups._db_paths()["couchelephant.db"], strip=True)
    base = backups._db_paths()["couchelephant.db"]
    assert not os.path.exists(base + f".snap{os.getpid()}")
