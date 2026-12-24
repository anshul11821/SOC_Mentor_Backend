"""What is worked out from a learner's answered steps: their record, their tasks (order, Inbox message, submission),
their certificates, their CV. And the two operations that remove work: restarting a task and deleting an account. Shared by the learner routes, the admin routes
and the scripts.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import time
from datetime import datetime, timezone

from app import db, orgs, soc
from app.config import settings

VALIDITY_YEARS = 3  # what the profession's own credentials use (CISSP, CISM); as GRC Mentor
DISTINCTION_PERCENT = 90
PROFILE_FIELDS = ("first_name", "last_name", "country", "city", "phone", "qualification", "linkedin", "timezone")


def me_out(u: dict) -> dict:
    """The account as its owner (or an admin) sees it. Never the password hash."""
    return {"id": u["id"], "email": u["email"], "name": u["name"], "role": u["role"]} | {f: u[f] for f in PROFILE_FIELDS} | {
        "is_profile_complete": bool(u["is_profile_complete"]), "email_verified": bool(u["email_verified"]),
        "terms_version": u["terms_version"], "terms_accepted_at": u["terms_accepted_at"], "started_at": u["created_at"]}


def all_rows(con: sqlite3.Connection, user_ids: list[int] | None = None) -> dict[int, dict]:
    """user -> that learner's rows (see rows), for the given learners or everyone with any."""
    q, args = "SELECT user_id, kind, key, passed, score, detail, created_at FROM results", []
    if user_ids is not None:
        q += f" WHERE user_id IN ({','.join('?' * len(user_ids))})"
        args = list(user_ids)
    out: dict[int, dict] = {}
    for uid, kind, key, passed, score, detail, at in con.execute(q, args):
        r = out.setdefault(uid, {"_tries": {}, "_sub": {}})
        if kind == soc.TRY:
            r["_tries"][key] = int(score or 0)
            r.setdefault("_first", {})[key] = at  # when the task was first answered, before any restart (reset_lab)
        elif kind == soc.SUBMIT:
            r["_sub"][key] = {"at": at, "msg": bool(json.loads(detail or "{}").get("msg"))}
        elif kind == soc.STEP:
            ch, _, n = key.rpartition("-")
            r.setdefault(ch, {})[n] = {"passed": bool(passed), "score": score, "detail": json.loads(detail) if detail else None, "at": at}
    return out


def rows(con: sqlite3.Connection, uid: int) -> dict[str, dict]:
    """One learner's work: chapter -> step key -> row (the Inbox reply under soc.MSG); plus "_tries" -> chapter ->
    restarts counted (a row with 0 marks a task cleared by support), "_sub" -> chapter -> {"at", "msg"} for each
    submitted task, and "_org" -> chapter -> the learner's client label for each task shown at their own client
    (orgs.skins). Every reader of a chapter or its key takes this and asks orgs.chapter / orgs.keys, so it needs no
    user id; rows built any other way have no "_org" and read the chapter as written. Work stored under a task's older
    names is read in the names it has now (orgs.mend)."""
    r = all_rows(con, [uid]).get(uid) or {"_tries": {}, "_sub": {}}
    org = orgs.skins(con, uid)
    return r | {cid: orgs.mend(cid, label, r[cid]) for cid, label in org.items() if cid in r} | {"_org": org}


def lab(cid: str, r: dict) -> dict:
    # `browse`: under the UNLOCK_ALL_TASKS test shortcut every step can be opened and read out of order. Answers are
    # still taken in order (post_step), so `done` keeps meaning "steps 1..done are answered".
    return soc.lab_summary(cid, r.get(cid, {}), r["_sub"].get(cid)) | ({"browse": True} if settings.unlock_all_tasks else {})


# ── Tasks (docs/TASKS.md): the order gate, the Inbox message, submitting ─────────────────────────────────────────────

SEALED = "This task is submitted. Start it again to answer."
REPLY_FIRST = "Reply to your message in the Inbox first."


