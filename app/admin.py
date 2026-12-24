"""The admin screens' API. Every route but the login needs an account whose role is admin; the role is read from the
database on each request, so taking it away applies at once. The first admin is made with scripts/make_admin.py.
"""

from __future__ import annotations

import sqlite3
import time
from collections import Counter
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field

from app import core, programme, soc
from app.auth import check_login
from app.config import settings
from app.core import Db, require_admin

login_router = APIRouter(prefix="/admin", dependencies=[Depends(core.auth_limit)])
router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])

STATUSES = ("open", "closed")


class LoginIn(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=core.PASSWORD_MAX)


class RoleIn(BaseModel):
    role: str = Field(max_length=20)


class StatusIn(BaseModel):
    status: str = Field(max_length=20)


@login_router.post("/login")
def admin_login(body: LoginIn, con: sqlite3.Connection = Db) -> dict:
    """One message whether the email is unknown, the password wrong or the account not an admin, so the reply never
    says which accounts exist or which are privileged."""
    row = check_login(con, body.email, body.password, "Invalid admin credentials.", admin=True)
    return {"access_token": core.make_token(row["id"], row["token_version"], core.ADMIN_TOKEN_MINUTES),
            "expires_minutes": core.ADMIN_TOKEN_MINUTES}


def _labs(con: sqlite3.Connection, user_ids: list[int] | None = None) -> dict[int, dict[str, dict]]:
    """user -> chapter -> lab summary, for the tasks each has work in. The extra tasks are left out: they count in no total.
    ponytail: reads every answered step of those users and sums in Python. Fine for thousands of learners; keep a
    per-lab result row if the overview gets slow."""
    chs = soc.content()["chapters"]
    out = {uid: {ch: programme.lab(ch, r) for ch in r if not ch.startswith("_") and not soc.is_extra(chs.get(ch))} for uid, r in programme.all_rows(con, user_ids).items()}
    return {uid: chs for uid, chs in out.items() if chs}


def _user(con: sqlite3.Connection, user_id: int) -> dict:
    row = con.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="User not found.")
    return dict(row)


@router.get("/overview")
def overview(days: int = Query(default=30, ge=1, le=365), con: sqlite3.Connection = Db) -> dict:
    one = lambda q, *a: con.execute(q, a).fetchone()[0]  # noqa: E731
    now = time.time()
    labs = _labs(con)
    done = [lab for chs in labs.values() for lab in chs.values() if lab["submitted"]]
    passed = sum(lab["passed"] for lab in done)
    since = now - days * 86400
    new = {uid for (uid,) in con.execute("SELECT id FROM users WHERE role != 'admin' AND created_at >= ?", (since,))}
    return {
        "learners": one("SELECT count(*) FROM users WHERE role != 'admin'"),
        "active_7d": one("SELECT count(DISTINCT user_id) FROM results WHERE created_at >= ?", now - 7 * 86400),
        "labs_completed": len(done), "labs_passed": passed,
        "pass_rate": round(passed * 100 / len(done), 1) if done else None,
        "certificates_issued": one("SELECT count(*) FROM certificates"),
        "open_issues": one("SELECT count(*) FROM feedback WHERE status = 'open'"),
        "tutor_questions": one("SELECT count(*) FROM tutor_usage"),
        "funnel": {"days": days,
                   "visits": dict(con.execute("SELECT page, sum(visits) FROM visits WHERE day >= ? GROUP BY page", (time.strftime("%Y-%m-%d", time.gmtime(since)),)).fetchall()),
                   "signups": len(new), "started": len(new & labs.keys()),
                   "passed_a_lab": sum(any(lab["passed"] for lab in labs[u].values()) for u in new & labs.keys()),
                   "certified": one("SELECT count(DISTINCT c.user_id) FROM certificates c JOIN users u ON u.id = c.user_id "
                                    "WHERE u.role != 'admin' AND u.created_at >= ?", since)},
    }


_SORTS = {"created_at": "u.created_at", "email": "u.email", "name": "lower(u.name)", "last_active": "last_active"}


