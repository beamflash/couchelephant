"""Where a tuner's stream can start being converted, read from its own bytes.

A tuner's stream starts wherever the broadcast was when it was asked: in the
middle of a group of pictures, before the first sequence header. A decoder
cannot show those pictures, and the MPEG-2 decoder piles the captions of
every one it drops onto the first picture it can show. On a 720p channel that
was 11 KB of captions on one picture, which the hardware encoder refuses
("Access unit too large"), and the conversion died.

So the converter is fed from the first packet of the stream that opens a
sequence (an MPEG-2 sequence header, an H.264 or HEVC parameter set), with
the stream's own table of contents (PAT and PMT) in front of it. The decoder
starts on a picture it can show, at once, and the same bytes say what the
broadcast is: the picture's height and whether it is progressive, and the
codec of the first sound track. That is what the converter used to run
ffprobe for, on a megabyte of broadcast.

Only the first bytes are read here. Nothing is changed in the broadcast file.
"""
from dataclasses import dataclass

PACKET = 188

# stream_type in the PMT (ISO 13818-1, ATSC A/53, A/52)
_VIDEO = {0x01: "mpeg2", 0x02: "mpeg2", 0x1B: "h264", 0x24: "hevc"}
_AUDIO = {0x81: "ac3", 0x87: "eac3", 0x0F: "aac", 0x11: "aac_latm",
          0x03: "mp2", 0x04: "mp2"}
# DVB carries AC-3 and E-AC-3 as private data (0x06) with a descriptor.
_PRIVATE_AUDIO = {0x6A: "ac3", 0x7A: "eac3"}


@dataclass
class Head:
    offset: int                 # the packet to start feeding from
    psi: bytes                  # the PAT and PMT packets, fed before it
    video: str                  # "mpeg2", "h264" or "hevc"
    height: int | None          # MPEG-2 only, from the sequence header
    progressive: bool | None    # MPEG-2 only, from the sequence extension
    audio: str                  # the first sound track's codec, "" when unsure
    # Where the first sound frame after `offset` has arrived (the end of its
    # packet), None when the stream has no sound track or it did not come.
    # ffmpeg must read that far before it knows the sound's shape.
    audio_at: int | None = None
    has_audio: bool = False
    # A stream the reader cannot name comes before the sound: ffmpeg may take
    # it for the first sound track, so the sound is not known for certain.
    audio_unknown: bool = False


class Scanner:
    """Fed the stream as it arrives; says where to start once it knows."""

    def __init__(self):
        self._buf = b""
        self._base = 0          # stream offset of _buf[0]
        self._sync: int | None = None
        self._pat = b""
        self._pmt = b""
        self._pmt_pid: int | None = None
        self._video_pid: int | None = None
        self._video = ""
        self._audio = ""
        self._audio_pid: int | None = None
        self._audio_unknown = False
        self._bad_pmts = 0
        self.unreadable = False             # its PMT spans packets: not read here
        self.found: Head | None = None      # the start, before its sound came
        self.head: Head | None = None

    def feed(self, data: bytes) -> Head | None:
        if self.head:
            return self.head
        self._buf += data
        if self._sync is None:
            self._sync = _find_sync(self._buf)
            if self._sync is None:
                # Keep the tail: a sync may start in it.
                drop = max(0, len(self._buf) - 3 * PACKET)
                self._base += drop
                self._buf = self._buf[drop:]
                return None
            self._base += self._sync
            self._buf = self._buf[self._sync:]
        i = 0
        while i + PACKET <= len(self._buf):
            pkt = self._buf[i:i + PACKET]
            if pkt[0] != 0x47:
                # Lost the packet rhythm (a damaged byte): find it again.
                self._base += i + 1
                self._buf = self._buf[i + 1:]
                self._sync = None
                return self.feed(b"")
            if self._packet(pkt, self._base + i):
                return self.head
            i += PACKET
        self._base += i
        self._buf = self._buf[i:]
        return None

    def _packet(self, pkt: bytes, at: int) -> bool:
        pid = ((pkt[1] & 0x1F) << 8) | pkt[2]
        start = bool(pkt[1] & 0x40)
        payload = _payload(pkt)
        if payload is None:
            return False
        if pid == 0 and start:
            pmt = _pat_pmt_pid(payload)
            if pmt is not None:
                self._pat, self._pmt_pid = pkt, pmt
            return False
        if self.found:
            # The start is known; waiting for the first sound frame after it.
            if pid == self._audio_pid and start and payload[:3] == b"\x00\x00\x01":
                self.found.audio_at = at + PACKET
                self.head = self.found
                return True
            return False
        if pid == self._pmt_pid and start:
            found = _pmt_streams(payload)
            if found:
                self._pmt = pkt
                (self._video_pid, self._video, self._audio, self._audio_pid,
                 self._audio_unknown) = found
            elif _section(payload) is None:
                # A table longer than one packet. It comes round every 0.4 s
                # at most; two of them say it will not fit.
                self._bad_pmts += 1
                self.unreadable = self._bad_pmts >= 2
            return False
        if pid != self._video_pid or not start or not self._pmt:
            return False
        es = _pes_payload(payload)
        if es is None:
            return False
        opened = _opens_sequence(es, self._video)
        if opened is None:
            return False
        height, progressive = opened
        self.found = Head(offset=at, psi=self._pat + self._pmt, video=self._video,
                          height=height, progressive=progressive, audio=self._audio,
                          has_audio=self._audio_pid is not None,
                          audio_unknown=self._audio_unknown)
        if self._audio_pid is None:
            self.head = self.found
            return True
        return False


