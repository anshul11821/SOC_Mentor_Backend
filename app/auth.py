"""Sign-up (one step, or with an emailed code), sign-in, sign-out, forgotten password, and the profile.

Emailed codes: six digits, stored only as a keyed hash, good for ten minutes and five guesses. The guess count is a
column, raised in one UPDATE and committed before the comparison, so parallel guesses cannot each get a free try and a
restart does not hand out five more.
"""

from __future__ import annotations

import hmac
import re
import secrets
import sqlite3
import time

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app import core, db
from app.config import settings
from app.core import Db
from app.programme import PROFILE_FIELDS, me_out

router = APIRouter(prefix="/auth", dependencies=[Depends(core.auth_limit)])

MAX_FAILS, FAIL_WINDOW = 10, 15 * 60  # wrong passwords for one email, whatever address they come from
CODE_ATTEMPTS = 5
CODES_PER_HOUR_EMAIL, CODES_PER_HOUR_IP = 5, 20
EXISTS = "An account with this email already exists. Sign in, or reset your password."
NO_PENDING = "No sign-up is waiting for this email. Start again."
BAD_RESET = "That reset code is wrong or has expired."

Email = Field(max_length=254)
Password = Field(max_length=core.PASSWORD_MAX)


class SignUp(BaseModel):
    email: str = Email
    name: str = Field(max_length=200)
    password: str = Password
    terms_version: str | None = Field(default=None, max_length=32)


class SignIn(BaseModel):
    email: str = Email
    password: str = Password


class Start(BaseModel):
    email: str = Email
    password: str = Password
    terms_version: str | None = Field(default=None, max_length=32)


class EmailIn(BaseModel):
    email: str = Email


class CodeIn(BaseModel):
    email: str = Email
    code: str = Field(max_length=12)


class ResetIn(CodeIn):
    new_password: str = Password


class LogoutIn(BaseModel):
    everywhere: bool = False


class ProfileIn(BaseModel):
    """Every field optional here; the two routes that take it say which they require."""
    name: str | None = Field(default=None, max_length=80)
    first_name: str | None = Field(default=None, max_length=80)
    last_name: str | None = Field(default=None, max_length=80)
    country: str | None = Field(default=None, max_length=100)
    city: str | None = Field(default=None, max_length=100)
    phone: str | None = Field(default=None, max_length=32)
    qualification: str | None = Field(default=None, max_length=128)
    linkedin: str | None = Field(default=None, max_length=300)
    timezone: str | None = Field(default=None, max_length=64)
    terms_version: str | None = Field(default=None, max_length=32)


# ── Emailed codes ────────────────────────────────────────────────────────────────────────────────────────────────────

def _limit_codes(request: Request, email: str) -> None:
    """A code costs a message and is what a guesser needs: capped per email and per address, per hour, whether or not
    the account exists (so the cap says nothing about who has one)."""
    core.hit(f"code-email:{email}", CODES_PER_HOUR_EMAIL, 3600, "Too many codes requested for this email. Try again in an hour.")
    core.hit(f"code-ip:{core.client_ip(request)}", CODES_PER_HOUR_IP, 3600, "Too many codes requested from this address. Try again in an hour.")


def _new_code(con: sqlite3.Connection, purpose: str, email: str, pw: str | None = None, terms: str | None = None) -> str:
    """Make and store a code for (purpose, email), replacing any earlier one and its guess count."""
    code = f"{secrets.randbelow(10**6):06d}"
    con.execute("INSERT INTO email_codes (purpose, email, code_hash, pw, terms_version, expires_at, attempts) VALUES (?, ?, ?, ?, ?, ?, 0) "
                "ON CONFLICT (purpose, email) DO UPDATE SET code_hash = excluded.code_hash, pw = coalesce(excluded.pw, email_codes.pw), "
                "terms_version = coalesce(excluded.terms_version, email_codes.terms_version), expires_at = excluded.expires_at, attempts = 0",
                (purpose, email, core.keyed_hash("code", purpose, email, code), pw, terms, time.time() + core.CODE_MINUTES * 60))
    con.commit()  # the code must exist even if sending then fails, so "resend" has something to resend
    return code


