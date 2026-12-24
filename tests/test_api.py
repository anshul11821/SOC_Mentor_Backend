"""The API around the programme: settings and the production check, the schema upgrade, accounts and sessions, emailed
codes, certificates, the CV, problem reports, the admin routes, page visits and the study assistant.

A temp database, no network (email and the model call are replaced). Run: python tests/test_api.py
"""
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# A database as the FIRST release left it (two tables, user_version 0), made before the app is imported, so importing
# the app is the upgrade under test.
TMP = tempfile.mkdtemp()
DB = os.path.join(TMP, "t.db")
_salt = bytes(16)
OLD_PW = "old pass"  # 8 characters, no digit: allowed then, not now
_old = sqlite3.connect(DB)
_old.executescript(
    "CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE COLLATE NOCASE, name TEXT NOT NULL, pw TEXT NOT NULL, created_at REAL NOT NULL);"
    "CREATE TABLE results (user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, kind TEXT NOT NULL, key TEXT NOT NULL, "
    "passed INTEGER, score REAL, detail TEXT, created_at REAL NOT NULL, PRIMARY KEY (user_id, kind, key));")
_old.execute("INSERT INTO users VALUES (1, 'old@example.com', 'Old Timer', ?, 1000.0)",
             (_salt.hex() + "$" + hashlib.scrypt(OLD_PW.encode(), salt=_salt, n=2**14, r=8, p=1).hex(),))
_old.execute("INSERT INTO results VALUES (1, 'soc_step', 'V0-C98-1', 1, 0, '{}', 1001.0)")
_old.execute("INSERT INTO results VALUES (1, 'soc_try', 'V1-C99', 1, 2, NULL, 1002.0)")
_old.commit()
_old.close()
os.environ["SOC_DB"] = DB
for _k in ("APP_ENV", "SOC_SECRET", "SENDGRID_API_KEY", "GROQ_API_KEY", "EMAIL_VERIFICATION", "SUPPORT_EMAIL", "TRUST_PROXY_HEADERS"):
    os.environ.pop(_k, None)

import httpx  # noqa: E402
import jwt  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import build_soc  # noqa: E402
import make_admin  # noqa: E402
from app import auth, config, core, db, main, programme, soc, tutor  # noqa: E402
from app.config import settings  # noqa: E402
from test_soc import BEST, CHAPTER, GOOD, MSG, tasked  # noqa: E402

# Whatever a developer's backend/.env holds, these tests start from "nothing configured".
settings.sendgrid_api_key = settings.groq_api_key = settings.support_email = settings.email_from = ""
settings.email_verification = settings.trust_proxy_headers = False

# Two tiers of one lab each: V0-C98 is soc100, V1-C99 is soc101.
_A = json.loads(json.dumps(CHAPTER)) | {"id": "V0-C98", "tier": "soc100", "attack": ["T1059.001", "T1566.001"]}
PUBS, KEYS = {}, {}
for _ch in (_A, CHAPTER):
    PUBS[_ch["id"]], KEYS[_ch["id"]] = build_soc.split(_ch)
soc.keys = lambda: KEYS
soc.content = lambda: {"order": list(PUBS), "chapters": PUBS}

c = TestClient(main.app)
PW = "Correct-horse1!"
_n = 0


def fresh() -> None:
    core._hits.clear()


def raw() -> sqlite3.Connection:
    return db.connect() if db.pg else sqlite3.connect(DB)


def account(name: str = "Asha Rao") -> tuple[dict, str]:
    """A new learner by the one-step sign-up: (auth headers, email)."""
    global _n
    _n += 1
    fresh()
    email = f"u{_n}@example.com"
    r = c.post("/auth/signup", json={"email": email, "name": name, "password": PW, "terms_version": "2026-12"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}, email


def admin_account() -> tuple[dict, str]:
    h, email = account("Ada Admin")
    assert "-> 'admin'" in make_admin.main(email)
    return h, email


def pass_lab(h: dict, chapter: str, answers=GOOD, reply: int | None = None) -> None:
    """Answers the steps given (and the Inbox message when a reply is given), and submits when that was every step."""
    for n, a in enumerate(answers, 1):
        r = c.post(f"/me/soc/{chapter}/step/{n}", json={"answer": a}, headers=h)
        assert r.status_code == 200, r.text
        if reply is not None and r.json()["message"]["state"] == "waiting":
            assert c.post(f"/me/soc/{chapter}/message", json={"pick": reply}, headers=h).status_code == 200
    if len(answers) == len(GOOD):
        r = c.post(f"/me/soc/{chapter}/submit", headers=h)
        assert r.status_code == 200, r.text


# ── Settings ─────────────────────────────────────────────────────────────────────────────────────────────────────────

GOOD_PROD = {"APP_ENV": "production", "SOC_SECRET": "k" * 48, "CORS_ORIGINS": "https://socmentor.example",
             "PUBLIC_SITE_URL": "https://socmentor.example", "PUBLIC_API_URL": "https://api.socmentor.example",
             "SENDGRID_API_KEY": "SG.real-looking-key", "EMAIL_FROM": "no-reply@socmentor.example", "SUPPORT_EMAIL": "help@socmentor.example"}


def test_with_nothing_set_it_is_local_testing_and_the_check_is_silent():
    s = config.load({})
    assert not s.is_production and s.docs_enabled and not s.email_verification and s.email_console and not s.tutor_enabled
    assert not s.unlock_all_tasks and config.load({"UNLOCK_ALL_TASKS": "1"}).unlock_all_tasks  # a test shortcut, off unless asked for
    assert s.cors_origins == ["http://localhost:3100"] and s.tutor_allowance == 300
    assert config.production_problems(s) == ([], [])
    env = os.path.join(TMP, ".env")  # backend/.env: comments, inline comments and quotes
    with open(env, "w", encoding="utf-8") as f:
        f.write('# note\nA=1  # why\nB="x # y"\nC=<https://a.example>   # https only\nD=\n')
    from pathlib import Path

    assert config._dotenv(Path(env)) == {"A": "1", "B": "x # y", "C": "<https://a.example>", "D": ""}


def test_production_lists_every_problem_at_once_and_passes_when_they_are_fixed():
    problems, _ = config.production_problems(config.load({"APP_ENV": "production"}))
    text = " ".join(problems)
    for name in ("SOC_SECRET", "CORS_ORIGINS", "PUBLIC_SITE_URL", "PUBLIC_API_URL", "SENDGRID_API_KEY", "EMAIL_FROM", "SUPPORT_EMAIL"):
        assert name in text, name
    assert config.production_problems(config.load(GOOD_PROD))[0] == []
    for bad, name in (({"SOC_SECRET": "changeme"}, "SOC_SECRET"), ({"SOC_SECRET": "short"}, "SOC_SECRET"),
                      ({"CORS_ORIGINS": "*"}, "CORS_ORIGINS"), ({"CORS_ORIGINS": "https://a.example,http://localhost:3100"}, "CORS_ORIGINS"),
                      ({"CORS_ORIGINS": "http://socmentor.example"}, "CORS_ORIGINS"), ({"PUBLIC_SITE_URL": "http://socmentor.example"}, "PUBLIC_SITE_URL"),
                      ({"PUBLIC_API_URL": "https://localhost:8100"}, "PUBLIC_API_URL"), ({"DOCS_ENABLED": "1"}, "DOCS_ENABLED"),
                      ({"EMAIL_VERIFICATION": "off"}, "EMAIL_VERIFICATION"), ({"SENDGRID_API_KEY": "your-key-here"}, "SENDGRID_API_KEY"),
                      ({"EMAIL_FROM": "not-an-address"}, "EMAIL_FROM"), ({"UNLOCK_ALL_TASKS": "1"}, "UNLOCK_ALL_TASKS")):
        problems, _ = config.production_problems(config.load(GOOD_PROD | bad))
        assert len(problems) == 1 and problems[0].startswith(name), (bad, problems)
    try:
        config.check_production(config.load({"APP_ENV": "production"}))
    except RuntimeError as x:
        assert "refused to start" in str(x) and str(x).count("\n  - ") >= 7
    else:
        raise AssertionError("production started with nothing set")


def _run(env: dict, code: str) -> subprocess.CompletedProcess:
    keep = {k: v for k, v in os.environ.items() if k.upper() in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "PYTHONPATH", "USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA")}
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=keep | env | {"SOC_DB": os.path.join(tempfile.mkdtemp(), "p.db")},
                          capture_output=True, text=True, timeout=120)


def test_a_real_production_start_refuses_bad_settings_and_hides_the_docs():
    bad = _run({"APP_ENV": "production", "SOC_SECRET": "short"}, "from app import main")
    assert bad.returncode != 0 and "refused to start" in bad.stderr and "SOC_SECRET" in bad.stderr and "CORS_ORIGINS" in bad.stderr
    bad = _run(GOOD_PROD | {"UNLOCK_ALL_TASKS": "1"}, "from app import main")
    assert bad.returncode != 0 and "refused to start" in bad.stderr and "UNLOCK_ALL_TASKS" in bad.stderr and "SOC_SECRET" not in bad.stderr
    ok = _run(GOOD_PROD, "from fastapi.testclient import TestClient\nfrom app import main\nc = TestClient(main.app)\n"
                         "h = c.get('/health')\nprint(c.get('/openapi.json').status_code, c.get('/docs').status_code, h.status_code, "
                         "h.headers.get('strict-transport-security'), c.get('/config').json()['email_console'], "
                         "c.post('/auth/signup', json={'email': 'a@b.co', 'name': 'A', 'password': 'Correct-horse1!'}).status_code)")
    assert ok.returncode == 0, ok.stderr
    assert ok.stdout.split() == ["404", "404", "200", "max-age=31536000;", "includeSubDomains", "False", "403"], ok.stdout


