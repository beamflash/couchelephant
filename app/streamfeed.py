"""Reads a playlist stream over http(s) and hands the bytes on, so the
address and any login never sit on ffmpeg's command line (other users of the
machine can read that). ffmpeg gets the bytes on its stdin.

A plain stream is passed through as it comes. An HLS playlist is followed
here: the best variant, then each new segment, in order."""
import contextlib
import logging
import re
import socket
import threading
from urllib.parse import urljoin, urlsplit

import httpx

from . import playlist
from .guides import xmltv

MAX_REDIRECTS = 3
MAX_PLAYLIST = 2 * 1024 * 1024
CHUNK = 64 * 1024
_ATTR = re.compile(r'([A-Z0-9\-]+)=("[^"]*"|[^,]*)')


@contextlib.contextmanager
def quiet_http():
    """httpx logs every request's whole address at INFO, and a playlist's
    address is a secret. This thread's records are dropped while inside; the
    loggers are shared with Plex and the tuners, so nobody else's are."""
    quiet = xmltv._QuietHere()
    for n in xmltv._HTTP_LOGGERS:
        logging.getLogger(n).addFilter(quiet)
    try:
        yield
    finally:
        for n in xmltv._HTTP_LOGGERS:
            logging.getLogger(n).removeFilter(quiet)


class Unsupported(Exception):
    """A stream this reader cannot follow (an encrypted HLS stream)."""


def _web(url: str) -> bool:
    return urlsplit(url).scheme.lower() in ("http", "https")


def _attrs(line: str) -> dict:
    return {k: v.strip('"') for k, v in _ATTR.findall(line.split(":", 1)[1])}


class Feeder:
    def __init__(self, url, user_agent, headers, location, stop: threading.Event,
                 read_timeout=15):
        self.url, self.ua, self.headers = url, user_agent, headers
        self.location, self.stop = location, stop
        self.timeout = httpx.Timeout(10, read=read_timeout)
        self._cl = None
        self._sock = None

    def close(self):
        """From another thread: cuts the connection, so run() ends now. A
        blocked read is only woken by shutting the socket down."""
        sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        cl = self._cl
        if cl is not None:
            try:
                cl.close()
            except Exception:
                pass

    def _headers_for(self, url) -> dict:
        h = {"User-Agent": self.ua}
        # Login headers go only to the host the playlist came from.
        if playlist.is_web(self.location) and playlist._same_host(self.location, url):
            h.update(self.headers)
        return h

    def _open(self, cl, url, stack):
        """An open response, after at most MAX_REDIRECTS redirects."""
        for _ in range(MAX_REDIRECTS + 1):
            if not _web(url):
                raise ValueError("not http")
            r = stack.enter_context(cl.stream("GET", url, headers=self._headers_for(url),
                                              follow_redirects=False))
            if r.is_redirect and r.headers.get("location"):
                url = urljoin(str(r.url), r.headers["location"])
                continue
            r.raise_for_status()
            ns = r.extensions.get("network_stream")
            self._sock = ns.get_extra_info("socket") if ns is not None else None
            # Closed while we were still connecting: close() found no socket.
            if self.stop.is_set():
                raise OSError("stopped")
            return r
        raise ValueError("too many redirects")

    def _text(self, cl, url) -> tuple[str, str]:
        """(the playlist's text, its address after redirects): links inside it
        are relative to where it really came from."""
        with contextlib.ExitStack() as stack:
            r = self._open(cl, url, stack)
            body = b""
            for chunk in r.iter_bytes(CHUNK):
                body += chunk
                if len(body) > MAX_PLAYLIST:
                    raise ValueError("playlist too large")
            final = str(r.url)
        return body.decode("utf-8", "replace"), final

    def run(self, sink):
        """Feed sink(bytes) until the stream ends, stop is set, or sink raises."""
        with httpx.Client(timeout=self.timeout, trust_env=False) as cl, \
                contextlib.ExitStack() as stack:
            self._cl = cl
            r = self._open(cl, self.url, stack)
            first = True
            chunks = r.iter_bytes(CHUNK)
            for chunk in chunks:
                if self.stop.is_set():
                    return
                if first:
                    first = False
                    if chunk.lstrip()[:7] == b"#EXTM3U":
                        body = chunk
                        for more in chunks:
                            body += more
                            if len(body) > MAX_PLAYLIST:
                                raise ValueError("playlist too large")
                        self._hls(cl, str(r.url), body.decode("utf-8", "replace"), sink)
                        return
                sink(chunk)

    # ---- HLS

    def _hls(self, cl, url, text, sink):
        for _ in range(3):
            if "#EXT-X-STREAM-INF" not in text:
                break
            best, best_bw, want = None, -1, False
            for line in text.splitlines():
                line = line.strip()
                if line.startswith("#EXT-X-STREAM-INF"):
                    try:
                        bw = int(_attrs(line).get("BANDWIDTH", "0"))
                    except ValueError:
                        bw = 0
                    want = True
                elif want and line and not line.startswith("#"):
                    if bw > best_bw:
                        best, best_bw = line, bw
                    want = False
            if not best:
                raise ValueError("no variant")
            url = urljoin(url, best)
            text, url = self._text(cl, url)
        last, init, first = -1, None, True
        while not self.stop.is_set():
            segs, seq, target, ended, mapuri = [], 0, 6.0, False, None
            pending = False
            for line in text.splitlines():
                line = line.strip()
                if line.startswith("#EXT-X-MEDIA-SEQUENCE:"):
                    seq = int(line.split(":", 1)[1] or 0)
                elif line.startswith("#EXT-X-TARGETDURATION:"):
                    target = float(line.split(":", 1)[1] or 6)
                elif line.startswith("#EXT-X-DISCONTINUITY"):
                    pass        # ffmpeg reads the break from the stream itself
                elif line.startswith("#EXT-X-ENDLIST"):
                    ended = True
                elif line.startswith("#EXT-X-KEY"):
                    if _attrs(line).get("METHOD", "NONE") != "NONE":
                        raise Unsupported("encrypted")
                elif line.startswith("#EXT-X-MAP"):
                    mapuri = _attrs(line).get("URI")
                elif line.startswith("#EXTINF"):
                    pending = True
                elif pending and line and not line.startswith("#"):
                    segs.append((seq, urljoin(url, line)))
                    seq += 1
                    pending = False
            if segs and segs[-1][0] < last:
                # The sequence went back: a new run, not a stall.
                last, first = -1, True
            if first and not ended:
                segs = segs[-3:]            # near the live edge
            if mapuri and mapuri != init and segs:
                init = mapuri
                self._copy(cl, urljoin(url, mapuri), sink)
            for n, seg in segs:
                if n <= last:
                    continue
                if self.stop.is_set():
                    return
                self._copy(cl, seg, sink)
                last = n
            first = False
            if ended:
                return
            if self.stop.wait(max(1.0, target / 2)):
                return
            text, url = self._text(cl, url)

    def _copy(self, cl, url, sink):
        with contextlib.ExitStack() as stack:
            r = self._open(cl, url, stack)
            for chunk in r.iter_bytes(CHUNK):
                if self.stop.is_set():
                    return
                sink(chunk)