def gate(user: dict, r: dict) -> dict[str, list[str]]:
    """chapter -> every task id still to submit before it opens, in order; [] when it is open. Inside a tier a task
    opens when every earlier one is submitted (passed or not); the tiers are independent; dates lock nothing. An extra
    task waits like any other and is never waited for. A task with any work, a submission or a restart on record never
    locks again. Admins, and everyone under UNLOCK_ALL_TASKS, are not gated."""
    c, ids = soc.content(), soc.task_ids()
    free = settings.unlock_all_tasks or user["role"] == "admin"
    out: dict[str, list[str]] = {}
    todo: dict[str, list[str]] = {}  # tier -> the ordinary tasks so far that are not submitted
    for cid in c["order"]:
        tier = c["chapters"][cid]["tier"]
        started = bool(r.get(cid)) or cid in r["_sub"] or cid in r["_tries"]
        out[cid] = [] if free or started else list(todo.get(tier, []))
        if cid not in r["_sub"] and not soc.is_extra(c["chapters"][cid]):
            todo.setdefault(tier, []).append(ids[cid])
    return out


def ids_text(ids: list[str]) -> str:
    return ids[0] if len(ids) == 1 else f"{', '.join(ids[:-1])} and {ids[-1]}"


def submit_first(need: list[str]) -> str:
    """The whole condition in one sentence. Naming only the first of several would not be true."""
    return f"Submit {ids_text(need)} first." if len(need) <= 3 else \
        f"Submit every task before this one first: {len(need)} still to go, starting with {need[0]}."


def locked_out(need: list[str]) -> dict:
    """What a reply says about a task's lock. `locked_by` is only the next task to submit; `locked_why` is the reason."""
    return {"open": not need, "locked_by": need[0] if need else None, "locked_why": submit_first(need) if need else None}


def message(cid: str, r: dict) -> dict | None:
    """The task's Inbox message as this learner has it: {state, at, hold_step, released_at, result?}; None when the
    task has no message. It is released when the learner reaches step `at` (every step before it answered); the step
    after `at` waits for the reply (hold_step is None when `at` is the last step: then Submit waits). `result`, the
    only place the key is read, exists once the reply is recorded."""
    ch = orgs.chapter(cid, r)
    m, key = (ch.get("task") or {}).get("msg"), orgs.keys(cid, r).get(soc.MSG)
    if not m or not key:
        return None
    mine, sub = r.get(cid, {}), r["_sub"].get(cid)
    at = m["at"]
    out = {"state": "locked", "at": at, "hold_step": at + 1 if at < len(ch["lab"]["steps"]) else None, "released_at": None}
    if soc.MSG in mine:
        row = mine[soc.MSG]
        out |= {"state": "answered", "result": {"pick": (row["detail"] or {}).get("pick"), "correct": row["passed"], "score": row["score"],
                                                 "best": key["ans"], "why": key["why"], "reasons": key["reasons"]}}
    elif all(str(n) in mine for n in range(1, at)) and not (sub and not sub["msg"]):  # not in a task sealed before messages
        out["state"] = "waiting"
    if out["state"] != "locked":
        out["released_at"] = mine.get(str(at - 1), {}).get("at")
    return out


def submit_why(cid: str, r: dict, need: list[str]) -> str | None:
    """The one thing still missing before this task can be submitted; None when nothing is (or it already is)."""
    if cid in r["_sub"]:
        return None
    if need:
        return submit_first(need)
    mine = r.get(cid, {})
    for n in soc.keys().get(cid, {}):
        if n != soc.MSG and n not in mine:
            return f"Answer step {n} first"
    m = message(cid, r)
    return REPLY_FIRST if m and m["state"] != "answered" else None


def submit(con: sqlite3.Connection, uid: int, cid: str) -> None:
    """Seals the task. The row says whether the Inbox reply was part of what was asked, so the score keeps the maximum
    it was earned against if the content changes later."""
    con.execute("INSERT OR IGNORE INTO results (user_id, kind, key, passed, detail, created_at) VALUES (?, ?, ?, 1, ?, ?)",
                (uid, soc.SUBMIT, cid, json.dumps({"msg": soc.MSG in soc.keys().get(cid, {})}), time.time()))


