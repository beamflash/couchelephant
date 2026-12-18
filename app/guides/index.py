"""Materialized channel metadata, curated EPG genre bitmasks, and FTS5 index helpers."""
from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Iterable

SENTINEL_VCN = 999999999

CURATED_GENRES: tuple[tuple[int, str], ...] = (
    (1, "Sports"),
    (2, "News"),
    (4, "Movies"),
    (8, "Kids"),
    (16, "Comedy"),
    (32, "Drama"),
    (64, "Documentary"),
    (128, "Reality"),
    (256, "Sci-Fi"),
    (512, "Music"),
    (1024, "Talk"),
)


class _CaseInsensitiveGenreMap(dict):
    """Canonical-cased mapping that also accepts case-insensitive lookups."""

    def __init__(self, pairs: Iterable[tuple[str, int]]):
        super().__init__(pairs)
        self._lower = {k.lower(): v for k, v in self.items()}

    def __contains__(self, key: object) -> bool:
        if super().__contains__(key):
            return True
        return isinstance(key, str) and key.strip().lower() in self._lower

    def __getitem__(self, key: str) -> int:
        if super().__contains__(key):
            return super().__getitem__(key)
        if isinstance(key, str):
            norm = key.strip().lower()
            if norm in self._lower:
                return self._lower[norm]
        raise KeyError(key)

    def get(self, key: str, default=None):
        if super().__contains__(key):
            return super().get(key)
        if isinstance(key, str):
            norm = key.strip().lower()
            if norm in self._lower:
                return self._lower[norm]
        return default


GENRE_BIT_BY_NAME: dict[str, int] = _CaseInsensitiveGenreMap(
    (name, bit) for bit, name in CURATED_GENRES
)

_GENRE_PATTERNS: tuple[tuple[int, re.Pattern[str]], ...] = (
    (1, re.compile(r"sport")),
    (2, re.compile(r"\b(?:news\w*|weather|public\s+affairs|newsmagazine)\b")),
    (4, re.compile(r"\b(?:movies?|feature\s+films?|films?|cinema)\b")),
    (8, re.compile(r"\b(?:kids|children(?:'s)?|family|animation|animated|cartoons?|youth)\b")),
    (16, re.compile(r"\b(?:comed(?:y|ies)|sitcoms?|stand-?up|sketch)\b")),
    (32, re.compile(r"\b(?:dramas?|crime|myster(?:y|ies)|thrillers?|suspense|soaps?|medical|legal)\b")),
    (
        64,
        re.compile(
            r"\b(?:documentar(?:y|ies)|docuseries|docudrama|biograph(?:y|ies)|"
            r"history|nature|science(?![\s-]+fiction))\b"
        ),
    ),
    (
        128,
        re.compile(
            r"\b(?:reality|game\s+shows?|cooking|home\s*(?:&|and)\s*garden|"
            r"travel|lifestyle|competition)\b"
        ),
    ),
    (256, re.compile(r"\b(?:sci-?fi|science[\s-]+fiction|fantasy|supernatural)\b")),
    (512, re.compile(r"\b(?:musicals?|music|concerts?|arts)\b")),
    (1024, re.compile(r"\b(?:talk|interviews?|late[\s-]+night|panel)\b")),
)

_META_LOCK = threading.Lock()
_META_VERSION = 1


def meta_version() -> int:
    with _META_LOCK:
        return _META_VERSION


def bump_meta_version() -> int:
    global _META_VERSION
    with _META_LOCK:
        _META_VERSION += 1
        return _META_VERSION


def parse_vcn(vcn: str | None) -> tuple[int, int]:
    """Parse a channel number into (vcn_major, vcn_minor) for numeric B-tree sorting."""
    if not vcn:
        return (SENTINEL_VCN, 0)
    s = str(vcn).strip()
    if not s:
        return (SENTINEL_VCN, 0)
    if "." in s:
        major_s, minor_s = s.split(".", 1)
        if (
            major_s.isascii()
            and major_s.isdigit()
            and minor_s.isascii()
            and minor_s.isdigit()
        ):
            return (int(major_s), int(minor_s))
        return (SENTINEL_VCN, 0)
    if s.isascii() and s.isdigit():
        return (int(s), 0)
    return (SENTINEL_VCN, 0)