def _dev(code: str) -> dict:
    """Console mode only (no mail provider, never production): the code rides back so the flow can be used locally."""
    return {"dev_code": code} if settings.email_console and not settings.is_production else {}


def _send(email: str, code: str, purpose: str) -> dict:
    try:
        core.email_code(email, code, purpose)
    except core.EmailFailed as x:
        raise HTTPException(status_code=502, detail="We could not send the email right now. Try again.") from x
    return _dev(code)


def _guess(con: sqlite3.Connection, purpose: str, email: str, code: str) -> bool:
    """Count one guess, then compare. False for a wrong code and for a dead one (guesses used up)."""
    row = con.execute("UPDATE email_codes SET attempts = attempts + 1 WHERE purpose = ? AND email = ? AND attempts < ? RETURNING code_hash",
                      (purpose, email, CODE_ATTEMPTS)).fetchone()
    con.commit()  # the count stands whatever happens next
    return bool(row) and hmac.compare_digest(row[0], core.keyed_hash("code", purpose, email, code.strip()))


def _exists(con: sqlite3.Connection, email: str) -> bool:
    return bool(con.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone())


def _create(con: sqlite3.Connection, email: str, name: str, pw_hash: str, verified: bool, terms: str | None) -> int:
    try:
        return con.execute("INSERT INTO users (email, name, pw, created_at, email_verified, terms_version, terms_accepted_at) VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING id",
                           (email, name, pw_hash, time.time(), verified, terms, time.time() if terms else None)).fetchone()[0]
    except db.DUPLICATE as x:
        raise HTTPException(status_code=409, detail="An account with this email already exists. Sign in instead.") from x


# ── Sign-up ──────────────────────────────────────────────────────────────────────────────────────────────────────────

@router.post("/signup")
def signup(body: SignUp, con: sqlite3.Connection = Db) -> dict:
    """One step, no code: for local use. Off wherever EMAIL_VERIFICATION is on (production requires it on)."""
    if settings.email_verification:
        raise HTTPException(status_code=403, detail="Confirm your email to sign up.")
    email, name = core.clean_email(body.email), body.name.strip()[:80]
    if not name:
        raise HTTPException(status_code=422, detail="Enter your name.")
    core.check_new_password(body.password)
    uid = _create(con, email, name, core.hash_password(body.password), False, body.terms_version)
    first, _, last = name.partition(" ")
    con.execute("UPDATE users SET first_name = ?, last_name = ? WHERE id = ?", (first, last.strip() or None, uid))
    return {"access_token": core.make_token(uid, 0)}


@router.post("/signup/start", status_code=202)
def signup_start(body: Start, request: Request, con: sqlite3.Connection = Db) -> dict:
    email = core.clean_email(body.email)
    core.check_new_password(body.password)
    _limit_codes(request, email)
    if _exists(con, email):
        # ponytail: says the account exists, as GRC Mentor does: a usable sign-up traded for email enumeration
        # (rate limited above). Return a silent 202 instead if that trade stops being worth it.
        raise HTTPException(status_code=409, detail=EXISTS)
    code = _new_code(con, "signup", email, core.hash_password(body.password), body.terms_version)
    return {"message": "We sent a 6-digit code to your email.", "email": email} | _send(email, code, "signup")


@router.post("/signup/resend", status_code=202)
def signup_resend(body: EmailIn, request: Request, con: sqlite3.Connection = Db) -> dict:
    email = core.clean_email(body.email)
    _limit_codes(request, email)
    if _exists(con, email):
        raise HTTPException(status_code=409, detail=EXISTS)
    if not con.execute("SELECT 1 FROM email_codes WHERE purpose = 'signup' AND email = ?", (email,)).fetchone():
        raise HTTPException(status_code=404, detail=NO_PENDING)
    code = _new_code(con, "signup", email)
    return {"message": "We sent a 6-digit code to your email.", "email": email} | _send(email, code, "signup")