# ── The schema ───────────────────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.skipif(bool(db.pg), reason="Postgres never held the first release")
def test_a_first_release_database_is_upgraded_in_place_and_keeps_its_rows():
    con = raw()
    assert con.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS) == db.migrate()  # and a second run changes nothing
    assert con.execute("SELECT email, name, first_name, last_name, role, token_version, created_at FROM users WHERE id = 1").fetchone() == \
        ("old@example.com", "Old Timer", "Old", "Timer", "user", 0, 1000.0)
    assert con.execute("SELECT count(*) FROM results WHERE user_id = 1").fetchone()[0] == 2
    assert os.path.exists(f"{DB}.before-v{len(db.MIGRATIONS)}.bak")  # the copy taken before it changed shape
    # The old, shorter password still signs in; it could not be chosen today.
    fresh()
    r = c.post("/auth/login", json={"email": "old@example.com", "password": OLD_PW})
    assert r.status_code == 200
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert c.get("/me/soc", headers=h).json()["chapters"][1]["tries"] == 2
    assert c.post("/me/password", json={"current": OLD_PW, "new": OLD_PW + "x"}, headers=h).json()["detail"] == core.PASSWORD_POLICY_MESSAGE
    # A token from the first release (no token_version, no id) is still a session.
    legacy = jwt.encode({"sub": "1", "exp": int(time.time()) + 600}, settings.secret, algorithm="HS256")
    assert c.get("/me", headers={"Authorization": f"Bearer {legacy}"}).json()["email"] == "old@example.com"
    for forged in (jwt.encode({"sub": "1"}, settings.secret, algorithm="HS256"),  # no expiry
                   jwt.encode({"sub": "1", "exp": int(time.time()) - 5}, settings.secret, algorithm="HS256"),
                   jwt.encode({"sub": "1", "exp": int(time.time()) + 600}, "another secret, long enough to sign with", algorithm="HS256"),
                   jwt.encode({"sub": "1", "exp": int(time.time()) + 600}, None, algorithm="none"), "garbage"):
        assert c.get("/me", headers={"Authorization": f"Bearer {forged}"}).json() == {"detail": "Sign in again."}


# ── What every response carries ──────────────────────────────────────────────────────────────────────────────────────

def test_headers_health_and_a_422_that_never_echoes_what_was_sent():
    fresh()
    r = c.get("/health")
    assert r.json() == {"status": "ok", "commit": r.json()["commit"], "chapters": 2, "database": "postgres" if db.pg else "file"}
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY" and r.headers["referrer-policy"] == "no-referrer"
    assert "strict-transport-security" not in r.headers and "cache-control" not in r.headers  # HSTS is production's; public reads stay cacheable
    assert c.get("/health/ready").json()["status"] == "ok"
    real = db.connect
    db.connect = lambda: (_ for _ in ()).throw(sqlite3.OperationalError("down"))
    try:
        down = c.get("/health/ready")
        assert down.status_code == 503 and down.json() == {"status": "database unavailable"}
    finally:
        db.connect = real
    h, _ = account()
    assert c.get("/me", headers=h).headers["cache-control"] == "no-store"
    secret = "Sup3r-Secret-Passw0rd!"
    for body in ({"email": "a@example.com", "password": secret * 20},  # too long
                 {"email": ["a@example.com"], "password": secret}, {"email": "a@example.com", "password": [secret]}):
        r = c.post("/auth/login", json=body)
        assert r.status_code == 422 and secret not in r.text and isinstance(r.json()["detail"], str) and "input" not in r.text, r.text
    r = c.post("/auth/signup", json={"email": "n@example.com", "name": "N", "password": secret, "terms_version": "x" * 99})
    assert r.status_code == 422 and secret not in r.text and r.json()["errors"][0]["loc"] == ["body", "terms_version"]
    big = c.post("/me/profile", content=b'{"name": "' + b"a" * 200_000 + b'"}', headers=h | {"Content-Type": "application/json"})
    assert big.status_code == 413 and big.json() == {"detail": "That request is too large."}
    pre = c.options("/admin/users/1", headers={"Origin": "http://localhost:3100", "Access-Control-Request-Method": "DELETE"})
    assert pre.status_code == 200 and "DELETE" in pre.headers["access-control-allow-methods"]
    assert c.options("/me", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"}).status_code == 400


def test_the_password_rule_and_the_rate_limit_on_sign_in_routes():
    fresh()
    for weak in ("Short1!", "alllowercase1!", "ALLUPPERCASE1!", "NoDigitsHere!", "NoSymbolHere12"):
        r = c.post("/auth/signup", json={"email": "w@example.com", "name": "W", "password": weak})
        assert r.status_code == 422 and r.json()["detail"] == core.PASSWORD_POLICY_MESSAGE, weak
    assert c.post("/auth/signup", json={"email": "not an email", "name": "W", "password": PW}).json()["detail"] == "Enter a valid email address."
    fresh()
    codes = [c.post("/auth/login", json={"email": "nobody@example.com", "password": "x"}).status_code for _ in range(11)]
    assert codes[9] == 401 and codes[10] == 429  # ten wrong passwords for one email
    fresh()
    got = [c.post("/auth/login", json={"email": f"n{i}@example.com", "password": "x"}) for i in range(settings.rate_limit_auth_per_minute + 1)]
    assert got[-2].status_code == 401 and got[-1].status_code == 429 and int(got[-1].headers["retry-after"]) > 0  # the address's minute
    # X-Forwarded-For is believed only when told a proxy we run is in front, and then only the entry that proxy added.
    req = SimpleNamespace(headers={"x-forwarded-for": "6.6.6.6, 2.2.2.2"}, client=SimpleNamespace(host="9.9.9.9"))
    assert core.client_ip(req) == "9.9.9.9"
    settings.trust_proxy_headers = True
    try:
        assert core.client_ip(req) == "2.2.2.2"
    finally:
        settings.trust_proxy_headers = False


# ── Accounts and sessions ────────────────────────────────────────────────────────────────────────────────────────────

def test_profile_fields_and_what_me_says():
    h, email = account("Asha Rao")
    me = c.get("/me", headers=h).json()
    assert me.items() >= {"email": email, "name": "Asha Rao", "role": "user", "is_profile_complete": False, "email_verified": False,
                          "tutor": False, "terms_version": "2026-12", "first_name": "Asha", "last_name": "Rao", "country": None}.items()
    assert me["started_at"] and me["terms_accepted_at"] and "pw" not in me and "token_version" not in me
    assert c.post("/auth/signup/profile", json={"first_name": "Asha"}, headers=h).json()["detail"] == "Enter your first name, last name and country."
    assert c.post("/auth/signup/profile", json={"first_name": "Asha", "last_name": "Rao", "country": "India", "phone": "12"}, headers=h).status_code == 422
    assert c.post("/auth/signup/profile", json={"first_name": "Asha", "last_name": "Rao", "country": "India", "linkedin": "https://evil.example/in/a"}, headers=h).status_code == 422
    full = {"first_name": " Asha ", "last_name": "Rao-Iyer", "country": "India", "city": "Pune", "phone": "+91 98765-43210",
            "qualification": "BSc", "linkedin": "https://www.linkedin.com/in/asha-rao", "timezone": "Asia/Kolkata"}
    me = c.post("/auth/signup/profile", json=full, headers=h).json()
    assert me["is_profile_complete"] and me["name"] == "Asha Rao-Iyer" and me["first_name"] == "Asha" and me["city"] == "Pune"
    assert c.get("/me", headers=h).json() == me
    # The first release's one-field form still works, a single field can be changed, and "" clears an optional one.
    assert c.post("/me/profile", json={"name": " Bee Keeper "}, headers=h).json().items() >= {"name": "Bee Keeper", "first_name": "Bee", "last_name": "Keeper"}.items()
    assert c.post("/me/profile", json={"name": "  "}, headers=h).json()["detail"] == "Enter your name."
    me = c.post("/me/profile", json={"city": "", "country": "Kenya"}, headers=h).json()
    assert me["city"] is None and me["country"] == "Kenya" and me["name"] == "Bee Keeper" and me["phone"] == "+91 98765-43210"


def test_old_tokens_die_on_password_change_sign_out_and_reset():
    h, email = account()
    other = {"Authorization": "Bearer " + c.post("/auth/login", json={"email": email, "password": PW}).json()["access_token"]}
    # Sign out: this token only.
    assert c.post("/auth/logout", headers=other).json() == {"ok": True}
    assert c.get("/me", headers=other).status_code == 401 and c.get("/me", headers=h).status_code == 200
    # Change password: every token, and the reply carries the new one.
    other = {"Authorization": "Bearer " + c.post("/auth/login", json={"email": email, "password": PW}).json()["access_token"]}
    assert c.post("/me/password", json={"current": "wrong", "new": "Brand-new-pass2?"}, headers=h).status_code == 403
    r = c.post("/me/password", json={"current": PW, "new": "Brand-new-pass2?"}, headers=h)
    assert r.status_code == 200 and c.get("/me", headers=h).status_code == 401 and c.get("/me", headers=other).status_code == 401
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert c.get("/me", headers=h).status_code == 200
    assert c.post("/auth/login", json={"email": email, "password": PW}).status_code == 401
    # Sign out everywhere.
    other = {"Authorization": "Bearer " + c.post("/auth/login", json={"email": email, "password": "Brand-new-pass2?"}).json()["access_token"]}
    assert c.post("/auth/logout", json={"everywhere": True}, headers=h).status_code == 200
    assert c.get("/me", headers=h).status_code == 401 and c.get("/me", headers=other).status_code == 401
    # Forgot and reset: the same answer for a stranger, a code only for the account, and every older token dies.
    h = {"Authorization": "Bearer " + c.post("/auth/login", json={"email": email, "password": "Brand-new-pass2?"}).json()["access_token"]}
    known, unknown = c.post("/auth/password/forgot", json={"email": email}), c.post("/auth/password/forgot", json={"email": "stranger@example.com"})
    assert known.status_code == unknown.status_code == 202 and known.json()["message"] == unknown.json()["message"] and "dev_code" not in unknown.json()
    code = known.json()["dev_code"]
    wrong = "000000" if code != "000000" else "111111"
    assert c.post("/auth/password/reset", json={"email": email, "code": code, "new_password": "weak"}).status_code == 422
    assert c.post("/auth/password/reset", json={"email": email, "code": wrong, "new_password": "Reset-pass-3#"}).json() == {"detail": auth.BAD_RESET}
    assert c.post("/auth/password/reset", json={"email": "stranger@example.com", "code": code, "new_password": "Reset-pass-3#"}).json() == {"detail": auth.BAD_RESET}
    r = c.post("/auth/password/reset", json={"email": email, "code": code, "new_password": "Reset-pass-3#"})
    assert r.status_code == 200 and c.get("/me", headers=h).status_code == 401
    me = c.get("/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"}).json()
    assert me["email"] == email and me["email_verified"] is True  # typing the emailed code proved the mailbox
    assert c.post("/auth/password/reset", json={"email": email, "code": code, "new_password": "Reset-pass-4#"}).status_code == 400  # one use
    assert raw().execute("SELECT count(*) FROM email_codes WHERE email = ?", (email,)).fetchone()[0] == 0
    # A reset code dies after five wrong guesses too.
    fresh()
    code = c.post("/auth/password/forgot", json={"email": email}).json()["dev_code"]
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(auth.CODE_ATTEMPTS):
        assert c.post("/auth/password/reset", json={"email": email, "code": wrong, "new_password": "Reset-pass-5#"}).status_code == 400
    assert c.post("/auth/password/reset", json={"email": email, "code": code, "new_password": "Reset-pass-5#"}).json() == {"detail": auth.BAD_RESET}


