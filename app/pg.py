"""The Postgres side of app/db.py: used when DATABASE_URL is set (a server whose own disk is wiped on every restart).

The app's SQL is written once, for SQLite. This file makes a Postgres connection answer to it: `?` marks, INSERT OR
IGNORE, case-blind LIKE, rows read by name or by position, and a transaction that opens at the first write, as
Python's sqlite3 does it. tests/ run against either (docs: README, "The database").

Everything lives in its own schema, `soc`: Supabase serves the `public` schema over its web API, and accounts must
not be there.
"""

from __future__ import annotations

import atexit
import functools
import re
import secrets
import threading
import time

import psycopg
from psycopg_pool import ConnectionPool

from app.config import settings

SCHEMA = "soc"
# ponytail: five connections. Supabase's free session pooler allows 15 in all, and a deploy runs the old and the new
# server side by side for a minute.
SIZE = 5
KEEP_S = 2.0
_pool: ConnectionPool | None = None
_lock = threading.Lock()


@functools.lru_cache(maxsize=None)  # the app's statements are a small fixed set
def sql(q: str) -> str:
    """One SQLite statement as Postgres reads it. No statement in the app has a `?` or a LIKE inside a quoted value."""
    q = re.sub(r"\bLIKE\b", "ILIKE", q.replace("%", "%%").replace("?", "%s"))
    if re.match(r"\s*INSERT OR IGNORE\b", q):
        q = re.sub(r"INSERT OR IGNORE", "INSERT", q, count=1) + " ON CONFLICT DO NOTHING"
    return q


assert sql("INSERT OR IGNORE INTO t (a) VALUES (?)") == "INSERT INTO t (a) VALUES (%s) ON CONFLICT DO NOTHING"
assert sql("SELECT 1 FROM t WHERE a LIKE ? AND b = '%'") == "SELECT 1 FROM t WHERE a ILIKE %s AND b = '%%'"


def _arg(v):
    # The 0/1 columns are integers, as in SQLite; Postgres text cannot hold a NUL, which SQLite would have kept.
    return int(v) if isinstance(v, bool) else v.replace("\x00", "") if isinstance(v, str) else v


class Row(tuple):
    """sqlite3.Row's behaviour: row["name"], row[0], unpacking, dict(row)."""
    names: tuple[str, ...] = ()

    def __getitem__(self, k):
        return tuple.__getitem__(self, self.names.index(k) if isinstance(k, str) else k)

    def keys(self):
        return list(self.names)


class Con:
    """One request's way to the database. It holds a pooled connection only while a statement runs or a transaction is
    open, never while the request waits (for a thread, or 40 s for the AI mentor): five connections serve everybody."""

    def __init__(self) -> None:
        self._con = None  # set from the first write to the commit
        self._seen: dict = {}  # (statement, values) -> (when, its rows): see execute

    def execute(self, q: str, args=()):
        q, args, read = sql(q), [_arg(a) for a in args], q.lstrip()[:6].upper() == "SELECT"
        if self._con:
            return self._con.execute(q, args)
        # The database is a network trip away (about 0.1 s on Render) and one page asks for the learner's rows several
        # times over, so a request reads each thing once. Any write forgets it all, and so do two seconds: a request
        # that waited for the AI mentor reads again.
        if not read:
            self._seen.clear()
        key = (q, tuple(args))
        at, cur = self._seen.get(key, (0.0, None))
        if cur is not None and time.monotonic() - at < KEEP_S:
            if cur.rowcount > 0:
                cur.scroll(0, "absolute")  # back to its first row
            return cur
        for last in (False,) * SIZE + (True,):  # the server may have dropped every idle connection: each is thrown away in turn
            con = _get().getconn()
            try:
                if read:
                    cur = con.execute(q, args)  # the rows are fetched here, so the connection can go back
                    self._seen[key] = (time.monotonic(), cur)
                    return cur
                con.execute("BEGIN")
                self._con = con
                return con.execute(q, args)  # not tried again if this fails: only a lost read or BEGIN is safe to repeat
            except psycopg.OperationalError:
                if last or self._con or not con.closed:
                    raise
            finally:
                if con is not self._con:
                    _get().putconn(con)

    def _end(self, how: str) -> None:
        con, self._con = self._con, None
        if con:
            try:
                con.execute(how)
            finally:
                _get().putconn(con)  # a broken one is thrown away by the pool

    def commit(self) -> None:
        self._end("COMMIT")

    def close(self) -> None:
        try:
            self._end("ROLLBACK")
        except psycopg.Error:
            pass  # the connection is gone, and the open transaction with it

    def __del__(self) -> None:  # a script or test that forgot to close must not empty the pool
        self.close()


def _get() -> ConnectionPool:
    global _pool
    with _lock:  # the first requests arrive together: one pool, not one each
        if _pool is None:
            def ready(con) -> None:
                con.execute(f"SET search_path TO {SCHEMA}")
            _pool = ConnectionPool(settings.database_url, min_size=1, max_size=SIZE, timeout=20, configure=ready, open=True,
                                   kwargs={"autocommit": True, "prepare_threshold": None, "row_factory": _factory, "connect_timeout": 15})
            atexit.register(_pool.close)
        return _pool


