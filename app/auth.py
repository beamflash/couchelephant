"""App accounts: local username and password, plus Cloudflare Access.

Three modes, chosen in Settings:

  none        no sign-in at all, which is right for a box on a home LAN
  local       accounts held here, scrypt hashed, session cookie
  cloudflare  Cloudflare Access authenticates, we verify its signed token

Local passwords are scrypt hashed with a per-user random salt. Session tokens
are random and stored hashed, so a copy of the database grants no logins.

Everything lives beside the main database, in its own file, so a rebuild of the
guide cache can never take the accounts with it.

The shape of this is taken from the same author's ludodex, which solved it
first; the three-mode switch and the per-user theme are new here.
"""
import functools
import hashlib
import hmac
import os
import secrets
import sqlite3
import threading
import time

from . import db

DB_PATH = (os.environ.get("COUCHELEPHANT_AUTH_DB")
           or os.path.join(os.path.dirname(db.DB_PATH), "auth.db"))

SESSION_TTL = 30 * 24 * 3600
SESSION_COOKIE = "ce_session"
MIN_PASSWORD = 8
MODES = ("none", "local", "cloudflare")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    username   TEXT UNIQUE COLLATE NOCASE,
    pw_hash    TEXT,
    pw_salt    TEXT,
    role       TEXT DEFAULT 'admin',
    created_at INTEGER
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id    INTEGER,
    created_at INTEGER,
    expires_at INTEGER
);
-- A Cloudflare Access identity is an email. It is mapped to a local account so
-- preferences and roles work the same whichever way someone signed in.
CREATE TABLE IF NOT EXISTS email_map (
    email      TEXT PRIMARY KEY COLLATE NOCASE,
    user_id    INTEGER,
    created_at INTEGER
);
CREATE TABLE IF NOT EXISTS prefs (
    user_id INTEGER,
    key     TEXT,
    value   TEXT,
    PRIMARY KEY (user_id, key)
);
"""


_local = threading.local()
_ready = False



def _writes(fn):
    """A write that fails part way is rolled back. Left open, it keeps the
    accounts database locked for every other thread (a taken username did
    this from People, 2026-12-15)."""
    @functools.wraps(fn)
    def run(*a, **k):
        try:
            return fn(*a, **k)
        except BaseException:
            try:
                _con().rollback()
            except sqlite3.Error:
                pass
            raise
    return run

def _con():
    """One connection per thread, schema applied once.

    Every session check used to open a connection and replay four
    CREATE TABLE statements, which is a page load's worth of work to look up a
    cookie. The connection is kept, so callers must not close it.
    """
    global _ready
    if not hasattr(_local, "conn"):
        os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
        con = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        if not _ready:
            con.executescript(SCHEMA)
            con.commit()
            _ready = True
        _local.conn = con
    return _local.conn


def _now():
    return int(time.time())


def _hash_pw(password, salt=None):
    salt = salt or secrets.token_hex(16)
    h = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt),
                       n=16384, r=8, p=1, dklen=32)
    return h.hex(), salt


def _tok_hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# ---------- mode ----------

def mode() -> str:
    from . import demo
    if demo.enabled():
        return "local"      # the public demo is never open, whatever the database says
    m = db.get_setting("auth_mode") or "none"
    return m if m in MODES else "none"


def needs_setup() -> bool:
    """True when sign-in is on but nobody has an account yet."""
    return mode() != "none" and user_count() == 0


# ---------- users ----------

def user_count() -> int:
    return _con().execute("SELECT COUNT(*) FROM users").fetchone()[0]


@_writes
def create_user(username: str, password: str, role: str = "admin") -> int:
    username = (username or "").strip()
    if not username:
        raise ValueError("a username is required")
    if len(password or "") < MIN_PASSWORD:
        raise ValueError(f"the password must be at least {MIN_PASSWORD} characters")
    ph, salt = _hash_pw(password)
    con = _con()
    try:
        con.execute("INSERT INTO users (username, pw_hash, pw_salt, role, created_at) "
                    "VALUES (?,?,?,?,?)", (username, ph, salt, role, _now()))
        con.commit()
    except sqlite3.IntegrityError:
        # The failed insert left a write open; without this the accounts
        # database stays locked for everyone else.
        con.rollback()
        raise ValueError("that username is taken") from None
    return con.execute("SELECT id FROM users WHERE username=? COLLATE NOCASE",
                       (username,)).fetchone()[0]


def verify(username: str, password: str) -> dict | None:
    row = _con().execute("SELECT * FROM users WHERE username=? COLLATE NOCASE",
                         ((username or "").strip(),)).fetchone()
    if not row:
        # Hash anyway, so a missing username does not answer faster than a
        # wrong password and give the difference away.
        _hash_pw(password or "", secrets.token_hex(16))
        return None
    ph, _ = _hash_pw(password or "", row["pw_salt"])
    if hmac.compare_digest(ph, row["pw_hash"]):
        return {"id": row["id"], "username": row["username"], "role": row["role"]}
    return None


def user_exists(username: str) -> bool:
    return _con().execute("SELECT 1 FROM users WHERE username=? COLLATE NOCASE",
                         ((username or "").strip(),)).fetchone() is not None


@_writes
def set_password(uid: int, password: str) -> None:
    if len(password or "") < MIN_PASSWORD:
        raise ValueError(f"the password must be at least {MIN_PASSWORD} characters")
    ph, salt = _hash_pw(password)
    con = _con()
    con.execute("UPDATE users SET pw_hash=?, pw_salt=? WHERE id=?", (ph, salt, uid))
    con.commit()


def list_users() -> list[dict]:
    return [dict(r) for r in _con().execute(
        "SELECT id, username, role, created_at, "
        "(COALESCE(pw_hash, '') <> '') AS has_password FROM users ORDER BY created_at")]


@_writes
def set_role(uid: int, role: str) -> None:
    """admin or user. The last administrator cannot be made a plain user."""
    if role not in ("admin", "user"):
        raise ValueError("the access must be admin or user")
    con = _con()
    if role == "user":
        admins = [r[0] for r in con.execute("SELECT id FROM users WHERE role='admin'")]
        if admins == [uid]:
            raise ValueError("this is the only administrator")
    con.execute("UPDATE users SET role=? WHERE id=?", (role, uid))
    con.commit()


@_writes
def drop_sessions(uid: int, keep_token: str | None = None) -> None:
    """Sign a user out everywhere, after their password changed."""
    con = _con()
    if keep_token:
        con.execute("DELETE FROM sessions WHERE user_id=? AND token_hash<>?",
                    (uid, _tok_hash(keep_token)))
    else:
        con.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
    con.commit()


@_writes
def delete_user(uid: int) -> None:
    con = _con()
    con.execute("DELETE FROM users WHERE id=?", (uid,))
    con.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
    con.execute("DELETE FROM email_map WHERE user_id=?", (uid,))
    con.execute("DELETE FROM prefs WHERE user_id=?", (uid,))
    con.commit()


# ---------- sessions ----------

@_writes
def create_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    now = _now()
    con = _con()
    con.execute("INSERT INTO sessions (token_hash, user_id, created_at, expires_at) "
                "VALUES (?,?,?,?)", (_tok_hash(token), user_id, now, now + SESSION_TTL))
    con.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
    con.commit()
    return token


def session_user(token: str | None) -> dict | None:
    if not token:
        return None
    row = _con().execute(
        "SELECT u.id, u.username, u.role, s.expires_at FROM sessions s "
        "JOIN users u ON u.id = s.user_id WHERE s.token_hash=?",
        (_tok_hash(token),)).fetchone()
    if not row or row["expires_at"] < _now():
        return None
    return {"id": row["id"], "username": row["username"], "role": row["role"]}


@_writes
def delete_session(token: str | None) -> None:
    if not token:
        return
    con = _con()
    con.execute("DELETE FROM sessions WHERE token_hash=?", (_tok_hash(token),))
    con.commit()


# ---------- Cloudflare Access ----------

@_writes
def user_for_email(email: str | None, create: bool = True) -> dict | None:
    """The local account behind a Cloudflare identity.

    An unmapped email gets an account on first sight, because Cloudflare has
    already decided who may reach this app. Turning that off would mean adding
    every person by hand after Access had already let them in.
    """
    if not email:
        return None
    con = _con()
    row = con.execute(
        "SELECT u.id, u.username, u.role FROM email_map m "
        "JOIN users u ON u.id = m.user_id WHERE m.email=? COLLATE NOCASE",
        (email,)).fetchone()
    if row:
        return dict(row)
    if not create:
        return None
    first = con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
    name = email.split("@")[0] or email
    base, n = name, 1
    while con.execute("SELECT 1 FROM users WHERE username=? COLLATE NOCASE",
                      (name,)).fetchone():
        n += 1
        name = f"{base}{n}"
    con.execute("INSERT INTO users (username, pw_hash, pw_salt, role, created_at) "
                "VALUES (?,?,?,?,?)",
                (name, "", "", "admin" if first else "user", _now()))
    uid = con.execute("SELECT id FROM users WHERE username=? COLLATE NOCASE",
                      (name,)).fetchone()[0]
    con.execute("INSERT OR REPLACE INTO email_map (email, user_id, created_at) "
                "VALUES (?,?,?)", (email, uid, _now()))
    con.commit()
    return {"id": uid, "username": name,
            "role": "admin" if first else "user"}


# ---------- per-user preferences ----------

def get_pref(user_id: int | None, key: str, default=None):
    if not user_id:
        return default
    row = _con().execute("SELECT value FROM prefs WHERE user_id=? AND key=?",
                         (user_id, key)).fetchone()
    return row["value"] if row else default


@_writes
def set_pref(user_id: int | None, key: str, value) -> None:
    if not user_id:
        return
    con = _con()
    con.execute("INSERT INTO prefs (user_id, key, value) VALUES (?,?,?) "
                "ON CONFLICT(user_id, key) DO UPDATE SET value=excluded.value",
                (user_id, key, value))
    con.commit()