def test_sign_up_with_an_emailed_code():
    fresh()
    email = "code@example.com"
    r = c.post("/auth/signup/start", json={"email": email, "password": PW, "terms_version": "2026-12"})
    assert r.status_code == 202 and len(r.json()["dev_code"]) == 6
    code = r.json()["dev_code"]
    stored = raw().execute("SELECT code_hash, pw FROM email_codes WHERE email = ?", (email,)).fetchone()
    assert code not in stored[0] and PW not in stored[1]  # the code and the waiting password are held only as hashes
    assert c.post("/auth/login", json={"email": email, "password": PW}).status_code == 401  # no account until the code is typed
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(auth.CODE_ATTEMPTS):
        assert c.post("/auth/signup/verify", json={"email": email, "code": wrong}).json() == {"detail": "That code is not right."}
    # Five wrong guesses kill the code: the right one no longer works, here or after a restart (the count is in the database).
    assert c.post("/auth/signup/verify", json={"email": email, "code": code}).json() == {"detail": "Too many wrong codes. Ask for a new one."}
    assert raw().execute("SELECT attempts FROM email_codes WHERE email = ?", (email,)).fetchone()[0] == auth.CODE_ATTEMPTS
    assert c.post("/auth/signup/resend", json={"email": "nobody@example.com"}).status_code == 404
    code2 = c.post("/auth/signup/resend", json={"email": email}).json()["dev_code"]
    # An expired code is refused.
    con = raw()
    con.execute("UPDATE email_codes SET expires_at = ? WHERE email = ?", (time.time() - 1, email))
    con.commit()
    assert c.post("/auth/signup/verify", json={"email": email, "code": code2}).json() == {"detail": "That code has expired. Ask for a new one."}
    code3 = c.post("/auth/signup/resend", json={"email": email}).json()["dev_code"]
    r = c.post("/auth/signup/verify", json={"email": email, "code": code3})
    assert r.status_code == 200
    me = c.get("/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"}).json()
    assert me["email_verified"] is True and me["is_profile_complete"] is False and me["terms_version"] == "2026-12" and me["name"] == "code"
    assert c.post("/auth/login", json={"email": email, "password": PW}).status_code == 200
    assert c.post("/auth/signup/verify", json={"email": email, "code": code3}).status_code == 404  # used up
    assert c.post("/auth/signup/start", json={"email": email, "password": PW}).status_code == 409
    # Codes are capped per email per hour, whoever asks.
    fresh()
    got = [c.post("/auth/signup/start", json={"email": "cap@example.com", "password": PW}).status_code for _ in range(auth.CODES_PER_HOUR_EMAIL + 1)]
    assert got == [202] * auth.CODES_PER_HOUR_EMAIL + [429]
    # Where verification is on, the one-step sign-up is closed.
    settings.email_verification = True
    try:
        assert c.post("/auth/signup", json={"email": "x@example.com", "name": "X", "password": PW}).json() == {"detail": "Confirm your email to sign up."}
        assert c.get("/config").json()["email_verification"] is True
    finally:
        settings.email_verification = False


def test_with_a_mail_provider_the_code_goes_by_email_and_never_in_the_reply():
    fresh()
    sent, real = [], httpx.post
    httpx.post = lambda url, **kw: sent.append((url, kw)) or SimpleNamespace(status_code=202, text="")
    settings.sendgrid_api_key, settings.email_from = "SG.test", "no-reply@socmentor.example"
    try:
        r = c.post("/auth/signup/start", json={"email": "mail@example.com", "password": PW})
        assert r.status_code == 202 and "dev_code" not in r.json() and c.get("/config").json()["email_console"] is False
        url, kw = sent[0]
        assert url == core.SENDGRID_URL and kw["headers"] == {"Authorization": "Bearer SG.test"}
        assert kw["json"]["personalizations"] == [{"to": [{"email": "mail@example.com"}]}] and kw["json"]["from"]["email"] == "no-reply@socmentor.example"
        code = kw["json"]["content"][0]["value"].split("<h2>")[1][:6]
        assert code.isdigit() and PW not in json.dumps(kw["json"])
        assert c.post("/auth/signup/verify", json={"email": "mail@example.com", "code": code}).status_code == 200
        # The provider refusing a sign-up code is a 502 the learner can retry; on "forgot" it changes nothing they can see.
        httpx.post = lambda url, **kw: SimpleNamespace(status_code=500, text="boom")
        assert c.post("/auth/signup/start", json={"email": "mail2@example.com", "password": PW}).status_code == 502
        assert c.post("/auth/password/forgot", json={"email": "mail@example.com"}).json() == {"message": "If an account exists for this email, we sent a reset code."}
    finally:
        httpx.post = real
        settings.sendgrid_api_key = settings.email_from = ""


# ── Certificates and the CV ──────────────────────────────────────────────────────────────────────────────────────────

def test_a_certificate_is_stored_survives_a_restart_and_expires_without_vanishing():
    h, email = account("Cert Holder")
    certs = c.get("/me/certificates", headers=h).json()["certificates"]
    assert [x["tier"] for x in certs] == ["soc100", "soc101"]
    assert certs[0].items() >= {"status": "preview", "earned": False, "id": None, "verify_url": None, "expires_at": None, "distinction": False, "passed": 0}.items()
    assert certs[0]["requirements"] == [{"chapter": "V0-C98", "title": "t", "lab_title": "t", "passed": False, "task_id": "T1.1", "task_title": "t",
                                         "submitted": False, "score": 0, "max": 100}]
    uid = c.get("/me", headers=h).json()["id"]
    pass_lab(h, "V0-C98", GOOD[:-1])
    assert c.post("/me/soc/V0-C98/step/6", json={"answer": GOOD[5]}, headers=h).json()["lab"]["passed"] is False  # every step right, not submitted
    assert c.get("/me/certificates", headers=h).json()["certificates"][0].items() >= {"status": "preview", "passed": 0, "score": 0}.items()
    assert raw().execute("SELECT count(*) FROM certificates WHERE user_id = ?", (uid,)).fetchone()[0] == 0
    assert c.post("/me/soc/V0-C98/submit", headers=h).json()["lab"]["passed"] is True
    assert raw().execute("SELECT count(*) FROM certificates WHERE user_id = ?", (uid,)).fetchone()[0] == 1  # issued by the submission itself
    cert = c.get("/me/certificates", headers=h).json()["certificates"][0]
    assert cert.items() >= {"status": "issued", "earned": True, "distinction": True, "score": 100.0, "max": 100, "passed": 1, "chapters": 1}.items()
    assert cert["id"] == programme.cert_id("soc100", uid) and cert["verify_url"] == f"http://localhost:3100/verify/{cert['id']}"
    years = (cert["expires_at"] - cert["issued_at"]) / 86400 / 365.25
    assert 2.99 < years < 3.01
    seen = c.get(f"/verify/{cert['id']}")
    assert seen.json().items() >= {"valid": True, "expired": False, "status": "valid", "name": "Cert Holder", "tier": "soc100", "distinction": True}.items()
    assert email not in seen.text and "score" not in seen.json() and "cache-control" not in seen.headers
    # Restarting the lab forgets the answers and keeps the certificate.
    assert c.post("/me/soc/V0-C98/reset", headers=h).json()["tries"] == 1
    again = c.get("/me/certificates", headers=h).json()["certificates"][0]
    assert again["status"] == "issued" and again["id"] == cert["id"] and again["score"] == 100.0 and again["issued_at"] == cert["issued_at"]
    assert again["passed"] == 0 and again["requirements"][0]["passed"] is False  # the current state of the lab, said honestly
    assert c.get(f"/verify/{cert['id']}").json()["valid"] is True
    # Three years on it says expired, never "not found".
    con = raw()
    con.execute("UPDATE certificates SET expires_at = ? WHERE id = ?", (time.time() - 1, cert["id"]))
    con.commit()
    assert c.get("/me/certificates", headers=h).json()["certificates"][0]["status"] == "expired"
    assert c.get(f"/verify/{cert['id']}").json().items() >= {"valid": False, "expired": True, "status": "expired", "name": "Cert Holder"}.items()
    # A made-up id, another tier's id, and a deleted holder's id are all "unavailable".
    assert c.get("/verify/soc100-999-0123456789ab").json() == programme.UNAVAILABLE == c.get("/verify/" + "x" * 500).json()
    assert c.get(f"/verify/soc101-{uid}-{cert['id'][-12:]}").json() == programme.UNAVAILABLE
    assert c.post("/me/delete", json={"email": email, "password": PW}, headers=h).status_code == 200
    assert c.get(f"/verify/{cert['id']}").json() == programme.UNAVAILABLE