def _iter_genre_strings(genres) -> list[str]:
    if not genres:
        return []
    if isinstance(genres, str):
        text = genres.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except ValueError:
            return [text]
        if isinstance(parsed, str):
            return [parsed]
        if isinstance(parsed, (list, tuple)):
            return [str(x) for x in parsed if x]
        return []
    if isinstance(genres, (bytes, bytearray, dict)):
        return []
    if isinstance(genres, Iterable):
        return [str(x) for x in genres if x]
    return []


def normalize_genre_mask(genres, section: str = "", ptype: str = "") -> int:
    """Map raw genres, section, and program type into an 11-bit curated genre mask."""
    mask = 0
    sec = (section or "").strip().lower()
    pt = (ptype or "").strip().lower()
    if sec == "sports":
        mask |= 1
    if sec == "movies" or pt == "movie":
        mask |= 4

    for raw in _iter_genre_strings(genres):
        low = raw.strip().lower()
        if not low:
            continue
        for bit, pattern in _GENRE_PATTERNS:
            if pattern.search(low):
                mask |= bit
    return mask


def genre_names(mask: int) -> list[str]:
    """The curated names a mask holds, in CURATED_GENRES order."""
    return [name for bit, name in CURATED_GENRES if mask & bit]


def _sync_channel_chunk(conn, where_clause: str, params: tuple) -> None:
    conn.execute(
        f"""
        UPDATE channels
        SET
            source_kind = CASE WHEN COALESCE(made_by, '') = 'm3u' THEN 'm3u' ELSE 'antenna' END,
            playlist_id = CASE WHEN COALESCE(made_by, '') = 'm3u' THEN (
                SELECT pc.playlist_id
                FROM playlist_channels pc
                JOIN playlists pl ON pl.id = pc.playlist_id
                WHERE pc.vcn = channels.vcn AND pc.enabled = 1 AND pl.enabled = 1
                ORDER BY pc.id
                LIMIT 1
            ) ELSE NULL END,
            group_title = CASE WHEN COALESCE(made_by, '') = 'm3u' THEN (
                SELECT pc.group_title
                FROM playlist_channels pc
                JOIN playlists pl ON pl.id = pc.playlist_id
                WHERE pc.vcn = channels.vcn AND pc.enabled = 1 AND pl.enabled = 1
                ORDER BY pc.id
                LIMIT 1
            ) ELSE NULL END,
            active = CASE
                WHEN COALESCE(made_by, '') = 'm3u' THEN EXISTS (
                    SELECT 1
                    FROM playlist_channels pc
                    JOIN playlists pl ON pl.id = pc.playlist_id
                    WHERE pc.vcn = channels.vcn AND pc.enabled = 1 AND pl.enabled = 1
                )
                ELSE 1
            END,
            is_favorite = EXISTS (
                SELECT 1 FROM favorite_channels f WHERE f.vcn = channels.vcn
            )
        {where_clause}
        """,
        params,
    )
    conn.execute(
        f"""
        UPDATE channels
        SET shown = CASE WHEN active = 1 AND COALESCE(hidden, 0) = 0 THEN 1 ELSE 0 END
        {where_clause}
        """,
        params,
    )
    updates = []
    for row in conn.execute(
        f"SELECT vcn, vcn_major, vcn_minor FROM channels {where_clause}", params
    ):
        major, minor = parse_vcn(row[0])
        if row[1] != major or row[2] != minor:
            updates.append((major, minor, row[0]))
    if updates:
        conn.executemany(
            "UPDATE channels SET vcn_major = ?, vcn_minor = ? WHERE vcn = ?",
            updates,
        )


