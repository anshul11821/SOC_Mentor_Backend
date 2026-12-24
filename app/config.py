"""Every setting, read once from the environment, and the check that makes APP_ENV=production refuse to start.

"Settings, not branches": a laptop and a server run the same code; what differs is listed in .env.example and
.env.production.example. With nothing set the API behaves as local testing always has.

production_problems() is pure (it reads the Settings object only), so tests call it with no database.
"""

from __future__ import annotations

import logging
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

ROOT = Path(__file__).resolve().parents[1]
_ON = {"1", "true", "yes", "on"}


def _dotenv(path: Path) -> dict[str, str]:
    """backend/.env, KEY=value per line; a line starting with # and anything after " #" is a comment.
    ponytail: no escapes or multi-line values; quote a value to keep a " #" inside it."""
    out: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            k, eq, v = line.strip().partition("=")
            if eq and k and not k.startswith("#"):
                v = v.strip()
                out[k.strip()] = v[1:-1] if len(v) > 1 and v[0] == v[-1] and v[0] in "\"'" else v.split(" #")[0].split("	#")[0].strip()
    return out


@dataclass
class Settings:
    app_env: str = "development"
    secret: str = ""
    db_path: Path = ROOT / "data" / "soc.db"
    database_url: str = ""
    rules_dir: Path = ROOT / "detections" / "rules"  # inside this repo, so a deploy ships them
    cors_origins: list[str] = field(default_factory=lambda: ["http://localhost:3100"])
    public_site_url: str = "http://localhost:3100"
    public_api_url: str = "http://localhost:8100"
    docs_enabled: bool = True
    email_verification: bool = False
    sendgrid_api_key: str = ""
    email_from: str = ""
    support_email: str = ""
    trust_proxy_headers: bool = False
    hsts_max_age: int = 31536000
    rate_limit_auth_per_minute: int = 30
    groq_api_key: str = ""
    tutor_model: str = "openai/gpt-oss-120b"
    tutor_allowance: int = 300
    tutor_hourly_limit: int = 30
    tutor_daily_limit: int = 0  # questions one learner may ask in a day (UTC); 0 = no daily limit, as GRC Mentor
    terms_version: str = "2026-12"
    unlock_all_tasks: bool = False  # a test shortcut: every task open whatever has been submitted
    explicit: frozenset[str] = frozenset()  # the env names that were actually set

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def email_console(self) -> bool:
        """No mail provider: messages are logged instead of sent. Production cannot start in this mode."""
        return not self.sendgrid_api_key

    @property
    def tutor_enabled(self) -> bool:
        return bool(self.groq_api_key)


def load(env: Mapping[str, str] | None = None) -> Settings:
    if env is None:
        # The real environment wins over the file. DATABASE_URL counts only there: a laptop with the live address noted
        # in backend/.env must never open the live database by starting the app or running the tests.
        env = {k: v for k, v in _dotenv(ROOT / ".env").items() if k != "DATABASE_URL"} | dict(os.environ)
    get = lambda k: (env.get(k) or "").strip()  # noqa: E731
    prod = get("APP_ENV") == "production"
    flag = lambda k, default: get(k).lower() in _ON if get(k) else default  # noqa: E731
    num = lambda k, default: int(get(k)) if get(k).lstrip("-").isdigit() else default  # noqa: E731
    d = Settings()
    return Settings(
        app_env=get("APP_ENV") or "development",
        secret=get("SOC_SECRET"),
        db_path=Path(get("SOC_DB")) if get("SOC_DB") else d.db_path,
        database_url=get("DATABASE_URL"),
        rules_dir=Path(get("SOC_RULES_DIR")) if get("SOC_RULES_DIR") else d.rules_dir,
        # Production has no default origin or address: it must name its own.
        cors_origins=[o.strip().rstrip("/") for o in get("CORS_ORIGINS").split(",") if o.strip()] or ([] if prod else d.cors_origins),
        public_site_url=(get("PUBLIC_SITE_URL") or ("" if prod else d.public_site_url)).rstrip("/"),
        public_api_url=(get("PUBLIC_API_URL") or ("" if prod else d.public_api_url)).rstrip("/"),
        docs_enabled=flag("DOCS_ENABLED", not prod),
        email_verification=flag("EMAIL_VERIFICATION", prod),
        sendgrid_api_key=get("SENDGRID_API_KEY"),
        email_from=get("EMAIL_FROM"),
        support_email=get("SUPPORT_EMAIL"),
        trust_proxy_headers=flag("TRUST_PROXY_HEADERS", False),
        hsts_max_age=num("HSTS_MAX_AGE", d.hsts_max_age),
        rate_limit_auth_per_minute=num("RATE_LIMIT_AUTH_PER_MINUTE", d.rate_limit_auth_per_minute),
        groq_api_key=get("GROQ_API_KEY"),
        tutor_model=get("TUTOR_MODEL") or d.tutor_model,
        tutor_allowance=num("TUTOR_ALLOWANCE", d.tutor_allowance),
        tutor_hourly_limit=num("TUTOR_HOURLY_LIMIT", d.tutor_hourly_limit),
        tutor_daily_limit=num("TUTOR_DAILY_LIMIT", d.tutor_daily_limit),
        terms_version=get("TERMS_VERSION") or d.terms_version,
        unlock_all_tasks=flag("UNLOCK_ALL_TASKS", False),
        explicit=frozenset(k for k in env if get(k)),
    )