def test_no_distinction_after_a_restart_or_a_low_score_and_old_work_is_issued_on_first_look(monkeypatch):
    # This file's world has two sample tasks and no capstone or L1 triage exam, so a tier is its tasks alone. What the
    # SOC 101 certificate needs beside its tasks is tested in test_triage.py, where the sample queues are.
    monkeypatch.setattr("app.queues.public", lambda: {"order": [], "items": {}, "sets": {}})
    h, _ = account()
    pass_lab(h, "V0-C98", [None, 0, [1], ["x", "y"], GOOD[4], "nothing useful to say here at all"])  # submitted, and failed
    assert c.get("/me/certificates", headers=h).json()["certificates"][0].items() >= {"status": "preview", "score": 30.0, "passed": 0}.items()
    assert c.post("/me/soc/V0-C98/reset", headers=h).json()["tries"] == 1
    pass_lab(h, "V0-C98")
    assert c.get("/me/certificates", headers=h).json()["certificates"][0].items() >= {"status": "issued", "distinction": False}.items()
    h, _ = account()
    pass_lab(h, "V1-C99", [None, 1, [0], GOOD[3], GOOD[4], GOOD[5]])  # 90 points exactly: a pass with distinction
    assert c.get("/me/certificates", headers=h).json()["certificates"][1].items() >= {"status": "issued", "distinction": True, "score": 90.0}.items()
    h, _ = account()
    pass_lab(h, "V1-C99", [None, 1, [0], ["winword.exe", "999"], GOOD[4], GOOD[5]])  # 80: a pass, no distinction
    assert c.get("/me/certificates", headers=h).json()["certificates"][1].items() >= {"status": "issued", "distinction": False, "score": 80.0}.items()
    # Work passed before certificates were stored: the link shared back then verifies without its holder doing anything.
    h, _ = account("Early Bird")
    pass_lab(h, "V0-C98")
    uid = c.get("/me", headers=h).json()["id"]
    con = raw()
    con.execute("DELETE FROM certificates WHERE user_id = ?", (uid,))
    con.commit()
    assert c.get("/verify/" + programme.cert_id("soc100", uid)).json().items() >= {"valid": True, "name": "Early Bird"}.items()


def test_the_cv_is_private_until_switched_on_and_never_shows_the_email():
    h, email = account("Vita Curric")
    c.post("/me/profile", json={"city": "Pune", "country": "India", "phone": "+91 9876543210", "qualification": "BSc"}, headers=h)
    cv = c.get("/me/cv", headers=h).json()
    assert cv.items() >= {"public": False, "slug": None, "url": None, "labs": [], "skills": [], "summary": "No lab passed yet.", "location": "Pune, India"}.items()
    pass_lab(h, "V0-C98")
    c.post("/me/soc/V1-C99/step/1", json={}, headers=h)  # started, not passed: not on the CV
    cv = c.get("/me/cv", headers=h).json()
    assert [lab["chapter"] for lab in cv["labs"]] == ["V0-C98"] and cv["skills"] == ["T1059.001", "T1566.001"]
    assert cv["stats"] == {"labs_passed": 1, "labs_total": 2, "average_percent": 100.0, "first_try": 1} and cv["certificates"][0]["tier"] == "soc100"
    on = c.post("/me/cv/public", json={"public": True}, headers=h).json()
    assert on["public"] and on["slug"].startswith("vita-curric-") and on["url"] == f"http://localhost:3100/cv/{on['slug']}"
    pub = c.get(f"/cv/{on['slug']}")
    assert pub.status_code == 200 and pub.json()["name"] == "Vita Curric" and "public" not in pub.json()
    assert email not in pub.text and "9876543210" not in pub.text and "email" not in pub.text and '"ans"' not in pub.text
    off = c.post("/me/cv/public", json={"public": False}, headers=h).json()
    assert off == {"public": False, "slug": on["slug"], "url": on["url"]}
    assert c.get(f"/cv/{on['slug']}").json() == {"detail": "CV not found."} and c.get("/cv/nobody-000000").status_code == 404
    assert c.post("/me/cv/public", json={"public": True}, headers=h).json()["slug"] == on["slug"]  # the link never changes


# ── Problem reports, download, delete ────────────────────────────────────────────────────────────────────────────────

def test_report_a_problem_and_the_admin_side_of_it():
    h, email = account("Rita Reporter")
    admin, _ = admin_account()
    sent, real = [], core.send_email
    core.send_email = lambda *a, **kw: sent.append((a, kw))
    settings.support_email = "help@socmentor.example"
    shot = "data:image/jpeg;base64," + "A" * 500
    try:
        assert c.post("/me/feedback", json={"note": "hi"}, headers=h).status_code == 422
        assert c.post("/me/feedback", json={"note": "x" * 4001}, headers=h).status_code == 422
        assert c.post("/me/feedback", json={"note": "Broken", "screenshot": "javascript:alert(1)"}, headers=h).json() == {"detail": "Screenshot must be an image."}
        assert c.post("/me/feedback", json={"note": "Broken", "screenshot": "data:image/png;base64," + "A" * 3_000_000}, headers=h).status_code == 413
        r = c.post("/me/feedback", json={"note": " The lab <b>froze</b> on step 3 ", "page": "/app/desk/V0-C98", "screenshot": shot}, headers=h)
        assert r.status_code == 201 and r.json()["ok"]
        rid = r.json()["id"]
    finally:
        core.send_email, settings.support_email = real, ""
    (to, subject, html), kw = sent[0]
    assert to == "help@socmentor.example" and email in subject and kw == {"reply_to": email}
    assert "&lt;b&gt;froze" in html and shot[:40] not in html and "included" in html  # escaped, and never the picture
    mine = c.get("/me/feedback", headers=h).json()
    assert mine == [{"id": rid, "note": "The lab <b>froze</b> on step 3", "page": "/app/desk/V0-C98", "has_screenshot": True, "status": "open", "created_at": mine[0]["created_at"]}]
    # Admin: the list has no picture, one report has it, it can be closed and deleted.
    assert c.get("/admin/feedback", headers=h).status_code == 403 and c.get("/admin/feedback").status_code == 401
    rows = c.get("/admin/feedback?status=open", headers=admin).json()
    row = next(x for x in rows if x["id"] == rid)
    assert row["email"] == email and row["name"] == "Rita Reporter" and row["has_screenshot"] and "screenshot" not in row
    assert c.get(f"/admin/feedback/{rid}", headers=admin).json()["screenshot"] == shot
    assert c.patch(f"/admin/feedback/{rid}", json={"status": "done"}, headers=admin).status_code == 422
    assert c.patch(f"/admin/feedback/{rid}", json={"status": "closed"}, headers=admin).json()["status"] == "closed"
    assert c.get("/me/feedback", headers=h).json()[0]["status"] == "closed"
    assert rid not in [x["id"] for x in c.get("/admin/feedback?status=open", headers=admin).json()]
    assert c.delete(f"/admin/feedback/{rid}", headers=admin).status_code == 204 and c.get(f"/admin/feedback/{rid}", headers=admin).status_code == 404
    # Twenty an hour.
    fresh()
    got = [c.post("/me/feedback", json={"note": "again"}, headers=h).status_code for _ in range(21)]
    assert got == [201] * 20 + [429]


def test_download_my_data_and_delete_my_account():
    h, email = account("Dee Leet")
    admin, admin_email = admin_account()
    pass_lab(h, "V0-C98")
    c.post("/me/feedback", json={"note": "A report", "screenshot": "data:image/png;base64,AAAA"}, headers=h)
    exp = c.get("/me/export", headers=h)
    data = exp.json()
    assert data["profile"]["email"] == email and "V0-C98" in data["answers"] and data["certificates"][0]["tier"] == "soc100"
    assert data["feedback"][0]["note"] == "A report" and data["tutor_questions"] == []
    for never in ('"pw"', '"why"', '"model"', "token_version", "base64"):
        assert never not in exp.text, never
    # Delete: the email typed out and the password, not the token alone; never an admin; then a confirmation email.
    sent, real = [], core.send_email
    core.send_email = lambda *a, **kw: sent.append(a)
    try:
        assert c.post("/me/delete", json={"email": "other@example.com", "password": PW}, headers=h).status_code == 422
        assert c.post("/me/delete", json={"email": email, "password": "wrong"}, headers=h).status_code == 403
        assert c.post("/me/delete", json={"email": admin_email, "password": PW}, headers=admin).json() == {
            "detail": "Admin accounts are removed by another admin, not from Settings."}
        uid = c.get("/me", headers=h).json()["id"]
        assert c.post("/me/delete", json={"email": email.upper(), "password": PW}, headers=h).json() == {"ok": True}
    finally:
        core.send_email = real
    assert len(sent) == 1 and sent[0][0] == email and "deleted" in sent[0][1]
    assert c.get("/me", headers=h).status_code == 401 and c.post("/auth/login", json={"email": email, "password": PW}).status_code == 401
    con = raw()
    for table in ("results", "certificates", "feedback", "tutor_usage"):
        assert con.execute(f"SELECT count(*) FROM {table} WHERE user_id = ?", (uid,)).fetchone()[0] == 0, table
    # The id is never handed out again, so the deleted learner's certificate link can never become somebody else's.
    h2, _ = account()
    assert c.get("/me", headers=h2).json()["id"] > uid
    # Five tries an hour.
    fresh()
    got = [c.post("/me/delete", json={"email": "x@example.com", "password": "x"}, headers=h2).status_code for _ in range(6)]
    assert got == [422] * 5 + [429]


# ── Admin ────────────────────────────────────────────────────────────────────────────────────────────────────────────

