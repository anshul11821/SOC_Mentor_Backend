"""The database: one connection per request, and the schema as an ordered list of steps.

SQLite, one file, unless DATABASE_URL is set in the environment: then Postgres, through app/pg.py.

The version lives in the file itself (PRAGMA user_version). migrate() runs once at startup and applies the steps the
file has not had yet, each in one transaction, after copying the file aside. To change the schema: append a step to
MIGRATIONS; never edit one that has shipped.

ponytail: one process either way (rate limits are counted in it), and two lists of steps instead of Alembic.
"""

from __future__ import annotations

import logging
import sqlite3

from app import soc
from app.config import settings

if settings.database_url:
    import psycopg

    from app import pg
    ERRORS: tuple = (sqlite3.Error, psycopg.Error)
    DUPLICATE: tuple = (psycopg.errors.UniqueViolation,)
else:
    pg = None
    ERRORS, DUPLICATE = (sqlite3.Error,), (sqlite3.IntegrityError,)

log = logging.getLogger("uvicorn.error")


def _v1(con: sqlite3.Connection) -> None:
    """The first release's two tables, exactly as it made them. A file from that release already has them."""
    con.execute("CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE COLLATE NOCASE, "
                "name TEXT NOT NULL, pw TEXT NOT NULL, created_at REAL NOT NULL)")
    # One row per answered lab step (kind soc_step, key '<chapter>-<n>') and one per chapter restarted
    # (kind soc_try, key '<chapter>', score = how many restarts). The first answer to a step is the one kept.
    # Since _v3 also: the Inbox reply (soc_step, '<chapter>-m') and the submission (soc_submit, '<chapter>').
    con.execute("CREATE TABLE IF NOT EXISTS results (user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, "
                "kind TEXT NOT NULL, key TEXT NOT NULL, passed INTEGER, score REAL, detail TEXT, created_at REAL NOT NULL, "
                "PRIMARY KEY (user_id, kind, key))")


def _v2(con: sqlite3.Connection) -> None:
    """Accounts as GRC Mentor has them, stored certificates, problem reports, page visits, the study assistant's log.

    users is rebuilt rather than ALTERed: AUTOINCREMENT (an id is never handed out twice, so a deleted learner's
    certificate id can never become somebody else's) and a UNIQUE cv_slug both need a new table. Every row is copied.
    """
    con.execute(
        "CREATE TABLE users_new (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL UNIQUE COLLATE NOCASE, "
        "name TEXT NOT NULL, pw TEXT NOT NULL, created_at REAL NOT NULL, "
        "role TEXT NOT NULL DEFAULT 'user', token_version INTEGER NOT NULL DEFAULT 0, email_verified INTEGER NOT NULL DEFAULT 0, "
        "first_name TEXT, last_name TEXT, country TEXT, city TEXT, phone TEXT, qualification TEXT, linkedin TEXT, timezone TEXT, "
        "terms_version TEXT, terms_accepted_at REAL, is_profile_complete INTEGER NOT NULL DEFAULT 0, "
        "cv_public INTEGER NOT NULL DEFAULT 0, cv_slug TEXT UNIQUE)")
    con.execute("INSERT INTO users_new (id, email, name, pw, created_at) SELECT id, email, name, pw, created_at FROM users")
    # The first release had one name field; the profile now has two. "Test Learner" becomes Test + Learner.
    con.execute("UPDATE users_new SET first_name = substr(name, 1, instr(name || ' ', ' ') - 1), "
                "last_name = nullif(trim(substr(name, instr(name || ' ', ' ') + 1)), '')")
    con.execute("DROP TABLE users")
    con.execute("ALTER TABLE users_new RENAME TO users")
    # One live code per (purpose, email). `pw` is the password hash a sign-up is waiting with. `attempts` is here, not
    # in memory, because the cap on guesses must survive a restart.
    con.execute("CREATE TABLE email_codes (purpose TEXT NOT NULL, email TEXT NOT NULL COLLATE NOCASE, code_hash TEXT NOT NULL, "
                "pw TEXT, terms_version TEXT, expires_at REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (purpose, email))")
    con.execute("CREATE TABLE revoked_tokens (jti TEXT PRIMARY KEY, exp REAL NOT NULL)")
    con.execute("CREATE TABLE certificates (id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, tier TEXT NOT NULL, chapters INTEGER NOT NULL, "
                "score REAL NOT NULL, max REAL NOT NULL, distinction INTEGER NOT NULL DEFAULT 0, issued_at REAL NOT NULL, "
                "expires_at REAL NOT NULL, UNIQUE (user_id, tier))")
    con.execute("CREATE TABLE feedback (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, note TEXT NOT NULL, page TEXT, "
                "screenshot TEXT, status TEXT NOT NULL DEFAULT 'open', created_at REAL NOT NULL)")
    con.execute("CREATE INDEX feedback_user ON feedback (user_id, created_at)")
    con.execute("CREATE TABLE visits (day TEXT NOT NULL, page TEXT NOT NULL, visits INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day, page))")
    con.execute("CREATE TABLE tutor_usage (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, chapter TEXT, step INTEGER, "
                "question TEXT, model TEXT, prompt_tokens INTEGER NOT NULL DEFAULT 0, completion_tokens INTEGER NOT NULL DEFAULT 0, "
                "created_at REAL NOT NULL)")
    con.execute("CREATE INDEX tutor_usage_user ON tutor_usage (user_id, created_at)")