def served(ch: dict, msg: dict | None, locked: bool) -> dict:
    """The chapter as this learner may have it now. The message's text and replies are held back until it arrives; a
    locked task keeps its brief and its step titles and loses every step's data, options and help."""
    out = dict(ch)
    if msg and msg["state"] == "locked":
        out["task"] = ch["task"] | {"msg": {k: ch["task"]["msg"][k] for k in ("at", "role")}}
    if locked:
        out["lab"] = ch["lab"] | {"steps": [{k: s.get(k) for k in ("n", "kind", "t", "pts")} for s in ch["lab"]["steps"]]}
    return out


def task_head(cid: str, ch: dict, r: dict, ids: dict[str, str]) -> dict:
    t = ch.get("task") or {}
    return {"task_id": ids[cid], "task_title": t.get("title") or ch["lab"]["title"],
            "submitted_at": r["_sub"][cid]["at"] if cid in r["_sub"] else None}


def inbox(r: dict) -> dict:
    """Every message that has arrived, newest first."""
    c, ids = soc.content(), soc.task_ids()
    out = []
    for cid in c["order"]:
        m = message(cid, r)
        if m and m["state"] != "locked":
            ch = orgs.chapter(cid, r)
            pub = ch["task"]["msg"]
            out.append({"chapter": cid, "task_id": ids[cid], "task_title": ch["task"]["title"]}
                       | {k: pub[k] for k in ("role", "text", "opt", "ref", "at")} | {k: v for k, v in m.items() if k != "hold_step"})
    out.sort(key=lambda x: x["released_at"] or 0, reverse=True)
    return {"messages": out, "unread": sum(x["state"] == "waiting" for x in out)}


CRITICAL = " This is a critical step: getting it wrong fails the task whatever the score."


def _lost_why(kind: str, row: dict | None) -> str:
    """One sentence for a score-table row that lost points. Built from what the check recorded, never from the key."""
    d = (row or {}).get("detail") or {}
    if row is None:
        return "Not answered."
    if kind == "pick":
        return "Not the right option." + (CRITICAL if d.get("missed_critical") else "")
    if kind == "multi":
        return "A tick was wrong or missing; a wrong tick cancels a right one."
    if kind == "fill":
        right = d.get("right") or []
        return f"{sum(right)} of {len(right)} fields right."
    if kind == "verdict":
        wrong = [name for name, ok in (("the verdict", d.get("verdict_right")), ("the escalation decision", d.get("escalate_right"))) if not ok]
        return (f"Wrong: {' and '.join(wrong)}." if wrong else "The techniques ticked were not exactly the right ones.") \
            + (CRITICAL if d.get("missed_critical") else "")
    if kind == "write":
        covered = d.get("covered") or []
        return "Shorter than the minimum length, so it scored nothing." if d.get("short") else \
            f"{sum(covered)} of {len(covered)} required points covered." \
            + (" It also says the opposite of the method, so it earns half the points at most." if d.get("contradicts") else "")
    if kind == "query":  # no "rows" = answered before the step became a typed search; that mark is kept as it was
        return "The search did not return exactly the expected rows." if "rows" in d else "Not the right answer."
    return "Not the best reply."


def score_items(ch: dict, mine: dict, counts_msg: bool) -> list[dict]:
    """The score table of a submitted task: one row per graded step, then the Inbox reply."""
    out = []
    for s in ch["lab"]["steps"]:
        if s.get("pts"):
            row = mine.get(str(s["n"]))
            earned = (row or {}).get("score") or 0
            out.append({"n": s["n"], "label": s["t"], "kind": s["kind"], "worth": s["pts"], "earned": earned,
                        "lost_why": None if earned >= s["pts"] else _lost_why(s["kind"], row)})
    if counts_msg:
        row = mine.get(soc.MSG)
        earned = (row or {}).get("score") or 0
        out.append({"n": None, "label": f"Inbox reply to the {ch['task']['msg']['role']}", "kind": "msg", "worth": soc.MSG_POINTS,
                    "earned": earned, "lost_why": None if earned >= soc.MSG_POINTS else _lost_why("msg", row)})
    return out