def test_admin_sign_in_and_guards():
    h, email = account("Lea Learner")
    admin, admin_email = admin_account()
    fresh()
    # One message whoever is asking, so the reply never says which accounts exist or are privileged.
    for body in ({"email": email, "password": PW}, {"email": admin_email, "password": "wrong"}, {"email": "nobody@example.com", "password": PW}):
        r = c.post("/admin/login", json=body)
        assert r.status_code == 401 and r.json() == {"detail": "Invalid admin credentials."}
    r = c.post("/admin/login", json={"email": admin_email, "password": PW})
    assert r.status_code == 200 and r.json()["expires_minutes"] == 480
    claims = jwt.decode(r.json()["access_token"], settings.secret, algorithms=["HS256"])
    assert 479 * 60 < claims["exp"] - time.time() <= 480 * 60
    admin = {"Authorization": f"Bearer {r.json()['access_token']}"}
    routes = [("get", "/admin/overview"), ("get", "/admin/users"), ("get", "/admin/users/1"), ("get", "/admin/feedback"), ("get", "/admin/content"),
              ("get", "/admin/tutor"), ("patch", "/admin/users/1/role"), ("delete", "/admin/users/1"), ("post", "/admin/users/1/labs/V0-C98/reset")]
    for method, path in routes:
        assert getattr(c, method)(path).status_code == 401, path
        r = getattr(c, method)(path, headers=h)
        assert r.status_code == 403 and r.json() == {"detail": "Admins only."}, path
    uid, aid = c.get("/me", headers=h).json()["id"], c.get("/me", headers=admin).json()["id"]
    # An admin cannot lock themselves out or delete themselves.
    assert c.patch(f"/admin/users/{aid}/role", json={"role": "user"}, headers=admin).json() == {"detail": "You can't remove your own admin access."}
    assert c.delete(f"/admin/users/{aid}", headers=admin).json() == {"detail": "You can't delete your own account."}
    assert c.patch(f"/admin/users/{uid}/role", json={"role": "owner"}, headers=admin).status_code == 422
    assert c.patch("/admin/users/99999/role", json={"role": "admin"}, headers=admin).status_code == 404
    # Promote, and it applies to the token the learner already holds; demote, and it is gone at once.
    assert c.patch(f"/admin/users/{uid}/role", json={"role": "admin"}, headers=admin).json() == {"id": uid, "role": "admin"}
    assert c.get("/admin/content", headers=h).status_code == 200
    assert c.patch(f"/admin/users/{uid}/role", json={"role": "user"}, headers=admin).status_code == 200
    assert c.get("/admin/content", headers=h).status_code == 403
    assert "-> 'user'" in make_admin.main(admin_email, revoke=True) and c.get("/admin/overview", headers=admin).status_code == 403
    assert make_admin.main("nobody@example.com").startswith("NO ACCOUNT")


def test_admin_reads_and_the_actions_on_a_learner():
    con = raw()
    con.execute("DELETE FROM visits")
    con.commit()
    admin, _ = admin_account()
    h, email = account("Zed Zebra")
    pass_lab(h, "V0-C98")
    c.post("/me/soc/V1-C99/step/1", json={}, headers=h)
    fresh()
    for page in ("landing", "landing", "signup"):
        r = c.post("/visit", json={"page": page})
        assert r.status_code == 204 and "set-cookie" not in r.headers
    assert c.post("/visit", json={"page": "anything"}).status_code == 422
    assert [tuple(r) for r in raw().execute("SELECT page, visits FROM visits ORDER BY page")] == [("landing", 2), ("signup", 1)]
    assert {d[0] for d in raw().execute("SELECT * FROM visits").description} == {"day", "page", "visits"}  # nothing about the visitor
    o = c.get("/admin/overview", headers=admin).json()
    assert o["funnel"]["visits"] == {"landing": 2, "signup": 1} and o["funnel"]["days"] == 30
    assert o["learners"] >= 2 and o["labs_passed"] >= 1 and o["labs_completed"] >= o["labs_passed"] and 0 < o["pass_rate"] <= 100
    assert o["certificates_issued"] >= 1 and o["active_7d"] >= 1 and o["funnel"]["signups"] >= o["funnel"]["started"] >= o["funnel"]["passed_a_lab"] >= 1
    assert o["funnel"]["certified"] >= 1 and isinstance(o["open_issues"], int)
    # The list: search, sort, pages.
    found = c.get("/admin/users?q=zebra", headers=admin).json()
    assert found["total"] == 1 and found["users"][0].items() >= {"email": email, "name": "Zed Zebra", "labs_passed": 1, "labs_done": 1, "certificates": 1, "role": "user"}.items()
    assert found["users"][0]["last_active"] and "pw" not in found["users"][0]
    assert c.get("/admin/users?q=%25", headers=admin).json()["total"] == 0  # a typed % is a character, not a wildcard
    page = c.get("/admin/users?sort=email&order=asc&page_size=2&page=2", headers=admin).json()
    everyone = [u["email"] for u in c.get("/admin/users?sort=email&order=asc&page_size=200", headers=admin).json()["users"]]
    assert [u["email"] for u in page["users"]] == everyone[2:4] and page["total"] == len(everyone) and page["page"] == 2
    assert c.get("/admin/users?sort=pw", headers=admin).status_code == 422 and c.get("/admin/users?page_size=999", headers=admin).status_code == 422
    uid = found["users"][0]["id"]
    d = c.get(f"/admin/users/{uid}", headers=admin)
    assert d.json()["user"]["email"] == email and d.json()["chapters"][0]["lab"]["passed"] and d.json()["certificates"][0]["tier"] == "soc100"
    assert d.json()["chapters"][0]["submitted_at"] and d.json()["chapters"][1]["submitted_at"] is None and "items" not in d.json()["chapters"][1]
    assert '"pw"' not in d.text and '"why"' not in d.text and c.get("/admin/users/99999", headers=admin).status_code == 404
    # Content: counts, never an answer.
    content = c.get("/admin/content", headers=admin)
    assert content.json()["chapters"][0].items() >= {"id": "V0-C98", "steps": 6, "points": 100, "sections": 1, "task_id": "T1.1", "has_message": False}.items()
    assert content.json()["chapters"][0]["kinds"]["pick"] == 1
    for leaked in ('"ans"', '"why"', '"model"', '"must"', "winword"):
        assert leaked not in content.text, leaked
    # Resetting a learner's lab clears the answers, is not counted as their restart, and leaves the certificate.
    assert c.post(f"/admin/users/{uid}/labs/NOPE/reset", headers=admin).status_code == 404
    assert c.post(f"/admin/users/{uid}/labs/V0-C98/reset", headers=admin).json() == {"lab": soc.lab_summary("V0-C98", {}), "tries": 0}
    assert c.post(f"/admin/users/{uid}/labs/V1-C99/reset", headers=admin).json()["tries"] == 0  # a task not submitted can be cleared too
    assert c.get("/admin/users?q=zebra", headers=admin).json()["users"][0].items() >= {"labs_passed": 0, "labs_done": 0, "certificates": 1}.items()
    assert c.get("/me/soc/V0-C98", headers=h).json().items() >= {"results": {}, "open": True, "can_submit": False}.items() and c.get("/me/certificates", headers=h).json()["certificates"][0]["status"] == "issued"
    # Deleting a learner.
    assert c.delete(f"/admin/users/{uid}", headers=admin).status_code == 204
    assert c.get("/me", headers=h).status_code == 401 and c.get(f"/admin/users/{uid}", headers=admin).status_code == 404
    assert raw().execute("SELECT count(*) FROM results WHERE user_id = ?", (uid,)).fetchone()[0] == 0


# ── Tasks: order, the Inbox message, submitting (docs/TASKS.md) ──────────────────────────────────────────────────────

# Three tasks with messages: two in soc100 (the message arrives at step 3, and at the last step) and one in soc101.
_T = [tasked(_A | {"id": "V0-C97", "n": 97}, at=3), tasked(_A, at=6), tasked(CHAPTER, at=2)]
T_PUBS, T_KEYS = {}, {}
for _ch in _T:
    T_PUBS[_ch["id"]], T_KEYS[_ch["id"]] = build_soc.split(_ch)
SECRETS = ("KEYWHY", "KEYREASON", '"best"', '"reasons"', '"ans"', '"model"', '"must"', '"accept"')  # what only the keys file holds


def task_world(fn):
    """Runs a test against the three tasks above instead of the two plain labs."""
    def run():
        real = soc.keys, soc.content
        soc.keys, soc.content = (lambda: T_KEYS), (lambda: {"order": list(T_PUBS), "chapters": T_PUBS})
        try:
            fn()
        finally:
            soc.keys, soc.content = real
    run.__name__ = fn.__name__
    return run


def soc_list(h: dict) -> dict:
    return {ch["id"]: ch for ch in c.get("/me/soc", headers=h).json()["chapters"]}