@router.get("/users")
def users(q: str = Query(default="", max_length=100), sort: Literal["created_at", "email", "name", "last_active"] = "created_at",
          order: Literal["asc", "desc"] = "desc", page: int = Query(default=1, ge=1, le=100000),
          page_size: int = Query(default=50, ge=1, le=200), con: sqlite3.Connection = Db) -> dict:
    like = "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    where = "WHERE u.email LIKE ? ESCAPE '\\' OR u.name LIKE ? ESCAPE '\\'"
    total = con.execute(f"SELECT count(*) FROM users u {where}", (like, like)).fetchone()[0]
    # The ORDER BY text comes from _SORTS and the two literals, never from the request.
    rows = [dict(r) for r in con.execute(
        "SELECT u.id, u.email, u.name, u.role, u.email_verified, u.is_profile_complete, u.country, u.created_at, "
        "(SELECT max(created_at) FROM results r WHERE r.user_id = u.id) AS last_active, "
        "(SELECT count(*) FROM certificates c WHERE c.user_id = u.id) AS certificates "
        f"FROM users u {where} ORDER BY {_SORTS[sort]} {order.upper()} NULLS {'FIRST' if order == 'asc' else 'LAST'}, u.id LIMIT ? OFFSET ?",
        (like, like, page_size, (page - 1) * page_size))]
    labs = _labs(con, [r["id"] for r in rows]) if rows else {}
    for r in rows:
        mine = labs.get(r["id"], {}).values()
        r |= {"email_verified": bool(r["email_verified"]), "is_profile_complete": bool(r["is_profile_complete"]),
              "labs_done": sum(lab["submitted"] for lab in mine), "labs_passed": sum(lab["passed"] for lab in mine)}
    return {"total": total, "page": page, "page_size": page_size, "users": rows}


@router.get("/users/{user_id}")
def user_detail(user_id: int, con: sqlite3.Connection = Db) -> dict:
    u = _user(con, user_id)
    return {"user": programme.me_out(u), "chapters": programme.record(con, user_id)["chapters"],
            "certificates": [c for c in programme.certs(con, user_id) if c["earned"]],
            "feedback": [dict(r) for r in con.execute("SELECT id, note, page, status, created_at FROM feedback WHERE user_id = ? ORDER BY id DESC", (user_id,))],
            "tutor_used": con.execute("SELECT count(*) FROM tutor_usage WHERE user_id = ?", (user_id,)).fetchone()[0]}


@router.patch("/users/{user_id}/role")
def set_role(user_id: int, body: RoleIn, admin: dict = Depends(require_admin), con: sqlite3.Connection = Db) -> dict:
    if body.role not in ("user", "admin"):
        raise HTTPException(status_code=422, detail="Role must be 'user' or 'admin'.")
    u = _user(con, user_id)
    if u["id"] == admin["id"] and body.role != "admin":  # the one change that can lock the last admin out
        raise HTTPException(status_code=409, detail="You can't remove your own admin access.")
    con.execute("UPDATE users SET role = ? WHERE id = ?", (body.role, user_id))
    return {"id": user_id, "role": body.role}


@router.delete("/users/{user_id}", status_code=204)
def delete_user(user_id: int, admin: dict = Depends(require_admin), con: sqlite3.Connection = Db) -> Response:
    u = _user(con, user_id)
    if u["id"] == admin["id"]:
        raise HTTPException(status_code=409, detail="You can't delete your own account.")
    programme.delete_account(con, user_id, u["email"])
    return Response(status_code=204)


@router.post("/users/{user_id}/labs/{chapter}/reset")
def reset_lab(user_id: int, chapter: str, con: sqlite3.Connection = Db) -> dict:
    """A support action: clears the task's answers, Inbox reply and submission, submitted or not, so the learner can
    work it again. Not counted as their restart, and the task stays open to them."""
    _user(con, user_id)
    if chapter not in soc.content()["chapters"]:
        raise HTTPException(status_code=404, detail="Unknown chapter")
    programme.reset_lab(con, user_id, chapter, count=False)
    r = programme.rows(con, user_id)
    return {"lab": programme.lab(chapter, r), "tries": r["_tries"].get(chapter, 0)}


# ── Problem reports ──────────────────────────────────────────────────────────────────────────────────────────────────