@router.post("/signup/verify")
def signup_verify(body: CodeIn, con: sqlite3.Connection = Db) -> dict:
    email = core.clean_email(body.email)
    row = con.execute("SELECT pw, terms_version, expires_at, attempts FROM email_codes WHERE purpose = 'signup' AND email = ?", (email,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=NO_PENDING)
    if row["expires_at"] < time.time():
        raise HTTPException(status_code=400, detail="That code has expired. Ask for a new one.")
    if row["attempts"] >= CODE_ATTEMPTS:
        raise HTTPException(status_code=400, detail="Too many wrong codes. Ask for a new one.")
    if not _guess(con, "signup", email, body.code):
        raise HTTPException(status_code=400, detail="That code is not right.")
    # The name is the mailbox name until /auth/signup/profile gives the real one.
    uid = _create(con, email, email.split("@")[0][:80], row["pw"], True, row["terms_version"])
    con.execute("DELETE FROM email_codes WHERE email = ?", (email,))
    return {"access_token": core.make_token(uid, 0), "message": "Email confirmed. Account created."}


# ── Profile ──────────────────────────────────────────────────────────────────────────────────────────────────────────

_PHONE = re.compile(r"\+?[0-9][0-9 \-]*")
_LINKEDIN = re.compile(r"https?://([a-z]{2,3}\.)?linkedin\.com/(in|pub)/[\w\-%.]+/?", re.IGNORECASE)


def save_profile(con: sqlite3.Connection, user: dict, body: ProfileIn, complete: bool = False) -> dict:
    """Write the fields that were sent. "" clears an optional one. Returns the account as GET /me gives it."""
    sent = {k: v.strip() for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
    if "name" in sent and "first_name" not in sent and "last_name" not in sent:  # the first release's one-field form
        sent["first_name"], _, sent["last_name"] = sent["name"].partition(" ")
    new = {f: sent[f] or None for f in PROFILE_FIELDS if f in sent}
    merged = {f: new.get(f, user[f]) for f in PROFILE_FIELDS}
    if complete and not (merged["first_name"] and merged["last_name"] and merged["country"]):
        raise HTTPException(status_code=422, detail="Enter your first name, last name and country.")
    if ("first_name" in new or "last_name" in new) and not merged["first_name"]:
        raise HTTPException(status_code=422, detail="Enter your name.")
    if new.get("phone") and not (_PHONE.fullmatch(new["phone"]) and 6 <= sum(c.isdigit() for c in new["phone"]) <= 20):
        raise HTTPException(status_code=422, detail="Enter a phone number of 6 to 20 digits.")
    if new.get("linkedin") and not _LINKEDIN.fullmatch(new["linkedin"]):
        raise HTTPException(status_code=422, detail="Enter your LinkedIn profile address (https://www.linkedin.com/in/...).")
    if new.get("timezone") and not re.fullmatch(r"[A-Za-z0-9_+\-/]+", new["timezone"]):
        raise HTTPException(status_code=422, detail="Choose a time zone from the list.")
    if "first_name" in new or "last_name" in new:
        new["name"] = " ".join(x for x in (merged["first_name"], merged["last_name"]) if x)[:80]
    if complete:
        new["is_profile_complete"] = 1
    terms = sent.get("terms_version")
    if terms and terms != user["terms_version"]:
        new["terms_version"], new["terms_accepted_at"] = terms, time.time()
    if new:  # column names come from PROFILE_FIELDS and the literals above, never from the request
        con.execute(f"UPDATE users SET {', '.join(f'{k} = ?' for k in new)} WHERE id = ?", (*new.values(), user["id"]))
    from app import orgs, queues  # here, not at the top: both import this module's neighbours
    return me_out(user | new) | {"tutor": settings.tutor_enabled} | orgs.brief(con, user["id"], queues.public())


@router.post("/signup/profile")
def signup_profile(body: ProfileIn, user: dict = Depends(core.current_user), con: sqlite3.Connection = Db) -> dict:
    return save_profile(con, user, body, complete=True)


# ── Sign-in, sign-out, forgotten password ────────────────────────────────────────────────────────────────────────────

def check_login(con: sqlite3.Connection, email: str, password: str, detail: str, admin: bool = False) -> sqlite3.Row:
    """The account for these credentials, or 401 with one message whatever was wrong (and 429 after ten wrong)."""
    email = email.strip().lower()
    key = f"login-fail:{email}"
    core.blocked(key, MAX_FAILS, FAIL_WINDOW, "Too many failed sign-ins. Try again in 15 minutes.")
    row = con.execute("SELECT id, pw, role, token_version FROM users WHERE email = ?", (email,)).fetchone()
    if not core.verify_password(password, row["pw"] if row else None) or (admin and row["role"] != "admin"):
        core.record(key)
        raise HTTPException(status_code=401, detail=detail)
    core.clear(key)
    return row


@router.post("/login")
def login(body: SignIn, con: sqlite3.Connection = Db) -> dict:
    # ponytail: an account whose email was never confirmed (made with verification off) still signs in; /me says
    # email_verified false. Where verification is on, every account was confirmed when it was made.
    row = check_login(con, body.email, body.password, "The email or password is wrong.")
    return {"access_token": core.make_token(row["id"], row["token_version"])}


@router.post("/logout")
def logout(request: Request, body: LogoutIn | None = None, user: dict = Depends(core.current_user), con: sqlite3.Connection = Db) -> dict:
    c = request.state.claims
    if body and body.everywhere:
        core.revoke_all(con, user["id"])
    elif c.get("jti"):
        con.execute("DELETE FROM revoked_tokens WHERE exp < ?", (time.time(),))  # they have expired by themselves
        con.execute("INSERT OR IGNORE INTO revoked_tokens (jti, exp) VALUES (?, ?)", (c["jti"], c["exp"]))
    else:  # a token from before tokens carried an id: the only way to end it is to end them all
        core.revoke_all(con, user["id"])
    return {"ok": True}


@router.post("/password/forgot", status_code=202)
def password_forgot(body: EmailIn, request: Request, background: BackgroundTasks, con: sqlite3.Connection = Db) -> dict:
    """Always the same answer, whether or not the account exists. The message goes out after the response, so a
    known address does not answer more slowly than an unknown one, and a failed send looks the same as no account."""
    email = core.clean_email(body.email)
    _limit_codes(request, email)
    out = {"message": "If an account exists for this email, we sent a reset code."}
    if _exists(con, email):
        code = _new_code(con, "reset", email)
        background.add_task(core.send_quietly_code, email, code, "reset")
        out |= _dev(code)
    return out


@router.post("/password/reset")
def password_reset(body: ResetIn, con: sqlite3.Connection = Db) -> dict:
    email = core.clean_email(body.email)
    core.check_new_password(body.new_password)
    row = con.execute("SELECT expires_at FROM email_codes WHERE purpose = 'reset' AND email = ?", (email,)).fetchone()
    user = con.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
    if not row or not user or row["expires_at"] < time.time() or not _guess(con, "reset", email, body.code):
        raise HTTPException(status_code=400, detail=BAD_RESET)
    # A reset means the old password may be known to someone else: every older token dies. Typing the emailed code
    # also proves the mailbox, so the address now counts as confirmed.
    con.execute("UPDATE users SET pw = ?, email_verified = 1, token_version = token_version + 1 WHERE id = ?",
                (core.hash_password(body.new_password), user["id"]))
    con.execute("DELETE FROM email_codes WHERE purpose = 'reset' AND email = ?", (email,))
    core.clear(f"login-fail:{email}")
    return {"access_token": core.token_for(con, user["id"])}