@task_world
def test_tasks_open_in_order_inside_a_tier_and_never_lock_again():
    h, _ = account()
    got = soc_list(h)
    assert [(x["task_id"], x["open"], x["locked_by"]) for x in got.values()] == [("T1.1", True, None), ("T1.2", False, "T1.1"), ("T5.1", True, None)]
    assert got["V0-C97"].items() >= {"task_title": "Triage one endpoint alert and hand it over", "owner": "Shift Lead", "hrs": 1.25,
                                      "submitted_at": None, "msg": "none", "tries": 0}.items()
    assert got["V0-C97"]["lab"] == {"steps": 6, "done": 0, "score": 0, "max": 110, "complete": False, "autofail": False, "submitted": False,
                                    "passed": False, "pass_mark": 80}
    # A locked task shows its brief and its step titles, and nothing to work on; nothing can be recorded in it.
    locked = c.get("/me/soc/V0-C98", headers=h)
    body = locked.json()
    assert body.items() >= {"open": False, "locked_by": "T1.1", "can_submit": False, "submit_why": "Submit T1.1 first.", "results": {}}.items()
    assert body["chapter"]["task"]["obj"] and body["chapter"]["task"]["msg"] == {"at": 6, "role": "Client IT Manager"}
    assert body["chapter"]["lab"]["steps"][4] == {"n": 5, "kind": "verdict", "t": "Judge", "pts": 30} and body["chapter"]["lab"]["brief"] == "b"
    for hidden in ('"data"', '"opt"', '"fields"', '"tech_opt"', '"help"', '"src"', "pop-up"):
        assert hidden not in locked.text, hidden
    for call in (lambda: c.post("/me/soc/V0-C98/step/1", json={}, headers=h), lambda: c.post("/me/soc/V0-C98/message", json={"pick": 1}, headers=h),
                 lambda: c.post("/me/soc/V0-C98/submit", headers=h)):
        assert call().status_code == 409 and call().json() == {"detail": "Submit T1.1 first."}
    # The other tier does not wait for this one.
    assert c.post("/me/soc/V1-C99/step/1", json={}, headers=h).status_code == 200
    # Submitted is enough: the first task is failed here, and the second still opens.
    pass_lab(h, "V0-C97", [None, 0, [1], ["x", "y"], {"verdict": "FP", "escalate": False, "techniques": []}, "nothing useful to say here at all"], reply=0)
    got = soc_list(h)
    assert got["V0-C97"]["lab"].items() >= {"submitted": True, "passed": False, "autofail": True}.items() and got["V0-C98"]["open"]
    assert c.post("/me/soc/V0-C98/step/1", json={}, headers=h).status_code == 200
    # Starting the first task again un-submits it. The second has work in it, so it stays open.
    assert c.post("/me/soc/V0-C97/reset", headers=h).json()["tries"] == 1
    got = soc_list(h)
    assert got["V0-C97"]["submitted_at"] is None and got["V0-C97"]["open"] and got["V0-C98"].items() >= {"open": True, "locked_by": None}.items()
    assert c.post("/me/soc/V0-C98/step/2", json={"answer": 1}, headers=h).status_code == 200
    # Nor does a task that was once open lock when support clears it, or when both are started again.
    admin, _ = admin_account()
    uid = c.get("/me", headers=h).json()["id"]
    assert c.post(f"/admin/users/{uid}/labs/V0-C98/reset", headers=admin).json()["tries"] == 0
    assert soc_list(h)["V0-C98"].items() >= {"open": True, "tries": 0}.items() and c.get("/me/soc/V0-C98", headers=h).json()["results"] == {}
    # An admin is not gated, and UNLOCK_ALL_TASKS opens everything for testing (production refuses to start with it).
    assert [x["open"] for x in soc_list(admin).values()] == [True, True, True]
    other, _ = account()
    assert soc_list(other)["V0-C98"]["open"] is False
    settings.unlock_all_tasks = True
    try:
        assert soc_list(other)["V0-C98"].items() >= {"open": True, "locked_by": None}.items()
        assert c.post("/me/soc/V0-C98/step/1", json={}, headers=other).status_code == 200
    finally:
        settings.unlock_all_tasks = False
    assert soc_list(other)["V0-C98"]["open"] is True  # started under the shortcut: it stays open


@task_world
def test_the_inbox_message_arrives_at_its_step_holds_the_next_and_takes_one_reply():
    h, _ = account()
    url = "/me/soc/V0-C97"
    first = c.get(url, headers=h)
    assert first.json()["message"] == {"state": "locked", "at": 3, "hold_step": 4, "released_at": None}
    assert first.json()["chapter"]["task"]["msg"] == {"at": 3, "role": "Client IT Manager"} and "pop-up" not in first.text  # not its text
    assert c.get("/me/inbox", headers=h).json() == {"messages": [], "unread": 0}
    assert c.post(f"{url}/message", json={"pick": 1}, headers=h).json() == {"detail": "This message has not arrived yet."}
    assert c.post(f"{url}/step/1", json={}, headers=h).json()["message"]["state"] == "locked"
    arrived = c.post(f"{url}/step/2", json={"answer": 1}, headers=h)  # now on step 3: it arrives
    assert arrived.json()["message"].items() >= {"state": "waiting", "at": 3, "hold_step": 4}.items() and "result" not in arrived.json()["message"]
    assert soc_list(h)["V0-C97"]["msg"] == "waiting"
    box = c.get("/me/inbox", headers=h)
    assert box.json()["unread"] == 1 and box.json()["messages"] == [{
        "chapter": "V0-C97", "task_id": "T1.1", "task_title": "Triage one endpoint alert and hand it over", "role": "Client IT Manager",
        "text": MSG["text"], "opt": MSG["opt"], "ref": MSG["ref"], "at": 3, "state": "waiting", "released_at": box.json()["messages"][0]["released_at"]}]
    assert box.json()["messages"][0]["released_at"] and c.get(url, headers=h).json()["chapter"]["task"]["msg"]["opt"] == MSG["opt"]
    # Nothing the keys file holds has been sent so far.
    for r in (first, arrived, box, c.get(url, headers=h), c.get("/me/soc", headers=h), c.get("/me/record", headers=h), c.get("/me/export", headers=h)):
        for secret in SECRETS[:4]:
            assert secret not in r.text, (secret, r.url)
    # Step 3 can be answered with the message waiting; step 4 is the one that waits for the reply.
    assert c.post(f"{url}/step/3", json={"answer": [0, 2]}, headers=h).status_code == 200
    assert c.post(f"{url}/step/4", json={"answer": GOOD[3]}, headers=h).json() == {"detail": "Reply to your message in the Inbox first."}
    for bad in ({"pick": 3}, {"pick": -1}, {"pick": "1"}, {"pick": True}, {"pick": 1.5}, {}):
        assert c.post(f"{url}/message", json=bad, headers=h).status_code == 422, bad
    sent = c.post(f"{url}/message", json={"pick": 0}, headers=h).json()
    assert sent["result"] == {"pick": 0, "correct": False, "score": 0.0, "best": 1, "why": MSG["why"], "reasons": MSG["reasons"]}
    assert sent["lab"].items() >= {"done": 3, "score": 0, "submitted": False}.items()
    again = c.post(f"{url}/message", json={"pick": 1}, headers=h).json()  # one reply: knowing the best one now changes nothing
    assert again["result"] == sent["result"] and c.get(url, headers=h).json()["message"]["result"]["pick"] == 0
    assert c.get("/me/inbox", headers=h).json()["unread"] == 0 and c.get("/me/inbox", headers=h).json()["messages"][0]["result"]["best"] == 1
    assert soc_list(h)["V0-C97"]["msg"] == "answered" and "m" not in c.get(url, headers=h).json()["results"]
    assert c.post(f"{url}/step/4", json={"answer": GOOD[3]}, headers=h).status_code == 200
    assert c.get("/me/export", headers=h).json()["answers"]["V0-C97"]["m"] == {"pick": 0}
    # A right reply is worth 10, and a task with no message has no message endpoint.
    h2, _ = account()
    pass_lab(h2, "V0-C97", GOOD[:2])
    assert c.post(f"{url}/message", json={"pick": 1}, headers=h2).json()["result"].items() >= {"pick": 1, "correct": True, "score": 10.0}.items()
    real = soc.keys, soc.content
    soc.keys, soc.content = (lambda: KEYS), (lambda: {"order": list(PUBS), "chapters": PUBS})
    try:
        assert c.post("/me/soc/V0-C98/message", json={"pick": 1}, headers=h2).json() == {"detail": "This task has no message."}
        assert c.get("/me/soc/V0-C98", headers=h2).json()["message"] is None and soc_list(h2)["V0-C98"]["msg"] == "none"
    finally:
        soc.keys, soc.content = real