def record(con: sqlite3.Connection, uid: int) -> dict | None:
    """The learner's whole programme, worked out from the answered steps each time it is asked. A task shown at the
    learner's own client reads as they saw it (titles, `tenant`, the score table): `yours` is its slot, and `shown_as`
    the client's name when that is a rename of the chapter's own, which is what an admin needs beside the stored
    answers. The certificates and the CV are built from this."""
    u = con.execute("SELECT name, email, created_at FROM users WHERE id = ?", (uid,)).fetchone()
    if not u:
        return None
    c, r, ids = soc.content(), rows(con, uid), soc.task_ids()
    chapters = []
    for cid in c["order"]:
        ch, mine, sub = orgs.chapter(cid, r), r.get(cid, {}), r["_sub"].get(cid)
        steps = [{"n": s["n"], "kind": s["kind"], "t": s["t"], "pts": s.get("pts", 0), "score": mine[str(s["n"])]["score"],
                  "passed": mine[str(s["n"])]["passed"], "at": mine[str(s["n"])]["at"]}
                 for s in ch["lab"]["steps"] if str(s["n"]) in mine]
        head = task_head(cid, ch, r, ids)
        chapters.append({k: ch.get(k) for k in ("id", "volume", "n", "tier", "week", "title", "tenant", "attack")}
                        | {"extra": soc.is_extra(ch), "yours": orgs.yours(cid, r), "shown_as": orgs.shown_as(cid, r)}
                        | {"lab_title": ch["lab"]["title"], "artifact": ch["lab"]["artifact"], "lab": lab(cid, r),
                           "tries": r["_tries"].get(cid, 0), "steps": steps, "finished_at": head["submitted_at"]} | head
                        | ({"items": score_items(ch, mine, sub["msg"] and soc.MSG in soc.keys().get(cid, {}))} if sub else {}))
    # ponytail: the programme starts the day the account was made; add a start-date picker if cohorts need one.
    return {"name": u[0], "email": u[1], "started_at": u[2], "pass_mark": soc.PASS_MARK, "chapters": chapters}


def reset_lab(con: sqlite3.Connection, uid: int, chapter: str, count: bool = True) -> None:
    """Forget one task's work: its answers, its Inbox reply and its submission. `chapter` must be a known id (so the
    LIKE carries no wildcard of the caller's). A learner's own restart is counted; an admin's is not, but leaves a
    row saying the task was once open, so clearing it never locks it. An issued certificate is a row of its own and stays.
    That row is dated with the task's first answer and keeps that date: the answers go, and a tier's start must not move."""
    first = con.execute("SELECT min(created_at) FROM results WHERE user_id = ? AND kind = ? AND key LIKE ?", (uid, soc.STEP, f"{chapter}-%")).fetchone()[0]
    con.execute("DELETE FROM results WHERE user_id = ? AND ((kind = ? AND key LIKE ?) OR (kind = ? AND key = ?))",
                (uid, soc.STEP, f"{chapter}-%", soc.SUBMIT, chapter))
    con.execute("INSERT INTO results (user_id, kind, key, passed, score, created_at) VALUES (?, ?, ?, 1, ?, ?) "
                "ON CONFLICT (user_id, kind, key) DO UPDATE SET score = results.score + excluded.score", (uid, soc.TRY, chapter, int(count), first or time.time()))


# ── Certificates: one per tier, issued once and stored, verifiable by anyone with the link ───────────────────────────

def cert_id(tier: str, uid: int) -> str:
    """Unchanged since the first release, so a link shared then still verifies."""
    return f"{tier}-{uid}-" + hmac.new(settings.secret.encode(), f"cert:{tier}:{uid}".encode(), hashlib.sha256).hexdigest()[:12]


def _expiry(issued_at: float) -> float:
    d = datetime.fromtimestamp(issued_at, timezone.utc)
    try:
        return d.replace(year=d.year + VALIDITY_YEARS).timestamp()
    except ValueError:  # 29 February
        return d.replace(year=d.year + VALIDITY_YEARS, day=28).timestamp()


def verify_url(cid: str) -> str:
    return f"{settings.public_site_url}/verify/{cid}"


def _tiers(rec: dict) -> dict[str, list[dict]]:
    """tier -> its ordinary tasks: what its certificate is made of. The extra tasks are not in it."""
    out: dict[str, list[dict]] = {}
    for ch in rec["chapters"]:
        if not ch["extra"]:
            out.setdefault(ch["tier"], []).append(ch)
    return out