def _find_sync(buf: bytes) -> int | None:
    for o in range(min(PACKET, len(buf))):
        if all(o + k * PACKET < len(buf) and buf[o + k * PACKET] == 0x47 for k in range(3)):
            return o
    return None


def _payload(pkt: bytes) -> bytes | None:
    control = (pkt[3] >> 4) & 0x3
    if not control & 0x1:
        return None             # adaptation field only
    p = 4
    if control & 0x2:
        p += 1 + pkt[4]
    return pkt[p:] if p < PACKET else None


def _section(payload: bytes) -> bytes | None:
    """A PSI section that starts and ends in this one packet."""
    if not payload:
        return None
    p = 1 + payload[0]          # pointer field
    if p + 3 > len(payload):
        return None
    length = ((payload[p + 1] & 0x0F) << 8) | payload[p + 2]
    end = p + 3 + length
    if end > len(payload):
        return None             # spread over packets: not read here
    return payload[p:end]


def _pat_pmt_pid(payload: bytes) -> int | None:
    sec = _section(payload)
    if not sec or sec[0] != 0x00:
        return None
    for i in range(8, len(sec) - 4, 4):        # entries, before the CRC
        program = (sec[i] << 8) | sec[i + 1]
        if program:
            return ((sec[i + 2] & 0x1F) << 8) | sec[i + 3]
    return None


def _pmt_streams(payload: bytes) -> tuple[int, str, str, int | None, bool] | None:
    """The first video stream's pid and codec, the first sound's codec and
    pid, and whether a stream ffmpeg might take for the first sound is
    unknown (then the codec is "" and the pid None)."""
    sec = _section(payload)
    if not sec or sec[0] != 0x02:
        return None
    info = ((sec[10] & 0x0F) << 8) | sec[11]
    i = 12 + info
    video_pid, video, audio, unsure, audio_pid = None, "", "", False, None
    while i + 5 <= len(sec) - 4:
        kind = sec[i]
        pid = ((sec[i + 1] & 0x1F) << 8) | sec[i + 2]
        es_len = ((sec[i + 3] & 0x0F) << 8) | sec[i + 4]
        desc = sec[i + 5:i + 5 + es_len]
        if kind in _VIDEO and video_pid is None:
            video_pid, video = pid, _VIDEO[kind]
        elif not audio and not unsure:
            if kind in _AUDIO:
                audio, audio_pid = _AUDIO[kind], pid
            elif kind == 0x06:
                tags = _descriptor_tags(desc)
                named = [_PRIVATE_AUDIO[t] for t in tags if t in _PRIVATE_AUDIO]
                if named:
                    audio, audio_pid = named[0], pid
                elif not tags & {0x56, 0x59, 0x45}:   # teletext, subtitles, VBI
                    unsure = True
        i += 5 + es_len
    if video_pid is None:
        return None
    if unsure:
        return video_pid, video, "", None, True
    return video_pid, video, audio, audio_pid, False


def _descriptor_tags(desc: bytes) -> set[int]:
    tags, i = set(), 0
    while i + 2 <= len(desc):
        tags.add(desc[i])
        i += 2 + desc[i + 1]
    return tags


def _pes_payload(payload: bytes) -> bytes | None:
    if len(payload) < 9 or payload[:3] != b"\x00\x00\x01":
        return None
    if not 0xE0 <= payload[3] <= 0xEF:
        return None
    return payload[9 + payload[8]:]


def _opens_sequence(es: bytes, video: str) -> tuple[int | None, bool | None] | None:
    """(height, progressive) when this picture opens a sequence, else None."""
    i = es.find(b"\x00\x00\x01")
    while 0 <= i < len(es) - 3:
        code = es[i + 3]
        if video == "mpeg2" and code == 0xB3:
            height = None
            if i + 7 <= len(es):
                height = ((es[i + 5] & 0x0F) << 8) | es[i + 6]
            return height, _mpeg2_progressive(es, i + 4)
        if video == "h264" and not code & 0x80 and code & 0x1F == 7:
            return None, None
        if video == "hevc" and not code & 0x80 and (code >> 1) & 0x3F == 32:
            return None, None
        i = es.find(b"\x00\x00\x01", i + 3)
    return None


def _mpeg2_progressive(es: bytes, start: int) -> bool | None:
    """progressive_sequence from the sequence extension that follows."""
    i = es.find(b"\x00\x00\x01\xb5", start)
    while 0 <= i and i + 6 <= len(es):
        if es[i + 4] >> 4 == 1:                 # sequence extension
            return bool((es[i + 5] >> 3) & 1)
        i = es.find(b"\x00\x00\x01\xb5", i + 4)
    return None