_FEEDBACK = ("SELECT f.id, f.user_id, coalesce(u.email, '(deleted account)') AS email, coalesce(u.name, '') AS name, f.note, f.page, "
             "f.screenshot IS NOT NULL AS has_screenshot, f.status, f.created_at{extra} FROM feedback f LEFT JOIN users u ON u.id = f.user_id ")


def _report(con: sqlite3.Connection, feedback_id: int, extra: str = "") -> dict:
    row = con.execute(_FEEDBACK.format(extra=extra) + "WHERE f.id = ?", (feedback_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Report not found.")
    return dict(row) | {"has_screenshot": bool(row["has_screenshot"])}


@router.get("/feedback")
def list_feedback(status: str | None = Query(default=None, max_length=20), con: sqlite3.Connection = Db) -> list[dict]:
    """Newest first, without the pictures: the list would be megabytes otherwise."""
    where, args = ("WHERE f.status = ? ", (status,)) if status in STATUSES else ("", ())
    return [dict(r) | {"has_screenshot": bool(r["has_screenshot"])}
            for r in con.execute(_FEEDBACK.format(extra="") + where + "ORDER BY f.id DESC LIMIT 1000", args)]


@router.get("/feedback/{feedback_id}")
def get_feedback(feedback_id: int, con: sqlite3.Connection = Db) -> dict:
    return _report(con, feedback_id, ", f.screenshot")


@router.patch("/feedback/{feedback_id}")
def set_feedback_status(feedback_id: int, body: StatusIn, con: sqlite3.Connection = Db) -> dict:
    if body.status not in STATUSES:
        raise HTTPException(status_code=422, detail="Unknown status.")
    _report(con, feedback_id)
    con.execute("UPDATE feedback SET status = ? WHERE id = ?", (body.status, feedback_id))
    return _report(con, feedback_id)


@router.delete("/feedback/{feedback_id}", status_code=204)
def delete_feedback(feedback_id: int, con: sqlite3.Connection = Db) -> Response:
    _report(con, feedback_id)
    con.execute("DELETE FROM feedback WHERE id = ?", (feedback_id,))
    return Response(status_code=204)


# ── Content and the study assistant's log ────────────────────────────────────────────────────────────────────────────

@router.get("/content")
def content() -> dict:
    """What is published, from the learner's copy of the content: it holds no answer, so none can be returned."""
    c, ids = soc.content(), soc.task_ids()
    return {"pass_mark": soc.PASS_MARK, "chapters": [
        {k: ch.get(k) for k in ("id", "volume", "n", "tier", "week", "title")}
        | {"extra": soc.is_extra(ch), "task_id": ids[cid], "task_title": (ch.get("task") or {}).get("title"), "has_message": bool((ch.get("task") or {}).get("msg")),
           "lab_title": ch["lab"]["title"], "sections": len(ch.get("read") or []), "steps": len(ch["lab"]["steps"]),
           "points": sum(s.get("pts", 0) for s in ch["lab"]["steps"]), "kinds": dict(Counter(s["kind"] for s in ch["lab"]["steps"]))}
        for cid in c["order"] for ch in [c["chapters"][cid]]]}


@router.get("/tutor")
def tutor_log(limit: int = Query(default=100, ge=1, le=1000), con: sqlite3.Connection = Db) -> dict:
    total, p, c = con.execute("SELECT count(*), coalesce(sum(prompt_tokens), 0), coalesce(sum(completion_tokens), 0) FROM tutor_usage").fetchone()
    return {"enabled": settings.tutor_enabled, "model": settings.tutor_model, "allowance": settings.tutor_allowance,
            "total": total, "prompt_tokens": p, "completion_tokens": c,
            "questions": [dict(r) for r in con.execute(
                "SELECT t.id, t.user_id, coalesce(u.email, '(deleted account)') AS email, t.chapter, t.step, t.question, t.model, "
                "t.prompt_tokens, t.completion_tokens, t.created_at FROM tutor_usage t LEFT JOIN users u ON u.id = t.user_id "
                "ORDER BY t.id DESC LIMIT ?", (limit,))]}
