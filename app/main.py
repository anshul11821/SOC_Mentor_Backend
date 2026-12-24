"""SOC Mentor API. This file is the app itself: what every response carries, the health checks, and the programme
(the chapter list, one chapter and its task, a lab step's check, the Inbox reply, submitting and restarting a task, the
glossary, the detection library).

  app/config.py     every setting, and the check that makes APP_ENV=production refuse to start
  app/db.py         the SQLite file and its schema steps
  app/core.py       passwords, tokens, who the caller is, rate limits, email
  app/auth.py       sign-up, sign-in, sign-out, forgotten password, profile
  app/account.py    /me, settings, download and delete, certificates, CV, problem reports, page visits
  app/admin.py      /admin/*
  app/tutor.py      the study assistant
  app/programme.py  the record, certificates and CV worked out from answered steps
  app/soc.py        content, answer keys and grading
  app/checks.py     the weekly knowledge checks and the two tier exams
  app/queues.py     the SOC 101 alert triage queues: graded practice, the capstone shift, the L1 triage exam

The contract the web app is built against is docs/API.md; docs/TASKS.md says how a task works.

ponytail: SQLite in one file and one process. Move to Postgres when there is more than one server instance.
ponytail: sign-up is open and free; there is no enrolment or payment. Add it before the programme is sold.
"""

from __future__ import annotations

import functools
import json
import os
import re
import sqlite3
import time
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app import account, admin, auth, checks, core, db, orgs, programme, query, queues, soc, tutor
from app.config import ROOT, settings
from app.core import Db, current_user

db.migrate()  # at import, not in a startup hook: the schema is right before the first request, under any server or test client

# The route map is not for the public: /docs and /openapi.json exist only where DOCS_ENABLED says (off in production).
app = FastAPI(title="SOC Mentor", redoc_url=None, **({} if settings.docs_enabled else {"docs_url": None, "openapi_url": None}))

MAX_BODY, MAX_BODY_QUEUE, MAX_BODY_FEEDBACK = 100_000, 300_000, 4_000_000  # bytes; a queue part carries up to 200 KB of tickets, a problem report a screenshot


def max_body(method: str, path: str) -> int:
    if path == "/me/feedback":
        return MAX_BODY_FEEDBACK
    return MAX_BODY_QUEUE if method == "POST" and re.fullmatch(r"/me/queues/[^/]+/(draft|submit)", path) else MAX_BODY


@app.exception_handler(RequestValidationError)
async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    """FastAPI's default 422 echoes each field's submitted value (`input`), which on sign-in and sign-up is the
    password. Say where and why a field failed; never send the value back. `detail` stays one readable sentence."""
    errors = [{"loc": [x for x in e.get("loc", ()) if isinstance(x, (str, int))], "msg": str(e.get("msg", "")), "type": e.get("type", "")}
              for e in exc.errors()]
    first = errors[0] if errors else {"loc": [], "msg": "The request is not valid."}
    where = ".".join(str(x) for x in first["loc"] if x not in ("body", "query", "path"))
    return JSONResponse(status_code=422, content={"detail": f"{where}: {first['msg']}" if where else first["msg"], "errors": errors})


@app.middleware("http")
async def safety(request: Request, call_next):
    """Refuses an oversized body before reading it, and puts on every response the headers an API that serves only
    JSON should carry. A response derived from someone's credentials is never written to a cache: caches key on the
    URL and ignore Authorization, so GET /me/certificates would otherwise be one learner's page served to the next.
    ponytail: the size check trusts Content-Length; a chunked upload is bounded by the proxy in front (set one there)."""
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > max_body(request.method, request.url.path):
        response = JSONResponse(status_code=413, content={"detail": "That request is too large."})
    else:
        response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    if settings.is_production and settings.hsts_max_age > 0:
        response.headers.setdefault("Strict-Transport-Security", f"max-age={settings.hsts_max_age}; includeSubDomains")
    if request.headers.get("authorization"):
        response.headers["Cache-Control"] = "no-store"
    return response


app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=6)  # a chapter is tens of kilobytes of JSON
# Added last, so it is outermost: a 413 or a 429 still carries the CORS headers and the web app can read its message.
# PATCH and DELETE are for /admin/* only.
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["GET", "POST", "PATCH", "DELETE"],
                   allow_headers=["Authorization", "Content-Type"], expose_headers=["Retry-After"])


