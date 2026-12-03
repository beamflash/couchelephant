"""Timeline map between CouchElephant's copy and Plex's final file.

Release 2 detects byte-identical files (`same_bytes`) and builds an identity
map. Release 3 adds sound fingerprinting, anchor matching, segment building,
and PCM offset refinement here.
"""
import json
import os
import subprocess
from dataclasses import dataclass

import numpy as np

from .. import paths

Segment = tuple[float, float, float]  # (final_start, final_end, copy_start)
Anchor = tuple[float, float, float]   # (final_s, copy_s, bit_error_rate)

STEP = (4096.0 / 3.0) / 11025.0
WINDOW = 64
HOP = 32
MAX_BER = 0.30
MIN_MARGIN = 0.10
OFFSET_JOIN = 0.25
_EXCL_RADIUS = 4

_MIB = 1024 * 1024
_POP16 = np.array([bin(i).count("1") for i in range(65536)], dtype=np.uint8)


@dataclass
class AudioMap:
    """Kept segments relating the copy timeline to Plex's final file."""

    segments: list[Segment]
    trusted: bool
    reason: str = ""

    def __post_init__(self) -> None:
        self.segments = [(float(fs), float(fe), float(cs)) for fs, fe, cs in self.segments]
        self.trusted = bool(self.trusted)
        self.reason = str(self.reason or "")

    def to_json(self) -> str:
        return json.dumps({
            "segments": [list(s) for s in self.segments],
            "trusted": self.trusted,
            "reason": self.reason,
        })

    @classmethod
    def from_json(cls, text: str) -> "AudioMap":
        data = json.loads(text)
        segs = [(float(s[0]), float(s[1]), float(s[2])) for s in data.get("segments") or []]
        return cls(segs, bool(data.get("trusted", False)), str(data.get("reason") or ""))

    def forward(self, copy_s: float) -> tuple[float, bool]:
        """Map a copy timestamp to `(final_s, fell_in_removed)`.
        If it fell in a removed stretch, jump to the start of the next kept segment."""
        t = float(copy_s)
        if not self.segments:
            return max(0.0, t), False
        for fs, fe, cs in self.segments:
            ce = cs + (fe - fs)
            if t < cs:
                return fs, True
            if t <= ce:
                return fs + (t - cs), False
        return self.segments[-1][1], True

    def back(self, final_s: float) -> float:
        """Map a final-file timestamp back to the copy timeline."""
        t = float(final_s)
        if not self.segments:
            return max(0.0, t)
        for fs, fe, cs in self.segments:
            if t < fs:
                return cs
            if t <= fe:
                return cs + (t - fs)
        fs, fe, cs = self.segments[-1]
        return cs + (fe - fs)


def from_json(text: str) -> AudioMap:
    """Deserialize an AudioMap from JSON text."""
    return AudioMap.from_json(text)


def identity(seconds: float) -> AudioMap:
    """An exact 1:1 map for a copy and final file with identical contents."""
    dur = max(0.0, float(seconds))
    segs = [(0.0, dur, 0.0)] if dur > 0 else []
    return AudioMap(segs, True)


def same_bytes(copy_path: str, final_path: str) -> bool:
    """True when both files exist, are non-empty, and match in size and first/last MiB."""
    try:
        size = os.path.getsize(copy_path)
        if size <= 0 or size != os.path.getsize(final_path):
            return False
        head_n = min(size, _MIB)
        with open(copy_path, "rb") as fc, open(final_path, "rb") as ff:
            if fc.read(head_n) != ff.read(head_n):
                return False
            if size > _MIB:
                fc.seek(size - _MIB)
                ff.seek(size - _MIB)
                if fc.read(_MIB) != ff.read(_MIB):
                    return False
        return True
    except OSError:
        return False


def _low_priority() -> None:
    try:
        os.nice(19)
    except OSError:
        pass


def _audio_streams(path: str) -> list[dict]:
    try:
        r = subprocess.run(
            [paths.tool("ffprobe"), "-v", "error", "-select_streams", "a",
             "-show_entries", "stream=index,codec_name:stream_tags=language",
             "-of", "json", path],
            capture_output=True, text=True, check=True,
        )
        return json.loads(r.stdout or "{}").get("streams") or []
    except (OSError, subprocess.SubprocessError, ValueError):
        return []


def pick_streams(copy_path: str, final_path: str) -> tuple[int, int]:
    """Pick `(copy_audio_idx, final_audio_idx)` matching language and codec."""
    copy_streams = _audio_streams(copy_path)
    final_streams = _audio_streams(final_path)
    if not copy_streams or not final_streams:
        return 0, 0
    copy_lang = ((copy_streams[0].get("tags") or {}).get("language") or "").strip().lower()
    copy_codec = (copy_streams[0].get("codec_name") or "").strip().lower()
    if copy_lang and copy_lang != "und":
        for i, s in enumerate(final_streams):
            lang = ((s.get("tags") or {}).get("language") or "").strip().lower()
            codec = (s.get("codec_name") or "").strip().lower()
            if lang == copy_lang and codec == copy_codec:
                return 0, i
        for i, s in enumerate(final_streams):
            lang = ((s.get("tags") or {}).get("language") or "").strip().lower()
            if lang == copy_lang:
                return 0, i
    return 0, 0


