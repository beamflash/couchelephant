"""Timeline map between CouchElephant's copy and Plex's final file.

Release 2 detects byte-identical files (`same_bytes`) and builds an identity
map. Release 3 adds sound fingerprinting and PCM offset refinement here.
"""
import json
import os
from dataclasses import dataclass

Segment = tuple[float, float, float]  # (final_start, final_end, copy_start)

_MIB = 1024 * 1024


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
