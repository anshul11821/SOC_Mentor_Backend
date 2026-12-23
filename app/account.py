"""The signed-in learner's own account: who they are, settings, download and delete, certificates, the CV, problem
reports. And the three public reads: a certificate check, a public CV, a page-visit count.
"""

from __future__ import annotations

import sqlite3
import time
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app import checks, core, orgs, programme, queues
from app.auth import ProfileIn, save_profile
from app.config import settings
from app.core import Db, current_user

router = APIRouter()

MAX_SCREENSHOT_CHARS = 3_000_000  # ~2.2 MB of image; the web downscales before sending


class PasswordIn(BaseModel):
    current: str = Field(max_length=core.PASSWORD_MAX)
    new: str = Field(max_length=core.PASSWORD_MAX)


class DeleteIn(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=core.PASSWORD_MAX)


class PublicIn(BaseModel):
    public: bool


class FeedbackIn(BaseModel):
    note: str = Field(min_length=3, max_length=4000)
    page: str | None = Field(default=None, max_length=500)
    screenshot: str | None = None  # data:image/...;base64,...  The route checks its size (and main.py caps the whole body)


class VisitIn(BaseModel):
    page: Literal["landing", "tracks", "signup", "login", "verify", "cv"]


def _check_password(user: dict, password: str) -> None:
    if not core.verify_password(password, user["pw"]):
        raise HTTPException(status_code=403, detail="The password is wrong.")