@functools.lru_cache(maxsize=1)
def _commit() -> str:
    """Which build is answering: the host's variable, or the checkout's HEAD."""
    sha = os.getenv("GIT_COMMIT") or os.getenv("RENDER_GIT_COMMIT") or ""
    if not sha:
        git = ROOT.parent / ".git"
        try:
            ref = (git / "HEAD").read_text(encoding="utf-8").strip()
            sha = (git / ref.removeprefix("ref: ")).read_text(encoding="utf-8").strip() if ref.startswith("ref: ") else ref
        except OSError:
            return "unknown"
    return sha[:7]


@app.get("/health")
def health() -> dict:
    # "file" on a host without a disk of its own means every account is lost at the next restart: set DATABASE_URL.
    return {"status": "ok", "commit": _commit(), "chapters": len(soc.content()["order"]), "database": "postgres" if db.pg else "file"}


@app.get("/health/ready")
def health_ready():
    """/health plus one query: the process is up AND the database answers. What a deploy check should call."""
    try:
        con = db.connect()
        try:
            con.execute("SELECT count(*) FROM users").fetchone()
        finally:
            con.close()
    except db.ERRORS:
        return JSONResponse(status_code=503, content={"status": "database unavailable"})
    return health()


@app.get("/config")
def config() -> dict:
    """Public: which env-gated features are on, so the web app shows the right sign-up flow and hides what is off."""
    return {"email_verification": settings.email_verification, "tutor": settings.tutor_enabled,
            "email_console": settings.email_console and not settings.is_production, "terms_version": settings.terms_version,
            "password_min": core.PASSWORD_MIN, "pass_mark": soc.PASS_MARK, "support_email": settings.support_email or None}


app.include_router(auth.router)
app.include_router(account.router)
app.include_router(tutor.router)
app.include_router(checks.router)
app.include_router(queues.router)
app.include_router(admin.login_router)
app.include_router(admin.router)


# ── The programme ────────────────────────────────────────────────────────────────────────────────────────────────────

def _chapter(chapter: str) -> dict:
    ch = soc.content()["chapters"].get(chapter)
    if not ch:
        raise HTTPException(status_code=404, detail="Unknown chapter")
    return ch


def _task(chapter: str, user: dict, con: sqlite3.Connection) -> tuple[dict, dict, list[str]]:
    """(the chapter as this learner has it, the learner's rows, the task ids to submit first: [] when this task is
    open). Four tasks are shown under the learner's own client's names (app/orgs.py): every route below reads the
    chapter and its key through orgs.chapter and orgs.keys, never from soc directly."""
    _chapter(chapter)
    r = programme.rows(con, user["id"])
    return orgs.chapter(chapter, r), r, programme.gate(user, r)[chapter]