def fingerprint(path: str, stream: int = 0) -> np.ndarray:
    """Decode audio stream `stream` to 11025 Hz mono s16le in memory and run fpcalc."""
    kw = {"preexec_fn": _low_priority} if os.name == "posix" else {}
    ff = subprocess.Popen(
        [paths.tool("ffmpeg"), "-v", "error", "-vn", "-i", path,
         "-map", f"0:a:{int(stream)}", "-ac", "1", "-ar", "11025", "-f", "s16le", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw,
    )
    fp = None
    try:
        fp = subprocess.Popen(
            [paths.tool("fpcalc"), "-raw", "-length", "0", "-format", "s16le",
             "-rate", "11025", "-channels", "1", "-"],
            stdin=ff.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw,
        )
    finally:
        if ff.stdout is not None:
            ff.stdout.close()
    try:
        out, fp_err = fp.communicate()
        ff_err = ff.stderr.read() if ff.stderr is not None else b""
        ff_rc = ff.wait()
    finally:
        if ff.stderr is not None:
            ff.stderr.close()
    if ff_rc != 0:
        raise RuntimeError(f"ffmpeg failed ({ff_rc}): {ff_err.decode(errors='replace').strip()}")
    if fp.returncode != 0:
        raise RuntimeError(f"fpcalc failed ({fp.returncode}): {fp_err.decode(errors='replace').strip()}")
    for line in out.decode("utf-8", errors="replace").splitlines():
        if line.startswith("FINGERPRINT="):
            raw = line.split("=", 1)[1].strip()
            if not raw:
                return np.zeros(0, dtype=np.uint32)
            return np.array([int(x) & 0xFFFFFFFF for x in raw.split(",") if x], dtype=np.uint32)
    return np.zeros(0, dtype=np.uint32)


def anchors(final_fp: np.ndarray, copy_fp: np.ndarray) -> list[Anchor]:
    """Match 64-frame windows every 32 frames from `final_fp` into `copy_fp`."""
    ffp = np.asarray(final_fp, dtype=np.uint32)
    cfp = np.asarray(copy_fp, dtype=np.uint32)
    if len(ffp) < WINDOW or len(cfp) < WINDOW:
        return []
    windows = (
        np.lib.stride_tricks.sliding_window_view(cfp, WINDOW)
        .view(np.uint16)
        .reshape(-1, WINDOW * 2)
    )
    bits_per_win = float(WINDOW * 32)
    min_off = 0
    out: list[Anchor] = []
    for j in range(0, len(ffp) - WINDOW + 1, HOP):
        sub = windows[min_off:]
        if len(sub) == 0:
            break
        w = ffp[j:j + WINDOW].view(np.uint16)
        counts = _POP16[np.bitwise_xor(sub, w)].sum(axis=1)
        bi = int(np.argmin(counts))
        lo = max(0, bi - _EXCL_RADIUS)
        hi = min(len(counts), bi + _EXCL_RADIUS + 1)
        if lo == 0 and hi >= len(counts):
            continue
        sb_cnt = WINDOW * 32
        if lo > 0:
            sb_cnt = min(sb_cnt, int(counts[:lo].min()))
        if hi < len(counts):
            sb_cnt = min(sb_cnt, int(counts[hi:].min()))
        best_ber = int(counts[bi]) / bits_per_win
        sb_ber = sb_cnt / bits_per_win
        if best_ber < MAX_BER and (sb_ber - best_ber) >= MIN_MARGIN:
            copy_idx = min_off + bi
            out.append((j * STEP, copy_idx * STEP, best_ber))
            min_off = copy_idx
    return out


def segments_from(anchor_list: list[Anchor]) -> list[Segment]:
    """Group anchors into segments; offsets within 0.25 s join and downward jumps drop."""
    if not anchor_list:
        return []
    groups: list[list[Anchor]] = []
    cur_offsets: list[float] = []
    for anc in anchor_list:
        fs, cs, _ = anc
        off = cs - fs
        if not groups:
            groups.append([anc])
            cur_offsets = [off]
            continue
        ref = float(np.median(cur_offsets))
        if off < ref - OFFSET_JOIN:
            continue
        if off - ref <= OFFSET_JOIN:
            groups[-1].append(anc)
            cur_offsets.append(off)
        else:
            groups.append([anc])
            cur_offsets = [off]

    win_s = WINDOW * STEP
    segs: list[Segment] = []
    for grp in groups:
        off = float(np.median([cs - fs for fs, cs, _ in grp]))
        fs = grp[0][0]
        fe = grp[-1][0] + win_s
        segs.append((fs, fe, max(0.0, fs + off)))

    for i in range(len(segs) - 1):
        fs1, fe1, cs1 = segs[i]
        fs2, fe2, cs2 = segs[i + 1]
        if fe1 > fs2:
            mid = 0.5 * (fe1 + fs2)
            segs[i] = (fs1, mid, cs1)
            segs[i + 1] = (mid, fe2, max(0.0, cs2 + (mid - fs2)))
    return segs