def _v3(con: sqlite3.Connection) -> None:
    """Tasks (docs/TASKS.md): a lab is now submitted, and scored only once it is. No table changes: a submission is one
    more `results` row (kind soc_submit, key '<chapter>', created_at = when, detail {"msg": was the Inbox reply part
    of it}), and the reply itself is a soc_step row keyed '<chapter>-m'.

    Every lab whose steps were all answered before this change counts as submitted at the time of its last answer,
    without the reply ("msg": false): it stays scored out of the 100 points it was asked, so a pass stays a pass.
    A lab only part done is left as it is and is submitted by its learner."""
    labs: dict[tuple[int, str], tuple[set, float]] = {}
    for uid, key, at in con.execute("SELECT user_id, key, created_at FROM results WHERE kind = 'soc_step'").fetchall():
        chapter, _, n = key.rpartition("-")
        got, last = labs.get((uid, chapter), (set(), 0.0))
        labs[uid, chapter] = (got | {n}, max(last, at))
    keys = soc.keys()
    for (uid, chapter), (got, last) in labs.items():
        steps = {n for n in keys.get(chapter, {}) if n != "m"}
        if steps and steps <= got:
            con.execute("INSERT OR IGNORE INTO results (user_id, kind, key, passed, detail, created_at) VALUES (?, 'soc_submit', ?, 1, ?, ?)",
                        (uid, chapter, '{"msg": false}', last))


MIGRATIONS = [_v1, _v2, _v3]


def connect() -> sqlite3.Connection:
    if pg:
        return pg.Con()  # type: ignore[return-value]  # answers to the same calls
    # check_same_thread off: FastAPI runs the dependency and the route on different threads.
    con = sqlite3.connect(settings.db_path, check_same_thread=False)
    con.row_factory = sqlite3.Row
    return con


def where() -> str:
    """Which database this is, for the scripts to say. Never the password."""
    return f"Postgres at {psycopg.conninfo.conninfo_to_dict(settings.database_url).get('host')}" if pg else f"the file {settings.db_path}"


def migrate() -> int:
    """Bring the file to the newest schema. Returns the version it ends at."""
    if pg:
        return pg.migrate()
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(settings.db_path, isolation_level=None)  # explicit transactions: DDL rolls back with the step
    try:
        con.execute("PRAGMA journal_mode=WAL")  # stored in the file, so set once here
        # BEGIN IMMEDIATE first, then read the version: two processes starting together cannot both run a step.
        con.execute("BEGIN IMMEDIATE")
        have = con.execute("PRAGMA user_version").fetchone()[0]
        con.execute("COMMIT")
        if have < len(MIGRATIONS) and con.execute("SELECT count(*) FROM sqlite_master WHERE name = 'users'").fetchone()[0]:
            # An existing file is about to change shape: keep a copy beside it first.
            aside = sqlite3.connect(f"{settings.db_path}.before-v{len(MIGRATIONS)}.bak")
            con.backup(aside)
            aside.close()
        for n in range(have, len(MIGRATIONS)):
            con.execute("BEGIN IMMEDIATE")
            try:
                if con.execute("PRAGMA user_version").fetchone()[0] > n:  # another process got there first
                    con.execute("COMMIT")
                    continue
                MIGRATIONS[n](con)
                con.execute(f"PRAGMA user_version = {n + 1}")
                con.execute("COMMIT")
            except BaseException:
                con.execute("ROLLBACK")
                raise
            log.info("Database migrated to version %s", n + 1)
        return con.execute("PRAGMA user_version").fetchone()[0]
    finally:
        con.close()


def user_tables(con: sqlite3.Connection) -> list[str]:
    """Every table with a user_id column."""
    if pg:
        return pg.user_tables(con)
    names = [t for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'").fetchall()]
    return [t for t in names if any(c[1] == "user_id" for c in con.execute(f'PRAGMA table_info("{t}")'))]


def get_db():
    """Commits when the route returns, rolls back when it raises. A route that must keep a write through its own
    error (a counted wrong code) commits it itself before raising."""
    con = connect()
    try:
        yield con
        con.commit()
    finally:
        con.close()
