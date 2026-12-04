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
_PREFIX_BLOCK = 65536
_MAX_PREFIX_TAIL = 32 * 1024 * 1024
_REFINE_RATE = 8000
_SLICE_SECONDS = 20.0
_OFFSET_PAD_SECONDS = 1.0
_CUT_PAD_SECONDS = 8.0
_SILENT_STD = 20.0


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


def same_prefix(copy_path: str, final_path: str) -> bool:
    """True when `copy_path` matches the prefix of a slightly longer `final_path`
    at the first, middle, and last 64 KiB blocks."""
    try:
        copy_size = os.path.getsize(copy_path)
        final_size = os.path.getsize(final_path)
        max_tail = max(_MAX_PREFIX_TAIL, int(copy_size * 0.15))
        if (copy_size < _PREFIX_BLOCK or final_size < copy_size
                or (final_size - copy_size) > max_tail):
            return False
        offsets = (0, (copy_size - _PREFIX_BLOCK) // 2, copy_size - _PREFIX_BLOCK)
        with open(copy_path, "rb") as fc, open(final_path, "rb") as ff:
            for off in offsets:
                fc.seek(off)
                ff.seek(off)
                a = fc.read(_PREFIX_BLOCK)
                b = ff.read(_PREFIX_BLOCK)
                if len(a) != _PREFIX_BLOCK or a != b:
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
        .view(np.uint64)
        .reshape(-1, WINDOW // 2)
    )
    bits_per_win = float(WINDOW * 32)
    min_off = 0
    out: list[Anchor] = []
    for j in range(0, len(ffp) - WINDOW + 1, HOP):
        sub = windows[min_off:]
        if len(sub) == 0:
            break
        w = ffp[j:j + WINDOW].view(np.uint64)
        counts = np.bitwise_count(np.bitwise_xor(sub, w)).sum(axis=1)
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


def _duration(path: str) -> float:
    try:
        r = subprocess.run(
            [paths.tool("ffprobe"), "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", path],
            capture_output=True, text=True, check=True,
        )
        return max(0.0, float((r.stdout or "").strip().splitlines()[0]))
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return 0.0


def _decode_pcm_8k(path: str, stream: int, start_s: float, dur_s: float) -> np.ndarray:
    """Decode `dur_s` seconds at `start_s` as 8 kHz mono float64 samples."""
    if dur_s <= 0:
        return np.zeros(0, dtype=np.float64)
    pad_head = 0
    if start_s < 0:
        pad_head = int(round(-start_s * _REFINE_RATE))
        dur_s = dur_s + start_s
        start_s = 0.0
    if dur_s <= 0:
        return np.zeros(0, dtype=np.float64)
    kw = {"preexec_fn": _low_priority} if os.name == "posix" else {}
    r = subprocess.run(
        [paths.tool("ffmpeg"), "-v", "error", "-ss", f"{start_s:.6f}", "-t", f"{dur_s:.6f}",
         "-i", path, "-vn", "-map", f"0:a:{int(stream)}", "-ac", "1",
         "-ar", str(_REFINE_RATE), "-f", "s16le", "-"],
        capture_output=True, check=True, **kw,
    )
    samples = np.frombuffer(r.stdout, dtype="<i2").astype(np.float64)
    if pad_head > 0:
        samples = np.concatenate((np.zeros(pad_head, dtype=np.float64), samples))
    return samples


def _ncc_search(tmpl: np.ndarray, buf: np.ndarray) -> tuple[int, float]:
    """Return `(best_index, peak_ncc)` of `tmpl` inside `buf` using FFT correlation."""
    m, n = len(tmpl), len(buf)
    if m < 16 or n < m or float(np.std(tmpl)) < _SILENT_STD:
        return 0, 0.0
    t = tmpl - tmpl.mean()
    t_norm = float(np.linalg.norm(t))
    if t_norm <= 1e-6:
        return 0, 0.0
    fft_n = 1 << (n + m - 1).bit_length()
    raw = np.fft.irfft(np.fft.rfft(buf, n=fft_n) * np.conj(np.fft.rfft(t, n=fft_n)), n=fft_n)
    raw = raw[:n - m + 1]
    cs1 = np.concatenate(([0.0], np.cumsum(buf)))
    cs2 = np.concatenate(([0.0], np.cumsum(buf * buf)))
    win_sum = cs1[m:] - cs1[:-m]
    win_sq = cs2[m:] - cs2[:-m]
    win_var = np.maximum(win_sq - (win_sum * win_sum) / m, 0.0)
    denom = t_norm * np.sqrt(win_var)
    ncc = np.where((win_var > m * 100.0) & (denom > 1e-6), raw / denom, 0.0)
    best = int(np.argmax(ncc))
    return best, float(ncc[best])


def _pair_ncc_series(a: np.ndarray, b: np.ndarray, win: int) -> np.ndarray:
    """Rolling Pearson correlation of aligned equal-length arrays `a` and `b`."""
    length = min(len(a), len(b))
    if length < win or win < 8:
        return np.zeros(0, dtype=np.float64)
    a, b = a[:length], b[:length]
    ca = np.concatenate(([0.0], np.cumsum(a)))
    cb = np.concatenate(([0.0], np.cumsum(b)))
    ca2 = np.concatenate(([0.0], np.cumsum(a * a)))
    cb2 = np.concatenate(([0.0], np.cumsum(b * b)))
    cab = np.concatenate(([0.0], np.cumsum(a * b)))
    sa = ca[win:] - ca[:-win]
    sb = cb[win:] - cb[:-win]
    va = np.maximum((ca2[win:] - ca2[:-win]) - (sa * sa) / win, 0.0)
    vb = np.maximum((cb2[win:] - cb2[:-win]) - (sb * sb) / win, 0.0)
    cov = (cab[win:] - cab[:-win]) - (sa * sb) / win
    denom = np.sqrt(va * vb)
    floor = win * 100.0
    out = np.zeros_like(cov)
    mask = (va > floor) & (vb > floor) & (denom > 1e-6)
    np.divide(cov, denom, out=out, where=mask)
    return out


def _pair_agree_series(a: np.ndarray, b: np.ndarray, win: int) -> np.ndarray:
    """Rolling agreement of aligned arrays `a` and `b`, scoring matching silence too."""
    length = min(len(a), len(b))
    if length < win or win < 8:
        return np.zeros(0, dtype=np.float64)
    a, b = a[:length], b[:length]
    ca = np.concatenate(([0.0], np.cumsum(a)))
    cb = np.concatenate(([0.0], np.cumsum(b)))
    ca2 = np.concatenate(([0.0], np.cumsum(a * a)))
    cb2 = np.concatenate(([0.0], np.cumsum(b * b)))
    cab = np.concatenate(([0.0], np.cumsum(a * b)))
    sa = ca[win:] - ca[:-win]
    sb = cb[win:] - cb[:-win]
    va = np.maximum((ca2[win:] - ca2[:-win]) - (sa * sa) / win, 0.0)
    vb = np.maximum((cb2[win:] - cb2[:-win]) - (sb * sb) / win, 0.0)
    cov = (cab[win:] - cab[:-win]) - (sa * sb) / win
    denom = np.sqrt(va * vb)
    floor = win * 100.0
    out = np.zeros_like(cov)
    both_loud = (va > floor) & (vb > floor) & (denom > 1e-6)
    np.divide(cov, denom, out=out, where=both_loud)
    out[(va <= floor) & (vb <= floor)] = 0.5
    out[((va <= floor) & (vb > floor * 4)) | ((vb <= floor) & (va > floor * 4))] = -0.5
    return out


def _refine_segment_offset(
    fs: float, fe: float, off0: float,
    copy_path: str, final_path: str, copy_stream: int, final_stream: int,
) -> float:
    """Find the exact sample-level `copy - final` offset using a non-silent slice."""
    seg_len = max(0.0, fe - fs)
    # Keep a margin from segment edges so both positive and negative lags fit in `buf`.
    edge_margin = min(1.5, 0.15 * seg_len)
    inner_fs = fs + edge_margin
    inner_fe = max(inner_fs + 1.0, fe - edge_margin)
    inner_len = max(0.0, inner_fe - inner_fs)
    slice_len = min(_SLICE_SECONDS, max(2.0, inner_len))
    slack = max(0.0, inner_len - slice_len)
    best_t, best_tmpl, best_std = inner_fs, np.zeros(0, dtype=np.float64), -1.0
    for frac in (0.5, 0.15, 0.85):
        t_f = inner_fs + frac * slack
        tmpl = _decode_pcm_8k(final_path, final_stream, t_f, slice_len)
        std = float(np.std(tmpl)) if len(tmpl) else 0.0
        if std > best_std:
            best_t, best_tmpl, best_std = t_f, tmpl, std
        if std >= _SILENT_STD * 3:
            break
    if best_std < _SILENT_STD or len(best_tmpl) < 16:
        return off0
    c_start = best_t + off0 - _OFFSET_PAD_SECONDS
    c_end = best_t + off0 + slice_len + _OFFSET_PAD_SECONDS
    buf = _decode_pcm_8k(copy_path, copy_stream, c_start, c_end - c_start)
    k_best, peak = _ncc_search(best_tmpl, buf)
    if peak < 0.30:
        return off0
    return (c_start + k_best / _REFINE_RATE) - best_t


def _refine_cut_point(
    left: Segment, right: Segment, off_left: float, off_right: float,
    copy_path: str, final_path: str, copy_stream: int, final_stream: int, final_dur: float,
) -> tuple[float, float]:
    """Return `(left_end, right_start)` around a cut using 1-second PCM slices."""
    win_lo = max(left[0], min(left[1], right[0]) - _CUT_PAD_SECONDS)
    win_hi = min(right[1], max(left[1], right[0]) + _CUT_PAD_SECONDS)
    if final_dur > 0:
        win_hi = min(win_hi, final_dur)
    dur = win_hi - win_lo
    if dur < 2.5:
        mid = 0.5 * (left[1] + right[0])
        return mid, mid

    f_buf = _decode_pcm_8k(final_path, final_stream, win_lo, dur)
    c_left = _decode_pcm_8k(copy_path, copy_stream, win_lo + off_left, dur)
    c_right = _decode_pcm_8k(copy_path, copy_stream, win_lo + off_right, dur)
    length = min(len(f_buf), len(c_left), len(c_right))
    win = min(_REFINE_RATE, length // 3)
    if length < 2 * win + 8 or win < 400:
        mid = 0.5 * (left[1] + right[0])
        return mid, mid
    f_buf, c_left, c_right = f_buf[:length], c_left[:length], c_right[:length]

    ag_l = _pair_agree_series(f_buf, c_left, win)
    ag_r = _pair_agree_series(f_buf, c_right, win)
    sl = ag_l[:length - 2 * win + 1]
    sr = ag_r[win:length - win + 1]
    score = sl + sr
    s_max = float(score.max())
    idx = int(round(float(np.mean(np.where(score >= s_max - 0.005)[0]))))

    if sl[idx] >= 0.25 and sr[idx] >= 0.25:
        cut_t = win_lo + (win + idx) / _REFINE_RATE
        return cut_t, cut_t

    # Possible unmatched stretch between left and right: find both edges with 0.5 s slices.
    mid_w = min(_REFINE_RATE // 2, win)
    sl_m = _pair_ncc_series(f_buf, c_left, mid_w)
    sr_m = _pair_ncc_series(f_buf, c_right, mid_w)
    l_hits = np.where(sl_m >= 0.45)[0]
    r_hits = np.where(sr_m >= 0.45)[0]
    if len(l_hits) and len(r_hits):
        end_l = win_lo + (int(l_hits[-1]) + mid_w) / _REFINE_RATE
        start_r = win_lo + int(r_hits[0]) / _REFINE_RATE
        if start_r - end_l > 1.0:
            return end_l, start_r
        cut_t = 0.5 * (end_l + start_r)
        return cut_t, cut_t

    mid = 0.5 * (left[1] + right[0])
    return mid, mid


def _extend_edges(
    bounds: list[list[float]], offsets: list[float],
    copy_path: str, final_path: str, copy_stream: int, final_stream: int,
    final_dur: float, copy_dur: float,
) -> None:
    """Extend the start to 0.0 and the end to `final_dur` when audio matches up to the edges."""
    win = _REFINE_RATE // 4  # 0.25 s
    fs0, off0 = bounds[0][0], offsets[0]
    min_fs = 0.0 if off0 >= -0.05 else -off0
    if fs0 > min_fs + 0.01:
        hi = min(final_dur or fs0 + 1.0, fs0 + 1.0)
        f_buf = _decode_pcm_8k(final_path, final_stream, min_fs, hi - min_fs)
        c_buf = _decode_pcm_8k(copy_path, copy_stream, max(0.0, min_fs + off0), hi - min_fs)
        corr = _pair_ncc_series(f_buf, c_buf, win)
        if len(corr):
            hits = np.where(corr >= 0.30)[0]
            if len(hits):
                first_t = min_fs + int(hits[0]) / _REFINE_RATE
                bounds[0][0] = min_fs if first_t <= min_fs + 0.5 else first_t
    elif fs0 < min_fs:
        bounds[0][0] = min_fs

    fe_last, off_last = bounds[-1][1], offsets[-1]
    if final_dur > 0 and copy_dur > 0:
        max_fe = min(final_dur, copy_dur - off_last)
        if max_fe > fe_last:
            lo = max(bounds[-1][0], fe_last - 2.0)
            f_buf = _decode_pcm_8k(final_path, final_stream, lo, max_fe - lo)
            c_buf = _decode_pcm_8k(copy_path, copy_stream, max(0.0, lo + off_last), max_fe - lo)
            corr = _pair_ncc_series(f_buf, c_buf, win)
            if len(corr):
                hits = np.where(corr >= 0.30)[0]
                if len(hits):
                    last_t = lo + (int(hits[-1]) + win) / _REFINE_RATE
                    bounds[-1][1] = final_dur if last_t >= max_fe - 0.5 and abs(max_fe - final_dur) < 0.5 else min(max_fe, last_t)


def refine(
    segments: list[Segment], copy_path: str, final_path: str,
    copy_stream: int = 0, final_stream: int = 0,
) -> list[Segment]:
    """Refine segment offsets and cut boundaries to sample precision via 8 kHz PCM."""
    if not segments:
        return []
    final_dur = _duration(final_path)
    copy_dur = _duration(copy_path)

    offsets = [
        _refine_segment_offset(fs, fe, cs - fs, copy_path, final_path, copy_stream, final_stream)
        for fs, fe, cs in segments
    ]
    bounds = [[fs, fe] for fs, fe, _ in segments]
    for i in range(len(segments) - 1):
        end_l, start_r = _refine_cut_point(
            segments[i], segments[i + 1], offsets[i], offsets[i + 1],
            copy_path, final_path, copy_stream, final_stream, final_dur,
        )
        end_l = max(bounds[i][0] + 0.01, end_l)
        start_r = min(bounds[i + 1][1] - 0.01, max(end_l, start_r))
        bounds[i][1] = end_l
        bounds[i + 1][0] = start_r

    _extend_edges(
        bounds, offsets, copy_path, final_path, copy_stream, final_stream,
        final_dur, copy_dur,
    )
    out: list[Segment] = []
    for (fs, fe), off in zip(bounds, offsets):
        if fe <= fs:
            continue
        out.append((fs, fe, max(0.0, fs + off)))
    return out


def gates(segments: list[Segment], final_seconds: float, copy_seconds: float) -> tuple[bool, str]:
    """Check the four quality gates and return `(trusted, reason)`."""
    if final_seconds <= 0 or copy_seconds <= 0:
        return False, "duration: invalid file duration"
    if not segments:
        return False, "coverage: 0.0% below 95%"

    # Merge clamped intervals so overlapping segments cannot inflate coverage.
    intervals = sorted((max(0.0, fs), min(final_seconds, fe)) for fs, fe, _ in segments if fe > fs)
    merged: list[list[float]] = []
    for lo, hi in intervals:
        if not merged or lo > merged[-1][1]:
            merged.append([lo, hi])
        else:
            merged[-1][1] = max(merged[-1][1], hi)
    covered = sum(hi - lo for lo, hi in merged)
    cov_ratio = covered / final_seconds
    if cov_ratio < 0.95:
        return False, f"coverage: {cov_ratio:.1%} below 95%"

    # Largest uncovered gap at the start and between segments.
    max_gap = merged[0][0]
    for i in range(len(merged) - 1):
        max_gap = max(max_gap, merged[i + 1][0] - merged[i][1])
    if max_gap > 30.0:
        return False, f"gap: {max_gap:.1f} s exceeds 30 s"

    # Duration, ordering, and bounds consistency across segments and boundaries.
    prev_fe, prev_ce = 0.0, 0.0
    total_cut = 0.0
    for fs, fe, cs in segments:
        if fe <= fs or fs < -1e-3 or cs < -1e-3:
            return False, "duration: invalid segment bounds"
        if fs < prev_fe - 1e-3 or cs < prev_ce - 1e-3:
            return False, "duration: segments overlap or move backward"
        f_gap = fs - prev_fe
        c_gap = cs - prev_ce
        if f_gap - c_gap > 1.0:
            return False, f"duration: final gap exceeds copy by {f_gap - c_gap:.1f} s"
        total_cut += max(0.0, c_gap - f_gap)
        prev_fe = fe
        prev_ce = cs + (fe - fs)

    if prev_fe > final_seconds + 1.0:
        return False, f"duration: mapped end {prev_fe:.1f} s exceeds final {final_seconds:.1f} s"
    if prev_ce > copy_seconds + 1.0:
        return False, f"duration: mapped copy {prev_ce:.1f} s exceeds copy {copy_seconds:.1f} s"
    f_tail = final_seconds - prev_fe
    c_tail = copy_seconds - prev_ce
    # Allow final to extend past copy at the trailing tail (up to 60 s) once copy ended.
    tail_limit = 60.0 if c_tail <= 1.5 else 1.0
    if f_tail - c_tail > tail_limit:
        return False, f"duration: final exceeds copy minus cuts by {f_tail - c_tail:.1f} s"
    end_gap = final_seconds - merged[-1][1]
    if end_gap > (60.0 if c_tail <= 1.5 else 30.0):
        return False, f"gap: {end_gap:.1f} s exceeds {60 if c_tail <= 1.5 else 30} s"
    total_cut += max(0.0, c_tail - f_tail)
    if final_seconds - (copy_seconds - total_cut) > tail_limit:
        return False, f"duration: final exceeds copy minus cuts by more than {tail_limit:g} s"

    removed_ratio = max(total_cut, copy_seconds - final_seconds) / copy_seconds
    if removed_ratio > 0.40:
        return False, f"removed: {removed_ratio:.1%} exceeds 40%"

    return True, ""


def build(copy_path: str, final_path: str) -> AudioMap:
    """Build a complete AudioMap between `copy_path` and `final_path`."""
    if same_bytes(copy_path, final_path) or same_prefix(copy_path, final_path):
        return identity(_duration(final_path))
    copy_s, final_s = pick_streams(copy_path, final_path)
    copy_fp = fingerprint(copy_path, copy_s)
    final_fp = fingerprint(final_path, final_s)
    ancs = anchors(final_fp, copy_fp)
    segs = segments_from(ancs)
    refined = refine(segs, copy_path, final_path, copy_s, final_s)
    trusted, reason = gates(refined, _duration(final_path), _duration(copy_path))
    return AudioMap(refined, trusted, reason)
