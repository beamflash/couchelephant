"""Reading a kept Schedules Direct picture for the art route."""
import os
import re

from .. import db, paths

_ID = re.compile(r"^[A-Za-z0-9]{1,32}$")


def read(program_id):
    """(bytes, content type) of a kept picture, or None."""
    if not _ID.match(program_id or ""):
        return None
    row = db.one("SELECT path FROM sd_images WHERE program_key = ?", (program_id,))
    if not row or not row["path"]:
        return None
    root = os.path.realpath(paths.data_dir() / "pictures")
    path = os.path.realpath(row["path"])
    # Inside the pictures folder or nowhere.
    try:
        inside = os.path.commonpath([root, path]) == root
    except ValueError:      # another drive (Windows)
        return None
    if not inside:
        return None
    try:
        with open(path, "rb") as f:
            blob = f.read(6 * 1024 * 1024)
    except OSError:
        return None
    if blob[:3] == b"\xff\xd8\xff":
        return blob, "image/jpeg"
    if blob[:8] == b"\x89PNG\r\n\x1a\n":
        return blob, "image/png"
    return None