def started_at(r: dict, tier: str) -> float | None:
    """When the learner answered the first step of this tier. A restart deletes a task's answers and keeps their first
    date (reset_lab), so the date on an issued certificate never moves."""
    c, first = soc.content(), r.get("_first", {})
    return min((at for cid in c["order"] if c["chapters"][cid]["tier"] == tier
                for at in [x["at"] for x in r.get(cid, {}).values()] + ([first[cid]] if cid in first else [])), default=None)


def queue_needs(con: sqlite3.Connection, uid: int) -> dict[str, list[dict]]:
    """tier -> what its certificate needs beside the tasks: the tier's capstone and its triage exam (SOC 101: CAP and
    L1; docs/range/QUEUE_SPEC.md J4), each with where this learner stands. A stored pass counts as it was stored,
    whichever rules marked it: nothing is marked again here. The practice queues are not in it.
    ponytail: a sitting whose clock ran out reads as in progress until the learner next opens the desk (queues._expire
    marks it then); it could not be a pass that is missing here, only a late 'no sitting is left'."""
    from app import checks, queues  # here, not at the top: both import this module
    mine, out = checks._all(con, uid, queues.KIND), {}
    for q in queues.public()["items"].values():
        if q["kind"] in ("capstone", "exam"):
            atts = mine.get(q["id"], [])
            won = [a["detail"].get("at") or 0 for a in atts if a["passed"]]
            out.setdefault(q["tier"], []).append({
                "id": q["id"], "kind": q["kind"], "title": q["title"], "week": q["week"], "passed": bool(won),
                "passed_at": min(won) if won else None, "in_progress": any(a["score"] is None for a in atts),
                "attempts_left": max(0, q["attempts"] - len(atts)) if q["attempts"] else None})
    return out


def _missing(chs: list[dict], also: list[dict]) -> list[str]:
    """What still stands between this learner and the tier's certificate, one plain sentence each. Empty = nothing."""
    out = []
    todo = [ch["task_id"] for ch in chs if not ch["lab"]["passed"]]
    if todo:
        out.append(f"Pass {todo[0]}." if len(todo) == 1 else
                   f"Pass {len(todo)} more tasks: {', '.join(todo[:-1])} and {todo[-1]}." if len(todo) <= 5 else
                   f"Pass {len(todo)} more tasks. The list below shows each one.")
    for n in also:
        if not n["passed"]:
            exam = n["kind"] == "exam"
            name, tries = ("the L1 triage exam" if exam else "the capstone shift"), ("sitting" if exam else "attempt")
            left = n["attempts_left"]
            out.append(f"Pass {name} (week {n['week']}). It is not passed and no {tries} is left, so this certificate cannot be issued as things stand."
                       if left == 0 and not n["in_progress"] else
                       f"Pass {name} (week {n['week']})." + (f" Your {tries} in progress is not finished yet." if n["in_progress"] else
                                                              "" if left is None else f" You have {left} {tries}{'' if left == 1 else 's'} left."))
    return out


def issue_due(con: sqlite3.Connection, uid: int, rec: dict | None = None) -> None:
    """Store a certificate for every tier that has none yet, whose tasks are all submitted and passed and whose
    capstone and triage exam (queue_needs: SOC 101 has both, SOC 100 neither) are passed. Called when a task is
    submitted and when certificates are read (which also covers work passed before certificates were stored). A
    certificate already stored is never looked at again: one issued before the capstone and the exam counted stays."""
    rec = rec or record(con, uid)
    if not rec:
        return
    have = {t for (t,) in con.execute("SELECT tier FROM certificates WHERE user_id = ?", (uid,))}
    needs = queue_needs(con, uid)
    for tier, chs in _tiers(rec).items():
        also = needs.get(tier, [])
        if tier in have or not all(ch["lab"]["passed"] for ch in chs) or not all(n["passed"] for n in also):
            continue
        issued = max([ch["finished_at"] or 0 for ch in chs] + [n["passed_at"] or 0 for n in also]) or time.time()
        distinction = all(ch["tries"] == 0 and ch["lab"]["score"] * 100 >= DISTINCTION_PERCENT * ch["lab"]["max"] for ch in chs)
        con.execute("INSERT OR IGNORE INTO certificates (id, user_id, tier, chapters, score, max, distinction, issued_at, expires_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (cert_id(tier, uid), uid, tier, len(chs), round(sum(ch["lab"]["score"] for ch in chs), 1),
                     sum(ch["lab"]["max"] for ch in chs), distinction, issued, _expiry(issued)))