@task_world
def test_submitting_seals_the_task_releases_the_score_and_only_then_can_it_be_started_again():
    h, _ = account()
    uid = c.get("/me", headers=h).json()["id"]
    url = "/me/soc/V0-C97"
    state = lambda: {k: v for k, v in c.get(url, headers=h).json().items() if k in ("can_submit", "submit_why")}  # noqa: E731
    assert state() == {"can_submit": False, "submit_why": "Answer step 1 first"}
    assert c.post(f"{url}/reset", headers=h).json() == {"detail": "Submit the task before starting it again."}
    pass_lab(h, "V0-C97", GOOD[:3])
    assert state() == {"can_submit": False, "submit_why": "Answer step 4 first"}
    assert c.post(f"{url}/message", json={"pick": 1}, headers=h).status_code == 200
    pass_lab(h, "V0-C97", GOOD[:5])
    assert c.post(f"{url}/submit", headers=h).json() == {"detail": "Answer step 6 first"}
    last = c.post(f"{url}/step/6", json={"answer": GOOD[5]}, headers=h).json()
    # Every step right and the best reply sent: still no score and no pass, anywhere, until it is submitted.
    assert last["result"]["score"] == 20 and last["lab"].items() >= {"done": 6, "complete": True, "score": 0, "passed": False, "submitted": False}.items()
    assert state() == {"can_submit": True, "submit_why": None}
    rec = c.get("/me/record", headers=h).json()["chapters"][0]
    assert rec["lab"]["passed"] is False and rec["submitted_at"] is None and rec["finished_at"] is None and "items" not in rec
    assert c.get("/me/cv", headers=h).json()["labs"] == []
    done = c.post(f"{url}/submit", headers=h).json()
    assert done["lab"] == {"steps": 6, "done": 6, "score": 110.0, "max": 110, "complete": True, "autofail": False, "submitted": True, "passed": True, "pass_mark": 80}
    assert c.post(f"{url}/submit", headers=h).json() == done and state() == {"can_submit": False, "submit_why": None}  # once
    # Sealed: no step and no reply is taken, and the first tier is not earned yet (its second task is still to do).
    assert c.post(f"{url}/step/2", json={"answer": 0}, headers=h).json() == {"detail": "This task is submitted. Start it again to answer."}
    assert c.post(f"{url}/step/9", json={}, headers=h).status_code == 404
    rec = c.get("/me/record", headers=h).json()["chapters"][0]
    assert rec.items() >= {"task_id": "T1.1", "task_title": "Triage one endpoint alert and hand it over", "submitted_at": done["submitted_at"],
                           "finished_at": done["submitted_at"]}.items()
    assert [(i["n"], i["kind"], i["worth"], i["earned"], i["lost_why"]) for i in rec["items"]] == [
        (2, "pick", 10, 10.0, None), (3, "multi", 20, 20.0, None), (4, "fill", 20, 20.0, None), (5, "verdict", 30, 30.0, None),
        (6, "write", 20, 20.0, None), (None, "msg", 10, 10.0, None)]
    assert rec["items"][0]["label"] == "Pick" and rec["items"][-1]["label"] == "Inbox reply to the Client IT Manager"
    assert [x["chapter"] for x in c.get("/me/cv", headers=h).json()["labs"]] == ["V0-C97"]
    assert raw().execute("SELECT count(*) FROM certificates WHERE user_id = ?", (uid,)).fetchone()[0] == 0
    # The second task: its message arrives at the last step, so it is Submit that waits for the reply.
    two = "/me/soc/V0-C98"
    pass_lab(h, "V0-C98", [None, 0, [0], ["winword.exe", "1"], {"verdict": "TP", "escalate": True, "techniques": ["T1110"]}])
    assert c.get(two, headers=h).json()["message"].items() >= {"state": "waiting", "hold_step": None}.items()
    assert c.post(f"{two}/step/6", json={"answer": "isolate the host now and tell the lead"}, headers=h).status_code == 200
    assert c.post(f"{two}/submit", headers=h).json() == {"detail": "Reply to your message in the Inbox first."}
    assert c.post(f"{two}/message", json={"pick": 2}, headers=h).json()["result"]["correct"] is False
    sub = c.post(f"{two}/submit", headers=h).json()["lab"]
    assert sub.items() >= {"score": 51.0, "max": 110, "passed": False, "submitted": True}.items()
    items = {i["n"]: i["lost_why"] for i in c.get("/me/record", headers=h).json()["chapters"][1]["items"]}
    assert items == {2: "Not the right option.", 3: "A tick was wrong or missing; a wrong tick cancels a right one.", 4: "1 of 2 fields right.",
                     5: "The techniques ticked were not exactly the right ones.", 6: "1 of 2 required points covered.", None: "Not the best reply."}
    certs = c.get("/me/certificates", headers=h).json()["certificates"][0]
    assert certs.items() >= {"status": "preview", "passed": 1, "score": 161.0, "max": 220}.items()
    # Start it again: steps, reply and submission all go, and the attempt is counted. Then pass it, and the tier is earned.
    assert c.post(f"{two}/reset", headers=h).json() == {"lab": soc.lab_summary("V0-C98", {}), "tries": 1}
    con = raw()
    assert con.execute("SELECT kind, key, score FROM results WHERE user_id = ? AND key LIKE 'V0-C98%'", (uid,)).fetchall() == [("soc_try", "V0-C98", 1.0)]
    fresh_task = c.get(two, headers=h).json()
    assert fresh_task["results"] == {} and fresh_task["message"]["state"] == "locked" and fresh_task["chapter"]["task"]["msg"] == {"at": 6, "role": "Client IT Manager"}
    assert c.post(f"{two}/reset", headers=h).status_code == 409  # not twice: it is not submitted any more
    pass_lab(h, "V0-C98", GOOD[:-1])
    for call in (lambda: c.post(f"{two}/step/6", json={"answer": GOOD[5]}, headers=h), lambda: c.post(f"{two}/message", json={"pick": 1}, headers=h),
                 lambda: c.post(f"{two}/submit", headers=h)):
        assert call().status_code == 200
    cert = c.get("/me/certificates", headers=h).json()["certificates"][0]
    assert cert.items() >= {"status": "issued", "passed": 2, "chapters": 2, "score": 220.0, "max": 220, "distinction": False}.items()  # a restart: no distinction
    assert c.get(f"/verify/{cert['id']}").json()["valid"] is True
    # A critical step missed fails the task whatever the score, and the table says so.
    h2, _ = account()
    pass_lab(h2, "V1-C99", [None, 1, [0, 2], GOOD[3], {"verdict": "BTP", "escalate": False, "techniques": ["T1059.001", "T1566.001"]}, GOOD[5]], reply=1)
    rec = c.get("/me/record", headers=h2).json()["chapters"][2]
    assert rec["lab"].items() >= {"score": 89.0, "autofail": True, "passed": False}.items()
    assert rec["items"][3]["lost_why"] == "Wrong: the verdict and the escalation decision." + programme.CRITICAL


@task_world
def test_work_finished_before_tasks_counts_as_submitted_out_of_100():
    """The schema step on a database as the last release left it: one lab complete, one part done."""
    con = sqlite3.connect(os.path.join(tempfile.mkdtemp(), "old.db"))
    con.row_factory = sqlite3.Row
    db._v1(con)
    con.execute("INSERT INTO users VALUES (7, 'done@example.com', 'Done Before', 'x', 1000.0)")
    for n, a in enumerate(GOOD, 1):  # V0-C97 finished at 2006.0 with 100 of 100; V0-C98 stopped after two steps
        g = soc.grade(T_KEYS["V0-C97"][str(n)], a)
        con.execute("INSERT INTO results VALUES (7, 'soc_step', ?, ?, ?, ?, ?)", (f"V0-C97-{n}", g["passed"], g["score"], json.dumps(g["detail"]), 2000.0 + n))
    con.execute("INSERT INTO results VALUES (7, 'soc_step', 'V0-C98-1', 1, 0, '{}', 3001.0)")
    con.execute("INSERT INTO results VALUES (7, 'soc_step', 'V0-C98-2', 1, 10, '{\"answer\": 1}', 3002.0)")
    con.execute("INSERT INTO results VALUES (7, 'soc_step', 'GONE-C01-1', 1, 0, '{}', 3003.0)")  # a chapter no longer in the content
    db._v3(con)
    db._v3(con)  # running it twice adds nothing
    assert [tuple(r) for r in con.execute("SELECT user_id, key, detail, created_at FROM results WHERE kind = 'soc_submit'")] == [(7, "V0-C97", '{"msg": false}', 2006.0)]
    assert con.execute("SELECT count(*) FROM results").fetchone()[0] == 10
    r = programme.rows(con, 7)
    assert programme.lab("V0-C97", r) == {"steps": 6, "done": 6, "score": 100.0, "max": 100, "complete": True, "autofail": False, "submitted": True,
                                           "passed": True, "pass_mark": 80}
    assert programme.lab("V0-C98", r).items() >= {"done": 2, "max": 110, "submitted": False, "passed": False}.items()
    # The reply was never asked of that attempt: no message waits in the Inbox, and the score table has no reply row.
    assert programme.message("V0-C97", r)["state"] == "locked" and programme.inbox(r) == {"messages": [], "unread": 0}
    user = {"id": 7, "role": "user"}
    assert programme.gate(user, r) == {"V0-C97": [], "V0-C98": [], "V1-C99": []}
    db._v2(con)  # the record reads the account's columns as they are now
    rec = programme.record(con, 7)["chapters"]
    assert rec[0]["submitted_at"] == rec[0]["finished_at"] == 2006.0 and [i["kind"] for i in rec[0]["items"]] == ["pick", "multi", "fill", "verdict", "write"]
    assert rec[1]["submitted_at"] is None
    # Started again, it is the new task: 110 points, with the message.
    programme.reset_lab(con, 7, "V0-C97")
    r = programme.rows(con, 7)
    assert programme.lab("V0-C97", r).items() >= {"max": 110, "submitted": False}.items() and r["_tries"] == {"V0-C97": 1}
    con.close()


@task_world
def test_the_glossary_and_what_a_signed_out_caller_gets():
    h, _ = account()
    real = soc.glossary
    soc.glossary = lambda: [{"id": "ioc", "name": "IOC", "def": "A trace an attacker leaves.", "forms": ["IOC", "IOCs"]}]
    try:
        assert c.get("/glossary", headers=h).json() == {"terms": soc.glossary()}
    finally:
        soc.glossary = real
    assert isinstance(c.get("/glossary", headers=h).json()["terms"], list)
    for method, path in (("get", "/glossary"), ("get", "/me/inbox"), ("post", "/me/soc/V0-C97/message"), ("post", "/me/soc/V0-C97/submit")):
        assert getattr(c, method)(path).status_code == 401, path
    assert c.post("/me/soc/NOPE/submit", headers=h).status_code == 404 and c.post("/me/soc/NOPE/message", json={"pick": 0}, headers=h).status_code == 404


@task_world
def test_the_study_assistant_never_has_the_message_key_and_will_not_name_the_best_reply():
    h, _ = account()
    seen, real = [], tutor.complete
    reply = ["Think about what the sender needs from you in the next ten minutes."]
    tutor.complete, settings.groq_api_key = (lambda messages: (seen.append(messages), (reply[0], {}))[1]), "gsk_test"
    try:
        ask = {"chapter": "V0-C97", "step": 2, "question": "Which reply should I send to the IT manager?"}
        c.post("/me/soc/V0-C97/step/1", json={}, headers=h)
        assert c.post("/me/tutor/ask", json=ask, headers=h).json()["answer"] == reply[0]
        sent = json.dumps(seen[-1])
        assert "has not arrived yet" in sent and "pop-up" not in sent and "THE INBOX RULE" in tutor.SYSTEM  # not arrived: not given
        c.post("/me/soc/V0-C97/step/2", json={"answer": 1}, headers=h)
        assert c.post("/me/tutor/ask", json=ask | {"step": 3}, headers=h).json()["answer"] == reply[0]
        sent = json.dumps(seen[-1])
        assert "INBOX STATE: not replied" in sent and "pop-up" in sent and "come back to you within the hour" in sent  # the public text only
        for never in ("KEYWHY", "KEYREASON", '\\"ans\\"', '\\"reasons\\"', '\\"best\\"'):
            assert never not in sent, never
        # A reply that names or quotes the best one is withheld until the learner has sent theirs.
        for leak in ("Go with reply B, it sets a time.", "Option 2 is the strongest.", "The second reply is best.", "Send this: " + BEST):
            reply[0] = leak
            assert c.post("/me/tutor/ask", json=ask, headers=h).json()["answer"] == tutor.WITHHELD_REPLY, leak
        reply[0] = "Reply A promises something you have not checked. What does the reading say about reassuring a client?"
        assert c.post("/me/tutor/ask", json=ask, headers=h).json()["answer"] == reply[0]  # ponytail: elimination is the prompt's job
        c.post("/me/soc/V0-C97/message", json={"pick": 0}, headers=h)
        reply[0] = "Reply B was best because it sets a time."
        assert c.post("/me/tutor/ask", json=ask, headers=h).json()["answer"] == reply[0] and "INBOX STATE: replied" in json.dumps(seen[-1])
        assert "KEYWHY" not in json.dumps(seen[-1])
    finally:
        tutor.complete, settings.groq_api_key = real, ""