def _factory(cur):
    return type("Row", (Row,), {"names": tuple(c.name for c in cur.description or ())})


def user_tables(con: Con) -> list[str]:
    return [t for (t,) in con.execute("SELECT table_name FROM information_schema.columns WHERE table_schema = ? AND column_name = 'user_id'", (SCHEMA,)).fetchall()]


# ── The schema ───────────────────────────────────────────────────────────────────────────────────────────────────────

ID = "id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY"  # as AUTOINCREMENT: an id is never handed out twice

# As app/db.py's _v1 to _v3 leave a SQLite file, with REAL written DOUBLE PRECISION (Postgres's REAL is too short for a
# time). Emails are lower-cased before they are stored or looked up, so they need no case-blind column.
# To change the schema: append a step here AND to db.MIGRATIONS; never edit one that has shipped.
_1 = [
    f"CREATE TABLE users ({ID}, email TEXT NOT NULL UNIQUE, name TEXT NOT NULL, pw TEXT NOT NULL, created_at DOUBLE PRECISION NOT NULL, "
    "role TEXT NOT NULL DEFAULT 'user', token_version INTEGER NOT NULL DEFAULT 0, email_verified INTEGER NOT NULL DEFAULT 0, "
    "first_name TEXT, last_name TEXT, country TEXT, city TEXT, phone TEXT, qualification TEXT, linkedin TEXT, timezone TEXT, "
    "terms_version TEXT, terms_accepted_at DOUBLE PRECISION, is_profile_complete INTEGER NOT NULL DEFAULT 0, "
    "cv_public INTEGER NOT NULL DEFAULT 0, cv_slug TEXT UNIQUE)",
    "CREATE TABLE results (user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE, kind TEXT NOT NULL, key TEXT NOT NULL, "
    "passed INTEGER, score DOUBLE PRECISION, detail TEXT, created_at DOUBLE PRECISION NOT NULL, PRIMARY KEY (user_id, kind, key))",
    "CREATE TABLE email_codes (purpose TEXT NOT NULL, email TEXT NOT NULL, code_hash TEXT NOT NULL, pw TEXT, terms_version TEXT, "
    "expires_at DOUBLE PRECISION NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (purpose, email))",
    "CREATE TABLE revoked_tokens (jti TEXT PRIMARY KEY, exp DOUBLE PRECISION NOT NULL)",
    "CREATE TABLE certificates (id TEXT PRIMARY KEY, user_id BIGINT NOT NULL, tier TEXT NOT NULL, chapters INTEGER NOT NULL, "
    "score DOUBLE PRECISION NOT NULL, max DOUBLE PRECISION NOT NULL, distinction INTEGER NOT NULL DEFAULT 0, "
    "issued_at DOUBLE PRECISION NOT NULL, expires_at DOUBLE PRECISION NOT NULL, UNIQUE (user_id, tier))",
    f"CREATE TABLE feedback ({ID}, user_id BIGINT NOT NULL, note TEXT NOT NULL, page TEXT, screenshot TEXT, "
    "status TEXT NOT NULL DEFAULT 'open', created_at DOUBLE PRECISION NOT NULL)",
    "CREATE INDEX feedback_user ON feedback (user_id, created_at)",
    "CREATE TABLE visits (day TEXT NOT NULL, page TEXT NOT NULL, visits INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day, page))",
    f"CREATE TABLE tutor_usage ({ID}, user_id BIGINT NOT NULL, chapter TEXT, step INTEGER, question TEXT, model TEXT, "
    "prompt_tokens INTEGER NOT NULL DEFAULT 0, completion_tokens INTEGER NOT NULL DEFAULT 0, created_at DOUBLE PRECISION NOT NULL)",
    "CREATE INDEX tutor_usage_user ON tutor_usage (user_id, created_at)",
]
STEPS = [_1]


def migrate() -> int:
    """Bring the schema to the newest step, and make sure sign-ins outlive a restart. Returns the step it ends at."""
    with psycopg.connect(settings.database_url, connect_timeout=15, prepare_threshold=None) as con:  # one transaction
        con.execute("SELECT pg_advisory_xact_lock(7210019)")  # two servers starting together cannot both run a step
        con.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
        con.execute(f"SET LOCAL search_path TO {SCHEMA}")
        con.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        get = lambda k: (con.execute("SELECT value FROM meta WHERE key = %s", (k,)).fetchone() or [None])[0]  # noqa: E731
        put = lambda k, v: con.execute("INSERT INTO meta (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = excluded.value", (k, v))  # noqa: E731
        have = int(get("version") or 0)
        for step in STEPS[have:]:
            for q in step:
                con.execute(q)
        put("version", str(len(STEPS)))
        if "SOC_SECRET" not in settings.explicit:
            # No SOC_SECRET (production refuses to start without one): the generated secret is kept here, not on the
            # disk, or every restart would sign everybody out and break the certificate links.
            if not get("secret"):
                put("secret", secrets.token_hex(32))
            settings.secret = get("secret")
    return len(STEPS)