def _status(expires_at: float) -> str:
    return "expired" if expires_at <= time.time() else "issued"


def certs(con: sqlite3.Connection, uid: int) -> list[dict]:
    """One entry per tier: a stored certificate, or a preview of what is still to do."""
    rec = record(con, uid)
    issue_due(con, uid, rec)
    stored = {r["tier"]: r for r in con.execute("SELECT * FROM certificates WHERE user_id = ?", (uid,))}
    needs, mine = queue_needs(con, uid), all_rows(con, [uid]).get(uid, {})
    out = []
    for tier, chs in _tiers(rec).items():
        s, also = stored.get(tier), needs.get(tier, [])
        out.append({
            # `also`: the capstone and the triage exam the tier's certificate needs. `missing`: what is still to do, in
            # plain sentences; always empty once the certificate is stored, whatever `also` says (it stays issued).
            "also": also, "missing": [] if s else _missing(chs, also),
            "tier": tier, "name": rec["name"], "status": _status(s["expires_at"]) if s else "preview",
            "id": s["id"] if s else None, "verify_url": verify_url(s["id"]) if s else None,
            # A tier can grow after a certificate is issued: `chapters` is the tier today, this is what the certificate says.
            "issued_chapters": s["chapters"] if s else None,
            "started_at": started_at(mine, tier), "issued_at": s["issued_at"] if s else None, "expires_at": s["expires_at"] if s else None,
            "distinction": bool(s["distinction"]) if s else False,
            "score": s["score"] if s else round(sum(ch["lab"]["score"] for ch in chs), 1),
            "max": s["max"] if s else sum(ch["lab"]["max"] for ch in chs),
            "chapters": len(chs), "passed": sum(ch["lab"]["passed"] for ch in chs), "earned": bool(s),
            "requirements": [{"chapter": ch["id"], "title": ch["title"], "lab_title": ch["lab_title"], "passed": ch["lab"]["passed"],
                              "task_id": ch["task_id"], "task_title": ch["task_title"], "submitted": ch["lab"]["submitted"], "score": ch["lab"]["score"], "max": ch["lab"]["max"]} for ch in chs]})
    return out


UNAVAILABLE = {"valid": False, "expired": False, "status": "unavailable"}


def verify(con: sqlite3.Connection, cid: str) -> dict:
    """Public. The holder's name, the tier and the dates; never the email or an answer. An expired credential still
    verifies, as expired: the work was really done."""
    m = re.fullmatch(r"([a-z0-9]+)-(\d{1,12})-([0-9a-f]{12})", cid)
    if not m or not hmac.compare_digest(cert_id(m[1], int(m[2])), cid):
        return UNAVAILABLE
    q = "SELECT c.*, u.name FROM certificates c JOIN users u ON u.id = c.user_id WHERE c.id = ?"
    row = con.execute(q, (cid,)).fetchone()
    if not row:  # earned before certificates were stored, and its holder has not opened their own page since
        issue_due(con, int(m[2]))
        row = con.execute(q, (cid,)).fetchone()
    if not row:
        return UNAVAILABLE
    expired = _status(row["expires_at"]) == "expired"
    # ponytail: the name is the account's current name, not a copy taken at issue, so a corrected typo shows at once.
    return {"valid": not expired, "expired": expired, "status": "expired" if expired else "valid", "id": cid,
            "tier": row["tier"], "name": row["name"], "chapters": row["chapters"],
            "started_at": started_at(all_rows(con, [row["user_id"]]).get(row["user_id"], {}), row["tier"]), "issued_at": row["issued_at"],
            "expires_at": row["expires_at"], "distinction": bool(row["distinction"]), "verify_url": verify_url(cid)}


# ── The CV: compiled from passed labs, public only when its owner says so ────────────────────────────────────────────

def cv_url(slug: str | None) -> str | None:
    return f"{settings.public_site_url}/cv/{slug}" if slug else None


