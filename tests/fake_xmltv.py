"""XMLTV files for tests: small ones, a huge generated one, and a local HTTP
server that hands them out plain or gzipped."""
import gzip
import http.server
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from xml.sax.saxutils import escape

HEAD = '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE tv SYSTEM "xmltv.dtd">\n<tv>\n'


def stamp(t, zone="+0000"):
    return datetime.fromtimestamp(t, UTC).strftime("%Y%m%d%H%M%S ") + zone


def channel(cid, name, icon=None, extra=()):
    ident = f' id="{cid}"' if cid is not None else ""
    names = "".join(f"<display-name>{escape(n)}</display-name>" for n in [name, *extra])
    pic = f'<icon src="{icon}"/>' if icon else ""
    return f"<channel{ident}>{names}{pic}</channel>\n"


def programme(cid, start, stop, title, sub=None, dd=None, zone="+0000", desc=None,
              cats=()):
    nums = f'<episode-num system="dd_progid">{dd}</episode-num>' if dd else ""
    s = f"<sub-title>{escape(sub)}</sub-title>" if sub else ""
    d = f"<desc>{escape(desc)}</desc>" if desc else ""
    c = "".join(f"<category>{x}</category>" for x in cats)
    return (f'<programme start="{stamp(start, zone)}" stop="{stamp(stop, zone)}" '
            f'channel="{cid}"><title>{escape(title)}</title>{s}{d}{c}{nums}</programme>\n')


def write(path, body, gz=False, name_hint=None):
    data = (HEAD + body + "</tv>\n").encode()
    if gz:
        data = gzip.compress(data)
    with open(path, "wb") as f:
        f.write(data)
    return path


def write_huge(path, megabytes=300, now=0, channels=50):
    """A file of about `megabytes`, streamed out so the generator is flat too."""
    target = megabytes * 1024 * 1024
    written = 0
    with open(path, "w", encoding="utf-8") as f:
        f.write(HEAD)
        for i in range(channels):
            f.write(channel(f"c{i}.test", f"Channel {i}"))
        n = 0
        pad = "x" * 400
        while written < target:
            cid = f"c{n % channels}.test"
            start = now + (n // channels) * 1800
            row = programme(cid, start, start + 1800, f"Show {n}", sub=f"Ep {n}",
                            desc=pad)
            f.write(row)
            written += len(row)
            n += 1
        f.write("</tv>\n")
    return n


@contextmanager
def serve(files: dict, status=None):
    """files maps a URL path to bytes. `status` forces one reply code."""
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if status:
                self.send_response(status)
                self.end_headers()
                return
            body = files.get(self.path)
            if body is None:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{srv.server_port}"
    finally:
        srv.shutdown()
        srv.server_close()