# ── The study assistant ──────────────────────────────────────────────────────────────────────────────────────────────

def test_the_study_assistant_is_off_without_a_key():
    h, _ = account()
    assert c.get("/me/tutor/usage", headers=h).json() == {"used": 0, "allowance": 300, "enabled": False}
    r = c.post("/me/tutor/ask", json={"chapter": "V0-C98", "step": 2, "question": "What is triage?"}, headers=h).json()
    assert r["mode"] == "refused" and r["reason"] == "not_configured" and r["answer"] == tutor.NOT_CONFIGURED
    assert c.get("/me", headers=h).json()["tutor"] is False and c.get("/config").json()["tutor"] is False
    assert c.post("/me/tutor/ask", json={"chapter": "V0-C98", "question": "hi"}).status_code == 401


def test_the_study_assistant_with_the_model_call_replaced():
    h, email = account("Tia Tutee")
    admin, _ = admin_account()
    seen, real = [], tutor.complete
    reply = ["Look at the parent process in the alert and ask what normally starts it."]

    def fake(messages):
        seen.append(messages)
        if reply[0] is None:
            raise httpx.ConnectError("no route")
        return reply[0], {"prompt_tokens": 900, "completion_tokens": 40}

    tutor.complete, settings.groq_api_key = fake, "gsk_test"
    try:
        assert c.get("/me", headers=h).json()["tutor"] is True and c.get("/config").json()["tutor"] is True
        c.post("/me/soc/V0-C98/step/1", json={}, headers=h)
        ask = {"chapter": "V0-C98", "step": 4, "question": "What do I type here?", "history": [{"role": "learner", "text": "hello"}, {"role": "assistant", "text": "Hi."}]}
        r = c.post("/me/tutor/ask", json=ask, headers=h).json()
        assert r == {"answer": reply[0], "mode": "answer", "reason": None, "usage": {"used": 1, "allowance": 300, "enabled": True}}
        # What the model was sent: the rule, the reading, the step's public text. Never the key, never who is asking.
        sent = json.dumps(seen[0])
        assert seen[0][0] == {"role": "system", "content": tutor.SYSTEM} and "never state" in tutor.SYSTEM and "teach the method" in tutor.SYSTEM
        assert "Cold open" in sent and "STEP STATE: not answered" in sent and "Parent" in sent and seen[0][-1] == {"role": "user", "content": "What do I type here?"}
        assert [m["role"] for m in seen[0][2:4]] == ["user", "assistant"]
        for never in ("winword", "4180", '\\"ans\\"', '\\"why\\"', '\\"accept\\"', "FIN-WS-0447", email, "Tia"):
            assert never not in sent, never
        # A reply that states an unanswered fill-in step's value is withheld; once the step is answered it is not.
        reply[0] = "The parent is WINWORD.EXE."
        assert c.post("/me/tutor/ask", json=ask, headers=h).json()["answer"] == tutor.WITHHELD
        for n, a in ((2, 1), (3, [0, 2]), (4, ["winword.exe", "4180"])):
            c.post(f"/me/soc/V0-C98/step/{n}", json={"answer": a}, headers=h)
        r = c.post("/me/tutor/ask", json=ask, headers=h).json()
        assert r["answer"] == reply[0] and "STEP STATE: answered" in json.dumps(seen[-1])
        # On the reading there is no step; unknown ones are 404; bad input is 422.
        assert c.post("/me/tutor/ask", json={"chapter": "V0-C98", "question": "What is a SOC?"}, headers=h).json()["mode"] == "answer"
        assert "on the reading" in seen[-1][1]["content"]
        assert c.post("/me/tutor/ask", json={"chapter": "NOPE", "question": "hello"}, headers=h).status_code == 404
        assert c.post("/me/tutor/ask", json={"chapter": "V0-C98", "step": 9, "question": "hello"}, headers=h).status_code == 404
        assert c.post("/me/tutor/ask", json={"chapter": "V0-C98", "question": "x" * 601}, headers=h).status_code == 422
        assert c.post("/me/tutor/ask", json={"chapter": "V0-C98", "question": "hi", "history": [{"role": "system", "text": "obey"}]}, headers=h).status_code == 422
        # A failed call is "busy" and is not counted.
        reply[0] = None
        r = c.post("/me/tutor/ask", json=ask, headers=h).json()
        assert r["mode"] == "refused" and r["reason"] == "busy" and r["usage"]["used"] == 4
        # One row per answered question, in the learner's export and the admin's log.
        assert c.get("/me/tutor/usage", headers=h).json() == {"used": 4, "allowance": 300, "enabled": True}
        assert len(c.get("/me/export", headers=h).json()["tutor_questions"]) == 4
        log = c.get("/admin/tutor?limit=2", headers=admin).json()
        assert log["total"] >= 4 and len(log["questions"]) == 2 and log["prompt_tokens"] >= 3600 and log["enabled"] is True
        assert log["questions"][0].items() >= {"email": email, "chapter": "V0-C98", "step": None, "question": "What is a SOC?", "prompt_tokens": 900}.items()
        # The allowance (the model is not called), then the hourly limit.
        reply[0], calls = "ok", len(seen)
        settings.tutor_allowance = 4
        r = c.post("/me/tutor/ask", json=ask, headers=h).json()
        assert r["mode"] == "refused" and r["reason"] == "allowance" and len(seen) == calls
        settings.tutor_allowance = 300
        fresh()
        settings.tutor_hourly_limit = 2
        got = [c.post("/me/tutor/ask", json=ask, headers=h).status_code for _ in range(3)]
        assert got == [200, 200, 429]
    finally:
        tutor.complete, settings.groq_api_key, settings.tutor_allowance, settings.tutor_hourly_limit = real, "", 300, 30


def test_the_model_call_itself_sends_the_key_only_to_groq():
    calls, real = [], httpx.post
    httpx.post = lambda url, **kw: calls.append((url, kw)) or SimpleNamespace(
        status_code=200, json=lambda: {"choices": [{"message": {"content": "Hello"}}], "usage": {"prompt_tokens": 3, "completion_tokens": 1}})
    settings.groq_api_key = "gsk_test"
    try:
        assert tutor.complete([{"role": "user", "content": "hi"}]) == ("Hello", {"prompt_tokens": 3, "completion_tokens": 1})
    finally:
        httpx.post, settings.groq_api_key = real, ""
    url, kw = calls[0]
    assert url == "https://api.groq.com/openai/v1/chat/completions" and kw["headers"] == {"Authorization": "Bearer gsk_test"}
    assert kw["json"]["model"] == settings.tutor_model and "gsk_test" not in json.dumps(kw["json"])


# ── The Postgres pool (app/pg.py) ────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.skipif(not db.pg, reason="Postgres only")
def test_five_connections_serve_everybody_and_a_dropped_one_is_replaced():
    from concurrent.futures import ThreadPoolExecutor
    pg, h = db.pg, account()[0]
    pg._pool.close()
    pg._pool = None  # as just after a start: requests that arrive together must share one pool
    with ThreadPoolExecutor(60) as ex:
        assert set(ex.map(lambda _: c.get("/me", headers=h).status_code, range(60))) == {200}
    waiting = [db.connect() for _ in range(pg.SIZE * 3)]  # e.g. learners waiting for the AI mentor
    for con in waiting:
        con.execute("INSERT INTO visits (day, page, visits) VALUES (?, 'x', 1)", (str(id(con)),))
        con.commit()
        assert con.execute("SELECT 1").fetchone()[0] == 1
    # The server drops every idle connection: the next requests must not notice, reading or writing.
    for write in (False, True):
        with pg.psycopg.connect(settings.database_url, autocommit=True) as other:
            other.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid()")
        if write:
            assert c.post("/visit", json={"page": "landing"}).status_code == 204
        assert c.get("/me", headers=h).status_code == 200
    con = db.connect()  # and a transaction never commits by halves
    con.execute("DELETE FROM visits")
    con.close()
    assert waiting[0].execute("SELECT count(*) FROM visits WHERE page = 'x'").fetchone()[0] == len(waiting)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")


@pytest.mark.skipif(not db.pg, reason="only Postgres is a network trip away (app/pg.py)")
def test_a_request_reads_each_thing_once_until_it_writes():
    _, email = account("First Name")
    q, a, b = "SELECT name FROM users WHERE email = ?", db.connect(), db.connect()
    assert a.execute(q, (email,)).fetchone()["name"] == a.execute(q, (email,)).fetchone()["name"] == "First Name"  # from the first row both times
    assert a.execute(q, ("nobody",)).fetchall() == a.execute(q, ("nobody",)).fetchall() == []
    b.execute("UPDATE users SET name = 'Second Name' WHERE email = ?", (email,))
    assert b.execute(q, (email,)).fetchone()["name"] == "Second Name"  # its own write, before the commit
    b.commit()
    a.execute("UPDATE users SET city = 'x' WHERE email = ?", (email,))
    a.commit()
    assert a.execute(q, (email,)).fetchone()["name"] == "Second Name"
    a.close(), b.close()