def new_slug(name: str) -> str:
    """Random tail, not the account id: a slug says nothing about who signed up when, and cannot be guessed."""
    return (re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "learner") + "-" + secrets.token_hex(3)


def assessments(con: sqlite3.Connection, uid: int) -> list[dict]:
    """The capstone shift and the L1 triage exam, each once it is passed: the passed attempt with the highest score, and
    when it was marked. Nothing about an attempt that did not pass, and no alert, so it can stand on a public CV."""
    from app import checks, queues  # here, not at the top: both import this module
    mine, out = checks._all(con, uid, queues.KIND), []
    for q in queues.public()["items"].values():
        won = [a for a in mine.get(q["id"], []) if a["passed"]] if q["kind"] in ("capstone", "exam") else []
        if won:
            a = max(won, key=lambda a: (a["score"], -a["n"]))
            out.append({"id": q["id"], "title": q["title"], "kind": q["kind"], "score": int(a["score"]),
                        "right": a["detail"].get("right"), "total": a["detail"].get("total"), "passed_at": a["detail"].get("at")})
    return out


def cv(con: sqlite3.Connection, u: dict) -> dict:
    """ponytail: the summary is a sentence built from the counts, not written by a model. No email, no phone.
    The counts are of the ordinary tasks; a passed extra task is listed with `extra` true and counted nowhere."""
    rec = record(con, u["id"])
    listed = [ch for ch in rec["chapters"] if ch["lab"]["passed"]]
    passed = [ch for ch in listed if not ch["extra"]]
    tiers = list(dict.fromkeys(ch["tier"] for ch in passed))
    pct = round(sum(ch["lab"]["score"] / ch["lab"]["max"] for ch in passed) * 100 / len(passed), 1) if passed else None
    summary = ("No lab passed yet." if not passed else
               f"Passed {len(passed)} hands-on SOC lab{'s' if len(passed) != 1 else ''} across {len(tiers)} "
               f"track{'s' if len(tiers) != 1 else ''} ({', '.join(t.upper() for t in tiers)}) with an average score of {pct}%: "
               "alert triage, log analysis and incident write-ups on simulated SOC evidence, each checked against an answer key.")
    return {
        "name": u["name"], "location": ", ".join(x for x in (u["city"], u["country"]) if x) or None,
        "qualification": u["qualification"], "linkedin": u["linkedin"], "summary": summary,
        "stats": {"labs_passed": len(passed), "labs_total": sum(not ch["extra"] for ch in rec["chapters"]), "average_percent": pct,
                  "first_try": sum(ch["tries"] == 0 for ch in passed)},
        "labs": [{"chapter": ch["id"], "tier": ch["tier"], "title": ch["title"], "lab_title": ch["lab_title"], "task_id": ch["task_id"], "task_title": ch["task_title"], "artifact": ch["artifact"],
                  "attack": ch["attack"], "tenant": ch["tenant"], "score": ch["lab"]["score"], "max": ch["lab"]["max"],
                  "tries": ch["tries"], "finished_at": ch["finished_at"], "extra": ch["extra"]} for ch in listed],
        "assessments": assessments(con, u["id"]),
        "skills": list(dict.fromkeys(t for ch in listed for t in (ch["attack"] or []))),  # MITRE ATT&CK technique ids
        "certificates": [{k: x[k] for k in ("tier", "id", "status", "started_at", "issued_at", "expires_at", "distinction", "verify_url")}
                         for x in certs(con, u["id"]) if x["earned"]],
        "slug": u["cv_slug"], "url": cv_url(u["cv_slug"])}


# ── Deleting an account ──────────────────────────────────────────────────────────────────────────────────────────────

def delete_account(con: sqlite3.Connection, uid: int, email: str) -> None:
    """The account and everything that hangs off it, at once. Every table with a user_id column is found rather than
    listed, so a table added later is swept without anyone remembering to add it here."""
    for table in db.user_tables(con):
        con.execute(f'DELETE FROM "{table}" WHERE user_id = ?', (uid,))
    con.execute("DELETE FROM email_codes WHERE email = ?", (email,))
    con.execute("DELETE FROM users WHERE id = ?", (uid,))