def sync_channel_metadata(conn, vcns: list[str] | None = None) -> None:
    """Materialize source_kind, playlist_id, group_title, active, shown, is_favorite, and VCN sort keys."""
    if vcns is None:
        _sync_channel_chunk(conn, "", ())
        return
    if not vcns:
        return
    unique_vcns = list(dict.fromkeys(vcns))
    chunk_size = 500
    for i in range(0, len(unique_vcns), chunk_size):
        chunk = unique_vcns[i : i + chunk_size]
        placeholders = ",".join("?" for _ in chunk)
        _sync_channel_chunk(conn, f"WHERE vcn IN ({placeholders})", tuple(chunk))


def _insert_channel_genres(
    conn,
    ts: int,
    horizon_end: int,
    extra_where: str = "",
    extra_params: tuple = (),
) -> None:
    from . import HIDDEN_OFF, MOVED_PLEX

    conn.execute(
        f"""
        WITH bits(bit) AS (
            VALUES (1), (2), (4), (8), (16), (32), (64), (128), (256), (512), (1024)
        ),
        channel_masks AS (
            SELECT DISTINCT
                c.vcn_major,
                c.vcn_minor,
                c.vcn,
                (a.genre_mask | p.genre_mask) AS mask
            FROM airings a
            JOIN channels c ON c.vcn = a.channel_vcn
            JOIN programs p ON p.guid = a.program_guid
            WHERE c.shown = 1
              AND a.ends_at > ?
              AND a.begins_at < ?
              AND (a.genre_mask != 0 OR p.genre_mask != 0)
              AND {HIDDEN_OFF}
              AND {MOVED_PLEX}
              {extra_where}
        )
        INSERT OR IGNORE INTO channel_genres (genre_bit, vcn_major, vcn_minor, channel_vcn)
        SELECT DISTINCT b.bit, cm.vcn_major, cm.vcn_minor, cm.vcn
        FROM channel_masks cm
        JOIN bits b ON (cm.mask & b.bit) != 0
        """,
        (ts, horizon_end, *extra_params),
    )


def rebuild_channel_genres(conn, now: int | None = None) -> None:
    """Rebuild the 24-hour per-channel curated genre lookup table."""
    ts = int(time.time()) if now is None else int(now)
    horizon_end = ts + 86400
    conn.execute("DELETE FROM channel_genres")
    _insert_channel_genres(conn, ts, horizon_end)


def rebuild_channel_genres_for(
    conn, vcns: Iterable[str], *, now: int | None = None
) -> None:
    """Rebuild 24-hour channel_genres rows only for the specified channel VCNs."""
    unique_vcns = list(dict.fromkeys(str(v) for v in vcns if v))
    if not unique_vcns:
        return
    ts = int(time.time()) if now is None else int(now)
    horizon_end = ts + 86400
    chunk_size = 500
    for i in range(0, len(unique_vcns), chunk_size):
        chunk = unique_vcns[i : i + chunk_size]
        if len(chunk) == 1:
            vcn = chunk[0]
            conn.execute("DELETE FROM channel_genres WHERE channel_vcn = ?", (vcn,))
            _insert_channel_genres(
                conn, ts, horizon_end, "AND a.channel_vcn = ?", (vcn,)
            )
        else:
            placeholders = ",".join("?" for _ in chunk)
            chunk_t = tuple(chunk)
            conn.execute(
                f"DELETE FROM channel_genres WHERE channel_vcn IN ({placeholders})",
                chunk_t,
            )
            _insert_channel_genres(
                conn,
                ts,
                horizon_end,
                f"AND a.channel_vcn IN ({placeholders})",
                chunk_t,
            )


def rebuild_channels_fts(conn) -> None:
    """Rebuild the trigram FTS5 index over channels."""
    conn.execute("INSERT INTO channels_fts(channels_fts) VALUES('rebuild')")


def rebuild_programs_fts(conn) -> None:
    """Rebuild the unicode61 FTS5 index over programs."""
    conn.execute("INSERT INTO programs_fts(programs_fts) VALUES('rebuild')")