@router.get("/me")
def me(user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    """The account, and the learner's two clients, enterprise first (`clients` and `drawn`: orgs.brief; the full cards
    are GET /me/clients)."""
    return programme.me_out(user) | {"tutor": settings.tutor_enabled} | orgs.brief(con, user["id"], queues.public())


@router.post("/me/profile")
def post_profile(body: ProfileIn, user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    return save_profile(con, user, body)


@router.post("/me/password")
def post_password(body: PasswordIn, user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    core.hit(f"password:{user['id']}", 10, 3600)  # a stolen token must not get unlimited guesses at the password
    _check_password(user, body.current)
    core.check_new_password(body.new)
    # Every token of the account dies, this one included; the reply carries the one to carry on with.
    con.execute("UPDATE users SET pw = ?, token_version = token_version + 1 WHERE id = ?", (core.hash_password(body.new), user["id"]))
    return {"ok": True, "access_token": core.token_for(con, user["id"])}


@router.get("/me/export")
def get_export(user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    """Everything held about the learner. No password, no answer key, no screenshots (they sent those themselves)."""
    core.hit(f"export:{user['id']}", 10, 3600)
    mine = {ch: steps for ch, steps in programme.rows(con, user["id"]).items() if not ch.startswith("_")}
    return programme.record(con, user["id"]) | {
        "profile": programme.me_out(user),
        "answers": {ch: {n: r["detail"] for n, r in steps.items()} for ch, steps in mine.items()},
        "certificates": [c for c in programme.certs(con, user["id"]) if c["earned"]],
        "feedback": _my_feedback(con, user["id"], 10000),
        "check_attempts": checks.export(con, user["id"]),
        "queue_attempts": queues.export(con, user["id"]),
        "tutor_questions": [dict(r) for r in con.execute(
            "SELECT chapter, step, question, created_at FROM tutor_usage WHERE user_id = ? ORDER BY id", (user["id"],))]}


@router.post("/me/delete")
def post_delete(body: DeleteIn, background: BackgroundTasks, user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    """Deletes the account and everything belonging to it at once. The token alone is not enough: the email typed
    out and the password are needed, so a borrowed laptop cannot erase somebody's record."""
    core.hit(f"delete:{user['id']}", 5, 3600)
    if body.email.strip().lower() != user["email"].lower():
        raise HTTPException(status_code=422, detail="Type the email address of this account to confirm.")
    _check_password(user, body.password)
    if user["role"] == "admin":  # an admin deleting themselves can leave the admin screens with nobody able to sign in
        raise HTTPException(status_code=403, detail="Admin accounts are removed by another admin, not from Settings.")
    programme.delete_account(con, user["id"], user["email"])
    background.add_task(core.email_account_deleted, user["email"])
    return {"ok": True}


# ── Certificates and the CV ──────────────────────────────────────────────────────────────────────────────────────────

@router.get("/me/certificates")
def get_certificates(user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    return {"certificates": programme.certs(con, user["id"])}


@router.get("/verify/{cert_id}")
def verify(cert_id: str, con: sqlite3.Connection = Db) -> dict:
    return programme.verify(con, cert_id[:80])


@router.get("/me/cv")
def get_cv(user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    return programme.cv(con, user) | {"public": bool(user["cv_public"])}


@router.post("/me/cv/public")
def post_cv_public(body: PublicIn, user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    slug = user["cv_slug"]
    if body.public and not slug:  # made once, the first time the CV is shared, and never changed
        slug = programme.new_slug(user["name"])
    con.execute("UPDATE users SET cv_public = ?, cv_slug = ? WHERE id = ?", (body.public, slug, user["id"]))
    return {"public": body.public, "slug": slug, "url": programme.cv_url(slug)}


@router.get("/cv/{slug}")
def get_public_cv(slug: str, con: sqlite3.Connection = Db) -> dict:
    """Public. 404 unless its owner has switched it on. Carries what programme.cv gives: no email, no phone."""
    u = con.execute("SELECT * FROM users WHERE cv_slug = ? AND cv_public = 1", (slug[:80],)).fetchone()
    if not u:
        raise HTTPException(status_code=404, detail="CV not found.")
    return programme.cv(con, dict(u))


# ── Report a problem ─────────────────────────────────────────────────────────────────────────────────────────────────

def _my_feedback(con: sqlite3.Connection, uid: int, limit: int) -> list[dict]:
    return [dict(r) | {"has_screenshot": bool(r["has_screenshot"])} for r in con.execute(
        "SELECT id, note, page, screenshot IS NOT NULL AS has_screenshot, status, created_at FROM feedback "
        "WHERE user_id = ? ORDER BY id DESC LIMIT ?", (uid, limit))]


@router.post("/me/feedback", status_code=201)
def post_feedback(body: FeedbackIn, background: BackgroundTasks, user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    core.hit(f"feedback:{user['id']}", 20, 3600)
    shot = body.screenshot or None
    if shot and not shot.startswith("data:image/"):
        raise HTTPException(status_code=422, detail="Screenshot must be an image.")
    if shot and len(shot) > MAX_SCREENSHOT_CHARS:
        raise HTTPException(status_code=413, detail="That screenshot is too large. Crop it and try again.")
    note = body.note.strip()
    rid = con.execute("INSERT INTO feedback (user_id, note, page, screenshot, created_at) VALUES (?, ?, ?, ?, ?) RETURNING id",
                      (user["id"], note, body.page, shot, time.time())).fetchone()[0]
    # After the response, and never with the picture: the row is the record whether or not the mail goes.
    background.add_task(core.email_report, user["email"], note, body.page, rid, bool(shot))
    return {"ok": True, "id": rid}


@router.get("/me/feedback")
def get_feedback(user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> list[dict]:
    return _my_feedback(con, user["id"], 30)


# ── Page visits ──────────────────────────────────────────────────────────────────────────────────────────────────────

@router.post("/visit", status_code=204)
def post_visit(body: VisitIn, request: Request, con: sqlite3.Connection = Db) -> Response:
    """A number per day and page. No cookie, no address and no id is stored, so there is nothing to consent to.
    ponytail: a script can inflate the count up to the rate limit; use a real analytics tool if it starts to matter."""
    core.hit(f"visit:{core.client_ip(request)}", 30, 60)
    con.execute("INSERT INTO visits (day, page, visits) VALUES (?, ?, 1) "
                "ON CONFLICT (day, page) DO UPDATE SET visits = visits.visits + 1", (time.strftime("%Y-%m-%d", time.gmtime()), body.page))
    return Response(status_code=204)
