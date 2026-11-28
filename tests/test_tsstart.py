"""Where a tuner's stream can start being converted (app/tsstart.py)."""
import os
import shutil
import subprocess
import time

import pytest

from app import recorder, tsstart


def _tools():
    ff, fp = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ff or not fp:
        pytest.skip("no real ffmpeg here")
    return ff, fp


def _make(tmp_path, name, video="mpeg2video", audio="ac3", size="1280x720", rate="60000/1001",
          gop=30, seconds=6, extra=()):
    """A transport stream as a station sends it, cut where a tuner would start
    it: in the middle of a group of pictures."""
    ff, _ = _tools()
    path = tmp_path / f"{name}.ts"
    args = [ff, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size={size}:rate={rate}"]
    if audio:
        args += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
                 "-filter_complex", "[1:a]pan=5.1|FL=c0|FR=c0|FC=c0|LFE=c0|BL=c0|BR=c0[a]",
                 "-map", "0:v", "-map", "[a]", "-c:a", audio]
    args += ["-t", str(seconds), "-c:v", video, "-g", str(gop), *extra,
             "-f", "mpegts", str(path)]
    subprocess.run(args, check=True)
    data = path.read_bytes()
    # Cut a third of the way in, on a packet boundary: mid-group, as a tuner.
    cut = (len(data) // 3) // 188 * 188
    path.write_bytes(data[cut:])
    return path


def _scan(data: bytes, chunk=65536):
    s = tsstart.Scanner()
    for i in range(0, len(data), chunk):
        h = s.feed(data[i:i + chunk])
        if h:
            return h
    return s.found


def test_a_stream_cut_mid_group_starts_on_its_next_sequence_header(tmp_path):
    ff, _ = _tools()
    src = _make(tmp_path, "mid")
    data = src.read_bytes()
    head = _scan(data)
    assert head and head.video == "mpeg2" and head.height == 720 and head.progressive is True
    assert head.audio == "ac3" and head.has_audio and head.audio_at > head.offset
    assert head.offset % 188 == 0 and len(head.psi) == 2 * 188
    # From the start it found, every picture decodes; from the tuner's first
    # byte the decoder has to throw pictures away.
    fed = tmp_path / "fed.ts"
    fed.write_bytes(head.psi + data[head.offset:])
    errors = subprocess.run([ff, "-v", "error", "-i", str(fed), "-map", "0:v", "-f", "null", "-"],
                            capture_output=True, text=True).stderr
    assert errors.strip() == ""


def test_it_reads_the_same_whatever_size_the_pieces_arrive_in(tmp_path):
    data = _make(tmp_path, "pieces").read_bytes()
    want = _scan(data, 1 << 20)
    for chunk in (188, 1000, 7, 65536):
        got = _scan(data, chunk)
        assert (got.offset, got.audio_at, got.height) == (want.offset, want.audio_at, want.height)


def test_interlaced_1080_is_said_from_the_sequence_header(tmp_path):
    head = _scan(_make(tmp_path, "i1080", size="1920x1080", rate="30000/1001",
                       extra=("-flags", "+ilme+ildct")).read_bytes())
    assert head.height == 1080 and recorder.head_interlaced(head) is True
    p720 = _scan(_make(tmp_path, "p720").read_bytes())
    assert recorder.head_interlaced(p720) is False


def test_h264_starts_on_a_parameter_set(tmp_path):
    head = _scan(_make(tmp_path, "avc", video="libx264", audio="aac").read_bytes())
    assert head and head.video == "h264" and head.audio == "aac"
    assert recorder.head_interlaced(head) is None      # ffprobe decides, as before


def test_a_stream_with_no_sound_starts_without_waiting_for_any(tmp_path):
    head = _scan(_make(tmp_path, "mute", audio=None).read_bytes())
    assert head and not head.has_audio and head.audio_at is None


def test_bytes_that_are_not_a_transport_stream_give_no_start():
    s = tsstart.Scanner()
    assert s.feed(os.urandom(500_000)) is None and s.found is None


def test_a_damaged_byte_loses_the_rhythm_and_finds_it_again(tmp_path):
    data = bytearray(_make(tmp_path, "damaged").read_bytes())
    data[188 * 3] = 0x00                  # one sync byte gone, early on
    head = _scan(bytes(data))
    assert head and head.offset % 188 == 0


def _feed_live(src: bytes, path, seconds_per_mb=0.4):
    """Writes a capture into `path` at about broadcast speed, as Capture does."""
    done = [False]

    def run():
        with open(path, "ab", buffering=0) as f:
            for i in range(0, len(src), 65536):
                f.write(src[i:i + 65536])
                time.sleep(65536 / 1_000_000 * seconds_per_mb)
        done[0] = True
    import threading
    threading.Thread(target=run, daemon=True).start()
    return lambda: not done[0]


def test_a_channel_change_opens_with_one_second_segments_that_play(tmp_path, monkeypatch):
    """The real converter, fed as the tuner feeds it: it starts on the first
    sequence, takes the quick look, and its first segments are a second long
    with picture and both sound tracks in each."""
    ff, fp = _tools()
    monkeypatch.setattr(recorder, "FFMPEG", ff)
    monkeypatch.setattr(recorder, "FFPROBE", fp)
    monkeypatch.setattr(recorder, "encoder", lambda: "software")
    data = _make(tmp_path, "live", seconds=24).read_bytes()
    path = tmp_path / "broadcast.ts"
    path.write_bytes(b"")
    growing = _feed_live(data, path)
    c = recorder.Converter(str(path), str(tmp_path / "view"), growing)
    c.start()
    c._thread.join(120)
    assert c.returncode == 0 and c.start_at > 0 and c.prefix
    text = (tmp_path / "view" / "index.m3u8").read_text()
    lengths = [float(x.split(":")[1].rstrip(",")) for x in text.splitlines()
               if x.startswith("#EXTINF")]
    assert len(lengths) >= 6
    assert all(0.9 < x < 1.2 for x in lengths[:recorder.QUICK_SEGMENTS])
    # Then four seconds each to the end (the last one is what was left),
    # never cut short by a keyframe the encoder chose.
    assert all(3.8 < x < 4.2 for x in lengths[recorder.QUICK_SEGMENTS:-1]), lengths
    out = subprocess.run([fp, "-v", "error", "-show_entries", "stream=codec_name,channels",
                          "-of", "csv=p=0", str(tmp_path / "view" / "seg00000.ts")],
                         capture_output=True, text=True).stdout.split()
    assert {"h264", "ac3,6", "aac,2"} <= {x.strip(",") for x in out}
    log = (tmp_path / "view" / "ffmpeg.log").read_text()
    assert "Invalid frame dimensions" not in log


def test_a_quick_start_reads_past_the_first_sound(tmp_path, monkeypatch):
    """ffmpeg is told to read at least to the first sound frame: shorter
    looks failed on real stations with "sample rate not set"."""
    seen = []
    real = recorder.convert_args

    def spy(*a, **kw):
        seen.append(kw.get("quick_probe"))
        return real(*a, **kw)

    monkeypatch.setattr(recorder, "convert_args", spy)
    monkeypatch.setattr(recorder, "encoder", lambda: "software")
    data = _make(tmp_path, "probe").read_bytes()
    head = _scan(data)
    path = tmp_path / "b.ts"
    path.write_bytes(data)
    c = recorder.Converter(str(path), str(tmp_path / "v"), lambda: False)
    c.start()
    c._thread.join(60)
    assert seen and seen[0] >= max(recorder.QUICK_PROBE_BYTES, head.audio_at - head.offset)
    # Told not to (it failed once on this recording): ffmpeg's own full look.
    seen.clear()
    c = recorder.Converter(str(path), str(tmp_path / "v2"), lambda: False, quick=False)
    c.start()
    c._thread.join(60)
    assert seen == [0]


def test_a_stream_with_no_start_to_find_is_converted_from_its_first_byte(tmp_path, monkeypatch):
    seen = []
    real = recorder.convert_args

    def spy(*a, **kw):
        seen.append(kw.get("quick_probe"))
        return real(*a, **kw)

    monkeypatch.setattr(recorder, "convert_args", spy)
    monkeypatch.setattr(recorder, "encoder", lambda: "software")
    path = tmp_path / "junk.ts"
    path.write_bytes(os.urandom(300_000))
    c = recorder.Converter(str(path), str(tmp_path / "v"), lambda: False)
    c.start()
    c._thread.join(60)
    assert c.start_at == 0 and c.prefix == b"" and seen == [0]


def test_the_live_playlist_promises_the_longest_segment_from_the_start(tuner):
    """ffmpeg's target duration starts at 1 with one-second segments and grows;
    a player keeps the first one it read."""
    from fastapi.testclient import TestClient

    from app.web import app
    uid = "cd" * 16
    os.makedirs(recorder.view_dir(uid), exist_ok=True)
    with open(recorder.playlist_path(uid), "w") as f:
        f.write("#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1.0,\nseg00000.ts\n")
    text = TestClient(app).get(f"/hls/{uid}/index.m3u8").text
    assert f"#EXT-X-TARGETDURATION:{recorder.SEGMENT_SECONDS}" in text
    with open(recorder.playlist_path(uid), "w") as f:
        f.write("#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:5.5,\nseg00000.ts\n")
    assert "#EXT-X-TARGETDURATION:6" in TestClient(app).get(f"/hls/{uid}/index.m3u8").text


def test_an_unknown_stream_before_the_sound_takes_ffmpegs_full_look():
    """A private stream the reader cannot name may be what ffmpeg calls the
    first sound track: no quick look, no surround decision from the table."""
    def pmt(streams):
        body = bytes([0xE1, 0x00, 0xF0, 0x00])          # PCR pid, no program info
        for kind, pid in streams:
            body += bytes([kind, 0xE0 | pid >> 8, pid & 0xFF, 0xF0, 0x00])
        length = 5 + len(body) + 4
        sec = bytes([0x02, 0xB0 | length >> 8, length & 0xFF, 0, 1, 0xC1, 0, 0]) + body + b"\0" * 4
        return b"\x00" + sec
    known = tsstart._pmt_streams(pmt([(0x02, 0x31), (0x81, 0x34)]))
    assert known == (0x31, "mpeg2", "ac3", 0x34, False)
    unknown = tsstart._pmt_streams(pmt([(0x02, 0x31), (0x06, 0x33), (0x81, 0x34)]))
    assert unknown == (0x31, "mpeg2", "", None, True)
