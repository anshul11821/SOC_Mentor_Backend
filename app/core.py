"""What every route file shares: password hashing and the password rule, sign-in tokens, who the caller is,
rate limits, and email.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import sqlite3
import time
from collections import defaultdict, deque
from html import escape

import httpx
import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import settings
from app.db import get_db

log = logging.getLogger("uvicorn.error")

# The connection every route takes. scope="function": the commit lands before the response is sent, so the request a
# browser makes straight after (sign up, then GET /me) always sees the write.
Db = Depends(get_db, scope="function")

# ── Passwords ────────────────────────────────────────────────────────────────────────────────────────────────────────

PASSWORD_MIN, PASSWORD_MAX = 10, 200
PASSWORD_POLICY_MESSAGE = "Password must be at least 10 characters and include uppercase, lowercase, a digit, and a symbol."
EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def check_new_password(password: str) -> None:
    """The rule for a password being SET. Signing in never applies it, so older, shorter passwords still work."""
    if not PASSWORD_MIN <= len(password) <= PASSWORD_MAX or not all(
            re.search(p, password) for p in (r"[A-Z]", r"[a-z]", r"\d", r"[^A-Za-z0-9]")):
        raise HTTPException(status_code=422, detail=PASSWORD_POLICY_MESSAGE)


def clean_email(email: str) -> str:
    email = email.strip().lower()
    if not EMAIL_RE.fullmatch(email) or len(email) > 254:
        raise HTTPException(status_code=422, detail="Enter a valid email address.")
    return email


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    return salt.hex() + "$" + hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1).hex()


# Compared against when the email is unknown, so an unknown account takes as long to refuse as a wrong password.
_DUMMY = hash_password(secrets.token_hex(16))


def verify_password(password: str, stored: str | None) -> bool:
    salt, _, _ = (stored or _DUMMY).partition("$")
    try:
        ok = hmac.compare_digest(hash_password(password[:PASSWORD_MAX], bytes.fromhex(salt)), stored or _DUMMY)
    except ValueError:
        return False
    return ok and stored is not None


def keyed_hash(*parts: str) -> str:
    """HMAC of the parts under the server secret: for emailed codes and certificate ids. Compare with hmac.compare_digest."""
    return hmac.new(settings.secret.encode(), "\x1f".join(parts).encode(), hashlib.sha256).hexdigest()


# ── Tokens ───────────────────────────────────────────────────────────────────────────────────────────────────────────
# ponytail: one bearer token in the Authorization header, no refresh cookie. It carries the account's token_version
# (a password change, a reset or "sign out everywhere" raises it, so every older token dies) and a jti (signing out
# lists that one token in revoked_tokens until it would have expired). Upgrade path, as GRC Mentor does it: a 15-minute
# access token plus a rotating refresh token in an HttpOnly Secure cookie, with a refresh_tokens table.

TOKEN_DAYS = 7
ADMIN_TOKEN_MINUTES = 8 * 60


def make_token(user_id: int, token_version: int, minutes: int = TOKEN_DAYS * 24 * 60) -> str:
    return jwt.encode({"sub": str(user_id), "tv": token_version, "jti": secrets.token_hex(8),
                       "exp": int(time.time()) + minutes * 60}, settings.secret, algorithm="HS256")


def token_for(con: sqlite3.Connection, user_id: int, minutes: int = TOKEN_DAYS * 24 * 60) -> str:
    return make_token(user_id, con.execute("SELECT token_version FROM users WHERE id = ?", (user_id,)).fetchone()[0], minutes)


def revoke_all(con: sqlite3.Connection, user_id: int) -> None:
    con.execute("UPDATE users SET token_version = token_version + 1 WHERE id = ?", (user_id,))


def _claims(cred: HTTPAuthorizationCredentials | None) -> dict:
    try:
        c = jwt.decode(cred.credentials if cred else "", settings.secret, algorithms=["HS256"], options={"require": ["exp", "sub"]})
        return c | {"sub": int(c["sub"])}
    except (jwt.PyJWTError, KeyError, ValueError, TypeError) as x:
        raise HTTPException(status_code=401, detail="Sign in again.") from x


def current_user(request: Request, cred: HTTPAuthorizationCredentials | None = Depends(HTTPBearer(auto_error=False)),
                 con: sqlite3.Connection = Db) -> dict:
    """The signed-in account, read fresh each request: a role change or a revoked session applies at once."""
    c = _claims(cred)
    row = con.execute("SELECT * FROM users WHERE id = ?", (c["sub"],)).fetchone()
    # A token from before token_version existed has no "tv": it counts as version 0, which is what every account had.
    if not row or row["token_version"] != c.get("tv", 0) or (
            c.get("jti") and con.execute("SELECT 1 FROM revoked_tokens WHERE jti = ?", (c["jti"],)).fetchone()):
        raise HTTPException(status_code=401, detail="Sign in again.")
    request.state.claims = c
    return dict(row)


def require_admin(user: dict = Depends(current_user)) -> dict:
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Admins only.")
    return user


# ── Rate limits ──────────────────────────────────────────────────────────────────────────────────────────────────────
# ponytail: sliding windows in this process's memory. One process only: with N workers every limit is N times looser
# and a restart clears them. Move the counters to a table (or Redis) before running more than one worker. The one limit
# that must survive a restart, wrong guesses at an emailed code, is in the database (email_codes.attempts).

_hits: dict[str, deque] = defaultdict(deque)


def client_ip(request: Request) -> str:
    """The caller's address: the TCP peer, or with TRUST_PROXY_HEADERS the entry our own proxy appended to
    X-Forwarded-For (the last one; anything further left was written by the client)."""
    if settings.trust_proxy_headers:
        parts = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
        if parts:
            return parts[-1]
    return request.client.host if request.client else "unknown"


def _window(key: str, window: float, now: float) -> deque:
    if len(_hits) > 20000:  # bound memory: drop keys idle for over a day (no window here is longer than an hour)
        for k in [k for k, v in _hits.items() if not v or v[-1] < now - 86400]:
            _hits.pop(k, None)
    q = _hits[key]
    while q and q[0] <= now - window:
        q.popleft()
    return q


def hit(key: str, limit: int, window: float, detail: str = "Too many requests. Try again later.") -> None:
    """Count one event for `key`; 429 when it would be past `limit` inside the window."""
    now = time.monotonic()
    q = _window(key, window, now)
    if len(q) >= limit:
        raise HTTPException(status_code=429, detail=detail, headers={"Retry-After": str(int(window - (now - q[0])) + 1)})
    q.append(now)


def blocked(key: str, limit: int, window: float, detail: str) -> None:
    """429 if `key` already has `limit` events in the window, without counting this call."""
    now = time.monotonic()
    q = _window(key, window, now)
    if len(q) >= limit:
        raise HTTPException(status_code=429, detail=detail, headers={"Retry-After": str(int(window - (now - q[0])) + 1)})


def record(key: str) -> None:
    _hits[key].append(time.monotonic())


def clear(key: str) -> None:
    _hits.pop(key, None)


def auth_limit(request: Request) -> None:
    """Dependency for every sign-in, sign-up and reset route: per address, per minute."""
    hit(f"auth:{client_ip(request)}", settings.rate_limit_auth_per_minute, 60, "Too many requests. Try again in a minute.")


# ── Email ────────────────────────────────────────────────────────────────────────────────────────────────────────────

SENDGRID_URL = "https://api.sendgrid.com/v3/mail/send"
CODE_MINUTES = 10


class EmailFailed(Exception):
    pass


def send_email(to: str, subject: str, html: str, reply_to: str | None = None) -> None:
    """One message through SendGrid's HTTPS API. With no SENDGRID_API_KEY (never in production: the start-up check
    refuses) this is console mode: the message is written to the log and every flow still works."""
    if settings.email_console:
        log.info("EMAIL (console mode, not sent) to=%s subject=%s\n%s", to, subject, html)
        return
    body = {"personalizations": [{"to": [{"email": to}]}], "from": {"email": settings.email_from, "name": "SOC Mentor"},
            "subject": subject, "content": [{"type": "text/html", "value": html}]}
    if reply_to:
        body["reply_to"] = {"email": reply_to}
    try:
        r = httpx.post(SENDGRID_URL, json=body, headers={"Authorization": f"Bearer {settings.sendgrid_api_key}"}, timeout=15)
    except httpx.HTTPError as x:
        raise EmailFailed(type(x).__name__) from x
    if r.status_code >= 300:
        log.warning("SendGrid refused a message: %s %s", r.status_code, r.text[:300])  # never the key, never the message
        raise EmailFailed(str(r.status_code))


def send_quietly(*args, **kw) -> None:
    """For mail whose failure must not fail the request (a report is stored; an account is already deleted)."""
    try:
        send_email(*args, **kw)
    except Exception:  # noqa: BLE001
        log.warning("An email could not be sent; the request it belonged to stands", exc_info=True)


def email_code(to: str, code: str, purpose: str) -> None:
    what, subject = {"signup": ("email verification", "Your SOC Mentor verification code"),
                     "reset": ("password reset", "Your SOC Mentor password reset code")}[purpose]
    tail = "<p>If you did not ask for this, you can ignore this email.</p>" if purpose == "reset" else ""
    send_email(to, subject, f"<p>Your {what} code is:</p><h2>{code}</h2><p>This code expires in {CODE_MINUTES} minutes.</p>{tail}")


def send_quietly_code(to: str, code: str, purpose: str) -> None:
    try:
        email_code(to, code, purpose)
    except Exception:  # noqa: BLE001
        log.warning("A %s code could not be sent", purpose, exc_info=True)


def email_account_deleted(to: str) -> None:
    contact = settings.support_email or settings.email_from
    send_quietly(to, "Your SOC Mentor account has been deleted",
                 "<p>Your SOC Mentor account and everything stored with it have been permanently deleted, as you asked: your "
                 "profile, your lab answers and scores, study-assistant questions, problem reports and any certificate. A "
                 "certificate's verification link no longer confirms it.</p><p>This cannot be undone. You are welcome to sign "
                 "up again with this address at any time.</p>"
                 + (f"<p>If you did not ask for this, contact us at {escape(contact)} straight away.</p>" if contact else ""))


def email_report(learner: str, note: str, page: str | None, report_id: int, has_screenshot: bool) -> None:
    """A learner's problem report, to the team. Reply-To is the learner; the picture stays in the admin panel."""
    if settings.support_email:
        send_quietly(settings.support_email, f"Problem report from {learner} (#{report_id})",
                     f"<p><strong>{escape(learner)}</strong> sent a report.</p><p>Page: {escape(page or '(not given)')}</p>"
                     f"<blockquote>{escape(note)}</blockquote><p>Screenshot: {'included (not attached here)' if has_screenshot else 'none'}. "
                     f"The report is in the admin panel, Issues, report #{report_id}.</p>", reply_to=learner)