_PLACEHOLDERS = {"", "dummy", "changeme", "change-me", "change_me", "secret", "todo", "xxx", "test", "placeholder"}
_LOCAL = ("localhost", "127.0.0.1", "0.0.0.0")


def _placeholder(value: str) -> bool:
    v = (value or "").strip().lower()
    return v in _PLACEHOLDERS or v.startswith(("<", "dummy", "your-", "your_"))


def _local(url: str) -> bool:
    return any(h in (url or "") for h in _LOCAL)


def production_problems(s: Settings) -> tuple[list[str], list[str]]:
    """(problems that refuse startup, warnings to log). Both empty outside production."""
    if not s.is_production:
        return [], []
    problems: list[str] = []
    warnings: list[str] = []
    if _placeholder(s.secret) or len(s.secret) < 32:
        problems.append('SOC_SECRET must be a random value of at least 32 characters (python -c "import secrets; print(secrets.token_urlsafe(48))").')
    o = s.cors_origins
    if not o or "*" in o or any(_local(x) for x in o) or any(not x.startswith("https://") for x in o):
        problems.append(f"CORS_ORIGINS must list only the https production origins, no localhost or '*'; got {','.join(o)!r}.")
    for name, v in (("PUBLIC_SITE_URL", s.public_site_url), ("PUBLIC_API_URL", s.public_api_url)):
        if not v.startswith("https://") or _local(v):
            problems.append(f"{name} must be the production https address; got {v!r}.")
    if s.docs_enabled:
        problems.append("DOCS_ENABLED must be off in production: /docs and /openapi.json hand out the whole route map.")
    for name, v in (("SENDGRID_API_KEY", s.sendgrid_api_key), ("EMAIL_FROM", s.email_from), ("SUPPORT_EMAIL", s.support_email)):
        if _placeholder(v) or (name != "SENDGRID_API_KEY" and "@" not in v):
            problems.append(f"{name} is missing or a placeholder: sign-up codes, password resets and problem reports are sent by email.")
    if not s.email_verification:
        problems.append("EMAIL_VERIFICATION must be on in production: without it anyone can sign up with an address they do not own.")
    if s.unlock_all_tasks:
        problems.append("UNLOCK_ALL_TASKS must be off in production: it is a test shortcut that opens every task out of order.")
    if s.rate_limit_auth_per_minute < 1 or s.rate_limit_auth_per_minute > 120:
        problems.append("RATE_LIMIT_AUTH_PER_MINUTE must be between 1 and 120.")
    # ponytail: there is no cookie to check (the session is a bearer token). When the refresh cookie lands, refuse a
    # non-secure one here.
    if s.trust_proxy_headers:
        warnings.append("TRUST_PROXY_HEADERS is on: X-Forwarded-For is believed. Only safe behind a proxy you run that overwrites it.")
    else:
        warnings.append("TRUST_PROXY_HEADERS is off: behind a proxy every caller shares the proxy's address, and one rate limit.")
    if s.hsts_max_age <= 0:
        warnings.append("HSTS_MAX_AGE is 0: Strict-Transport-Security is not sent.")
    if not s.tutor_enabled:
        warnings.append("GROQ_API_KEY is unset: the study assistant is off.")
    warnings.append("Sign-up is open and free: there is no payment or enrolment yet.")
    return problems, warnings


def check_production(s: Settings) -> None:
    """Raise with every problem listed when production is misconfigured; log the warnings."""
    problems, warnings = production_problems(s)
    log = logging.getLogger("uvicorn.error")
    for w in warnings:
        log.warning("Production setting: %s", w)
    if problems:
        raise RuntimeError("APP_ENV=production refused to start. Fix these settings (see backend/.env.production.example):\n  - "
                           + "\n  - ".join(problems))


settings = load()
check_production(settings)
if not settings.secret and not settings.database_url:  # with Postgres, app/pg.py keeps it in the database
    # Local testing: one generated secret kept beside the database, so a restart does not sign everyone out.
    _f = settings.db_path.parent / "secret.key"
    if not _f.exists():
        _f.parent.mkdir(parents=True, exist_ok=True)
        _f.write_text(secrets.token_hex(32))
    settings.secret = _f.read_text().strip()