@app.get("/me/soc")
def get_programme(user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    """Every chapter in order, without its reading or lab data, with the learner's task state. `yours` is "A" or "B"
    on a task shown at the learner's own enterprise or education client, and null on every other. `extra` is true on an
    extra practice task (docs/TASKS.md section 9; none today)."""
    c, r, ids = soc.content(), programme.rows(con, user["id"]), soc.task_ids()
    locked = programme.gate(user, r)
    out = []
    for cid in c["order"]:
        ch, m = orgs.chapter(cid, r), programme.message(cid, r)
        t = ch.get("task") or {}
        out.append({k: ch.get(k) for k in ("id", "volume", "n", "tier", "week", "title", "tenant")}
                   | {"lab_title": ch["lab"]["title"], "lab": programme.lab(cid, r), "tries": r["_tries"].get(cid, 0), "yours": orgs.yours(cid, r), "extra": soc.is_extra(ch)}
                   | programme.task_head(cid, ch, r, ids) | programme.locked_out(locked[cid])
                   | {"owner": t.get("owner"), "hrs": t.get("hrs"),
                      "msg": m["state"] if m and m["state"] != "locked" else "none"})
    return {"pass_mark": soc.PASS_MARK, "chapters": out} | checks.overview(con, user, r) | queues.overview(con, user, r)


@app.get("/me/soc/{chapter}")
def get_chapter(chapter: str, user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    """The chapter and its task, and for each step already answered: the result and the answer it unlocked."""
    ch, r, need = _task(chapter, user, con)
    mine, ks = r.get(chapter, {}), orgs.keys(chapter, r)
    order = soc.content()["order"]
    i = order.index(chapter)
    lab, msg, why = programme.lab(chapter, r), programme.message(chapter, r), programme.submit_why(chapter, r, need)
    return {"chapter": programme.served(ch, msg, bool(need)),
            "results": {n: row | {"reveal": soc.reveal(ks[n])} for n, row in mine.items() if n in ks and n != soc.MSG},
            "lab": lab, "tries": r["_tries"].get(chapter, 0), "message": msg, **programme.locked_out(need),
            "can_submit": not lab["submitted"] and why is None, "submit_why": why, "yours": orgs.yours(chapter, r),
            "prev": order[i - 1] if i else None, "next": order[i + 1] if i + 1 < len(order) else None}


class StepIn(BaseModel):
    answer: Any = None  # its shape depends on the step; soc.grade refuses a wrong one, and the body is capped at MAX_BODY


class PickIn(BaseModel):
    pick: int = Field(ge=0, le=2, strict=True)


def _open_or_409(chapter: str, r: dict, need: list[str]) -> None:
    """Nothing is recorded in a sealed task or a locked one."""
    if chapter in r["_sub"]:
        raise HTTPException(status_code=409, detail=programme.SEALED)
    if need:
        raise HTTPException(status_code=409, detail=programme.submit_first(need))


@app.post("/me/soc/{chapter}/step/{n}")
def post_step(chapter: str, n: int, payload: StepIn, user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    """Checks one lab step. The first answer is the one recorded: a second submission returns the first's result."""
    ch, r, need = _task(chapter, user, con)
    key = orgs.keys(chapter, r).get(str(n))
    if not key:
        raise HTTPException(status_code=404, detail="Unknown step")
    _open_or_409(chapter, r, need)
    if str(n) not in r.get(chapter, {}):
        before = next((m for m in range(1, n) if str(m) not in r.get(chapter, {})), None)
        if before:
            raise HTTPException(status_code=409, detail=f"Answer step {before} first")
        msg = programme.message(chapter, r)
        if msg and msg["state"] != "answered" and msg["hold_step"] == n:
            raise HTTPException(status_code=409, detail=programme.REPLY_FIRST)
        try:
            # The learner's own copy of the step and its key: an answer that names their client's host is marked
            # against a key that names it too, and a typed search runs over the table they were shown.
            g = soc.grade(key, payload.answer, next((s for s in ch["lab"]["steps"] if s["n"] == n), None))
        except soc.BadAnswer as x:
            raise HTTPException(status_code=422, detail=str(x)) from x
        con.execute("INSERT OR IGNORE INTO results (user_id, kind, key, passed, score, detail, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (user["id"], soc.STEP, f"{chapter}-{n}", g["passed"], g["score"], json.dumps(g["detail"]), time.time()))
        r = programme.rows(con, user["id"])
    return {"result": r[chapter][str(n)] | {"reveal": soc.reveal(key)}, "lab": programme.lab(chapter, r),
            "message": programme.message(chapter, r)}


class RunIn(BaseModel):
    q: str = Field(max_length=300)


@app.post("/me/soc/{chapter}/step/{n}/run")
def post_run(chapter: str, n: int, payload: RunIn, user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    """Runs a typed search over a `query` step's own table and returns the indexes of the rows it matches. Records
    nothing and marks nothing, so it can be run as often as the limit allows; the key is never read."""
    ch, _, need = _task(chapter, user, con)
    step = next((s for s in ch["lab"]["steps"] if s["n"] == n and s["kind"] == "query"), None)
    if not step:
        raise HTTPException(status_code=404, detail="Unknown step")
    if need:
        raise HTTPException(status_code=409, detail=programme.submit_first(need))
    core.hit(f"run:{user['id']}", 60, 60, "Too many searches this minute. Wait a moment and run it again.")
    table = soc.step_table(step)
    try:
        rows, error = query.search(payload.q, query.table_rows(table)), None
    except query.QueryError as x:
        rows, error = [], str(x)
    return {"rows": rows, "total": len(table["r"]), "error": error}


@app.post("/me/soc/{chapter}/message")
def post_message(chapter: str, payload: PickIn, user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    """The one reply to the task's Inbox message, checked against the key. A second call returns the first's result."""
    _, r, need = _task(chapter, user, con)
    msg = programme.message(chapter, r)
    if not msg:
        raise HTTPException(status_code=404, detail="This task has no message.")
    if msg["state"] != "answered":
        _open_or_409(chapter, r, need)
        if msg["state"] == "locked":
            raise HTTPException(status_code=409, detail="This message has not arrived yet.")
        key = orgs.keys(chapter, r)[soc.MSG]
        ok = payload.pick == key["ans"]
        con.execute("INSERT OR IGNORE INTO results (user_id, kind, key, passed, score, detail, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (user["id"], soc.STEP, f"{chapter}-{soc.MSG}", ok, float(key["pts"] if ok else 0), json.dumps({"pick": payload.pick}), time.time()))
        r = programme.rows(con, user["id"])
        msg = programme.message(chapter, r)
    return {"result": msg["result"], "lab": programme.lab(chapter, r)}


@app.post("/me/soc/{chapter}/submit")
def post_submit(chapter: str, user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    """Seals the task and releases its score. Submitting twice changes nothing. The task that completes a tier's
    passes is the one that earns its certificate."""
    _, r, need = _task(chapter, user, con)
    if chapter not in r["_sub"]:
        why = programme.submit_why(chapter, r, need)
        if why:
            raise HTTPException(status_code=409, detail=why)
        programme.submit(con, user["id"], chapter)
        r = programme.rows(con, user["id"])
        if programme.lab(chapter, r)["passed"]:
            programme.issue_due(con, user["id"])
    return {"lab": programme.lab(chapter, r), "submitted_at": r["_sub"][chapter]["at"]}


@app.post("/me/soc/{chapter}/reset")
def post_reset(chapter: str, user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    """Starts a submitted task again: its answers, its Inbox reply and its submission are forgotten and the attempt
    is counted. A certificate already issued is not withdrawn.
    ponytail: the lab's data does not change between attempts (no variants yet), so a retry has seen the answers. The
    count is kept so a record can say "passed on attempt 2"; randomised variants are the upgrade."""
    _chapter(chapter)
    core.hit(f"reset:{user['id']}", 60, 3600)
    if chapter not in programme.rows(con, user["id"])["_sub"]:
        raise HTTPException(status_code=409, detail="Submit the task before starting it again.")
    programme.reset_lab(con, user["id"], chapter)
    r = programme.rows(con, user["id"])
    return {"lab": programme.lab(chapter, r), "tries": r["_tries"].get(chapter, 0)}


@app.get("/me/inbox")
def get_inbox(user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    return programme.inbox(programme.rows(con, user["id"]))


@app.get("/glossary")
def get_glossary(user: dict = Depends(current_user)) -> dict:
    return {"terms": soc.glossary()}


@app.get("/me/record")
def get_record(user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    return programme.record(con, user["id"]) | checks.overview(con, user) | queues.overview(con, user)


# ── The detection library: the Sigma rules in backend/detections, read once ──────────────────────────────────────────

_RULES: list[dict] | None = None


@app.get("/library/rules")
def get_rules(user: dict = Depends(current_user)) -> dict:
    global _RULES
    if _RULES is None:
        import yaml

        # Built aside, then set in one go: two first requests at once used to fill the same list, so every rule was there twice.
        rules = []
        for f in sorted(settings.rules_dir.rglob("*.yml")):
            raw = f.read_text(encoding="utf-8")
            y = yaml.safe_load(raw) or {}
            rules.append({"file": f.relative_to(settings.rules_dir).as_posix(), "category": f.parent.name, "raw": raw,
                          "tested": (settings.rules_dir.parent / "tests" / "true_positive" / f"{f.stem}.jsonl").exists(),
                          "falsepositives": [str(x) for x in y.get("falsepositives") or []],
                          "tags": [str(t) for t in y.get("tags") or []], "logsource": y.get("logsource") or {},
                          **{k: str(y.get(k) or "") for k in ("title", "id", "status", "description", "level", "author")}})
        _RULES = rules
    return {"rules": _RULES}
