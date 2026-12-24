"""The weekly knowledge checks (KC-01 … KC-14) and the two tier exams (SOC100, SOC101).

Rules, payloads and what was taken from GRC Mentor: docs/desk-parity/KC_EXAM.md. Papers and keys are built by
scripts/build_checks.py into _seed/soc_checks.json (no answer in it) and _seed/soc_check_keys.json. A key, an
explanation or which option is right leaves this module only in review(), which needs a marked attempt of the caller's.

Marking is deterministic against the key (no model call, no person). A result gates nothing: not a task, not a
certificate.

Storage: no table of its own. One `results` row per attempt, kind 'soc_check', key '<check id>#<n>', created_at = when
it started; score and passed are NULL until it is marked; detail = {"at", "right", "total", "answers": [[question id,
[option indexes in file order]]], "timed_out"?}. programme.all_rows ignores the kind, so nothing else reads these rows.

The paper of an attempt (question order, option order) is derived from (user, check, attempt, question) each time it is
asked for and never stored, so a reload shows the same paper and a new attempt a new order.
"""

from __future__ import annotations

import hashlib
import json
import random
import sqlite3
import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app import core, programme, soc
from app.config import settings
from app.core import Db, current_user

router = APIRouter()
KIND = "soc_check"
GRACE_S = 60  # a submit sent as the clock ran out still arrives
TIMED_OUT = "The time for this sitting ran out, so it scored 0%."


def public() -> dict:
    return soc._read("soc_checks.json") or {"order": [], "items": {}}


def keys() -> dict:
    return soc._read("soc_check_keys.json")


def _check(cid: str) -> dict:
    c = public()["items"].get(cid)
    if not c:
        raise HTTPException(status_code=404, detail="Unknown check")
    return c


# ── The paper: derived, never stored ─────────────────────────────────────────────────────────────────────────────────

def _h(*parts: object) -> int:
    return int(hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:16], 16)


def _order(uid: int, cid: str, n: int, q: dict) -> list[int]:
    """Shown position -> the option's index in the file, for this learner, check, attempt and question."""
    order = list(range(len(q["opt"])))
    random.Random(_h(uid, cid, n, q["id"])).shuffle(order)
    return order


def _questions(uid: int, c: dict, n: int) -> list[dict]:
    return sorted(c["questions"], key=lambda q: _h(uid, c["id"], n, "order", q["id"]))


def _clock(c: dict, a: dict, now: float) -> dict:
    ends = a["started_at"] + c["minutes"] * 60 if c["minutes"] else None
    return {"attempt": a["n"], "started_at": a["started_at"], "ends_at": ends, "seconds_left": max(0, int(ends - now)) if ends else None}


def paper(uid: int, c: dict, a: dict, now: float) -> dict:
    """The attempt in progress as the learner sees it. Built from the public file only: it cannot hold a key."""
    qs = []
    for q in _questions(uid, c, a["n"]):
        order = _order(uid, c["id"], a["n"], q)
        qs.append({k: q[k] for k in ("id", "kind", "pick", "q", "show")} | {"opt": [q["opt"][i] for i in order]})
    return _clock(c, a, now) | {"questions": qs}


# ── Attempts ─────────────────────────────────────────────────────────────────────────────────────────────────────────

def _all(con: sqlite3.Connection, uid: int, kind: str = KIND) -> dict[str, list[dict]]:
    """check id -> the learner's attempts, in order. app/queues.py reads its own kind through this."""
    out: dict[str, list[dict]] = {}
    for key, passed, score, detail, at in con.execute(
            "SELECT key, passed, score, detail, created_at FROM results WHERE user_id = ? AND kind = ?", (uid, kind)):
        cid, _, n = key.rpartition("#")
        out.setdefault(cid, []).append({"n": int(n), "started_at": at, "score": score, "passed": passed, "detail": json.loads(detail or "{}"), "was": detail})
    for v in out.values():
        v.sort(key=lambda a: a["n"])
    return out


def save(con: sqlite3.Connection, uid: int, kind: str, key: str, a: dict) -> bool:
    """Writes attempt `a` back, only over the unmarked row it was read from. False when another request (a second tab, an
    autosave) wrote it in between: nothing is written, so marks are never lost under an older copy."""
    return con.execute("UPDATE results SET passed = ?, score = ?, detail = ? WHERE user_id = ? AND kind = ? AND key = ? AND score IS NULL AND detail = ?",
                       (a["passed"], a["score"], json.dumps(a["detail"]), uid, kind, key, a["was"])).rowcount == 1


def _store(con: sqlite3.Connection, uid: int, cid: str, a: dict, right: int, total: int, answers: list, pass_mark: int, at: float, timed_out: bool = False) -> bool:
    a["detail"] = {"at": at, "right": right, "total": total, "answers": answers} | ({"timed_out": True} if timed_out else {})
    a["score"], a["passed"] = round(100 * right / total), int(right * 100 >= pass_mark * total)
    return save(con, uid, KIND, f"{cid}#{a['n']}", a)


def _expire(con: sqlite3.Connection, uid: int, c: dict, atts: list[dict], now: float) -> None:
    """A timed sitting left open past its limit is closed at 0: it used an attempt. Worked out from the start time on
    every read, so it holds whether or not this write is kept.
    ponytail: nothing answered in time is kept, because picks are not saved as they are made. The screen submits at
    zero on its own; saving picks as GRC Mentor does (services/desk_kc.py save_picks) is the upgrade."""
    for a in atts:
        if a["score"] is None and c["minutes"] and now > a["started_at"] + c["minutes"] * 60 + GRACE_S:
            _store(con, uid, c["id"], a, 0, len(c["questions"]), [], c["pass_mark"], a["started_at"] + c["minutes"] * 60, timed_out=True)


def _why_closed(c: dict, user: dict, r: dict, atts: list[dict]) -> str | None:
    """None when the learner may take it. A check opens once its week's tasks are submitted, an exam once its tier's
    are (as GRC Mentor: a check follows the work). Started once, it never locks again; admins and UNLOCK_ALL_TASKS
    are not gated, as for tasks (programme.gate)."""
    if atts or settings.unlock_all_tasks or user["role"] == "admin":
        return None
    content, ids = soc.content(), soc.task_ids()
    chs = content["chapters"]
    # An extra task (soc.is_extra) holds nothing back, and no question is about it.
    mine = [cid for cid in content["order"] if not soc.is_extra(chs[cid]) and (soc.prog_week(chs[cid]) == c["week"] if c["kind"] == "check" else chs[cid]["tier"] == c["tier"])]
    missing = [ids[cid] for cid in mine if cid not in r["_sub"]]
    if not missing:
        return None
    if len(missing) > 3:
        return f"Opens once you submit every {c['tier'].upper().replace('SOC', 'SOC ')} task: {len(missing)} still to go."
    return f"Opens once you submit {programme.ids_text(missing)}."


def summary(c: dict, atts: list[dict], closed: str | None, now: float) -> dict:
    marked = [a for a in atts if a["score"] is not None]
    live = next((a for a in atts if a["score"] is None), None)
    best = max((a["score"] for a in marked), default=None)
    return {"id": c["id"], "kind": c["kind"], "title": c["title"], "week": c["week"], "tier": c["tier"],
            "questions": len(c["questions"]), "minutes": c["minutes"], "pass_mark": c["pass_mark"], "attempts_allowed": c["attempts"],
            "attempts_used": len(marked), "attempts_left": max(0, c["attempts"] - len(atts)) if c["attempts"] else None,
            # Best score kept: the highest of the marked attempts, and passed if any of them passed.
            "best_score": int(best) if best is not None else None, "passed": any(a["passed"] for a in marked) if marked else None,
            "open": closed is None, "why_closed": closed, "live": _clock(c, live, now) if live else None,
            "attempts": [{"n": a["n"], "score": int(a["score"]), "passed": bool(a["passed"]), "right": a["detail"].get("right"),
                          "total": a["detail"].get("total"), "started_at": a["started_at"], "at": a["detail"].get("at"),
                          "timed_out": bool(a["detail"].get("timed_out"))} for a in marked]}


def overview(con: sqlite3.Connection, user: dict, r: dict | None = None) -> dict:
    """{"checks": the 14 in week order, "exams": the 2}: every one with this learner's standing. One query."""
    r = r if r is not None else programme.rows(con, user["id"])
    mine, now, p = _all(con, user["id"]), time.time(), public()
    out: dict[str, list] = {"checks": [], "exams": []}
    for cid in p["order"]:
        c, atts = p["items"][cid], mine.get(cid, [])
        _expire(con, user["id"], c, atts, now)
        out["exams" if c["kind"] == "exam" else "checks"].append(summary(c, atts, _why_closed(c, user, r, atts), now))
    return out


def exam_live(con: sqlite3.Connection, uid: int) -> bool:
    """An exam sitting of this learner's is running, clock not yet out. tutor.exam_open reads it: the AI mentor is off."""
    now, items = time.time(), public()["items"]
    for key, at in con.execute("SELECT key, created_at FROM results WHERE user_id = ? AND kind = ? AND score IS NULL", (uid, KIND)):
        c = items.get(key.rpartition("#")[0])
        if c and c["kind"] == "exam" and now <= at + (c["minutes"] or 0) * 60 + GRACE_S:
            return True
    return False


def export(con: sqlite3.Connection, uid: int) -> list[dict]:
    """For GET /me/export: every attempt and what the learner chose (option indexes in file order). No key."""
    return [{"check": cid, "attempt": a["n"], "started_at": a["started_at"], "score": a["score"], "passed": a["passed"]} | a["detail"]
            for cid, atts in sorted(_all(con, uid).items()) for a in atts]


def review(uid: int, c: dict, a: dict) -> dict:
    """A marked attempt, question by question, in the order it was shown: what was chosen, what is right, and why.
    The only place the key is read out."""
    ks, content, ids, d = keys()[c["id"]], soc.content()["chapters"], soc.task_ids(), a["detail"]
    # Questions are only ever added at the end of a file, so the first `total` are the ones this attempt was asked.
    c = c | {"questions": c["questions"][:d.get("total")]}
    got = {q: set(picks) for q, picks in a["detail"].get("answers", [])}
    qs = []
    for q in _questions(uid, c, a["n"]):
        k, order = ks[q["id"]], _order(uid, c["id"], a["n"], q)
        mine = got.get(q["id"], set())
        chapter, sec = k["ref"]
        qs.append({k2: q[k2] for k2 in ("id", "kind", "pick", "q", "show")} | {
            "opt": [q["opt"][i] for i in order],
            "picked": sorted(order.index(i) for i in mine if i in order), "correct": sorted(order.index(i) for i in k["ans"]),
            "right": mine == set(k["ans"]), "why": k["why"],
            "ref": {"chapter": chapter, "task_id": ids.get(chapter), "title": content.get(chapter, {}).get("title"), "sec": sec}})
    return {"attempt": a["n"], "score": int(a["score"]), "passed": bool(a["passed"]), "right": d.get("right"), "total": d.get("total"),
            "at": d.get("at"), "timed_out": bool(d.get("timed_out")), "questions": qs}


# ── Routes ───────────────────────────────────────────────────────────────────────────────────────────────────────────

def _mine(cid: str, user: dict, con: sqlite3.Connection) -> tuple[dict, list[dict], str | None, float]:
    """(the check, the caller's attempts with a run-out sitting closed, why it is closed or None, now)."""
    c, now = _check(cid), time.time()
    atts = _all(con, user["id"]).get(cid, [])
    _expire(con, user["id"], c, atts, now)
    return c, atts, _why_closed(c, user, programme.rows(con, user["id"]), atts), now


@router.get("/me/checks")
def get_checks(user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    return overview(con, user)


@router.get("/me/checks/{cid}")
def get_check(cid: str, user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    """The check's standing and, when a sitting is in progress, its paper (so a reload carries on)."""
    c, atts, closed, now = _mine(cid, user, con)
    live = next((a for a in atts if a["score"] is None), None)
    return {"check": summary(c, atts, closed, now), "paper": paper(user["id"], c, live, now) if live else None}


@router.post("/me/checks/{cid}/start")
def post_start(cid: str, user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    """Starts the next attempt and stamps its start, or returns the one in progress: one sitting at a time.
    ponytail: every attempt is the same questions in a new order, and the last review showed their answers. A bank
    larger than the paper with an unseen-first draw (GRC Mentor's form_qids) is the upgrade if a retake must be fresh."""
    c, atts, closed, now = _mine(cid, user, con)
    if closed:
        raise HTTPException(status_code=409, detail=closed)
    live = next((a for a in atts if a["score"] is None), None)
    if not live:
        if c["attempts"] and len(atts) >= c["attempts"]:
            raise HTTPException(status_code=409, detail="No attempt is left.")
        core.hit(f"check:{user['id']}", 30, 3600)
        live = {"n": len(atts) + 1, "started_at": now, "score": None, "passed": None, "detail": {}}
        con.execute("INSERT OR IGNORE INTO results (user_id, kind, key, detail, created_at) VALUES (?, ?, ?, '{}', ?)",
                    (user["id"], KIND, f"{cid}#{live['n']}", now))
        atts.append(live)
    return {"check": summary(c, atts, None, now), "paper": paper(user["id"], c, live, now)}


class AnswerIn(BaseModel):
    q: str = Field(max_length=40)
    picks: list[int] = Field(max_length=10)  # positions as shown on the paper; empty = not answered


class SubmitIn(BaseModel):
    attempt: int = Field(ge=1)
    answers: list[AnswerIn] = Field(max_length=200)


@router.post("/me/checks/{cid}/submit")
def post_submit(cid: str, body: SubmitIn, user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    """Marks the sitting in progress and returns its review. A question left out is wrong. A multi-select is right
    only when exactly the right options are ticked (no part marks: the paper says how many to choose)."""
    c, atts, _, now = _mine(cid, user, con)
    a = next((x for x in atts if x["n"] == body.attempt), None)
    if not a or a["score"] is not None:
        raise HTTPException(status_code=409, detail=TIMED_OUT if a and a["detail"].get("timed_out") else "This attempt is not in progress.")
    by_id = {q["id"]: q for q in c["questions"]}
    answers = []
    for x in body.answers:
        q = by_id.get(x.q)
        if not q or any(x.q == q2 for q2, _ in answers) or len(set(x.picks)) != len(x.picks) \
                or any(not 0 <= p < len(q["opt"]) for p in x.picks) or (q["kind"] == "single" and len(x.picks) > 1):
            raise HTTPException(status_code=422, detail="An answer is not on this paper.")
        order = _order(user["id"], cid, a["n"], q)
        answers.append([x.q, sorted(order[p] for p in x.picks)])
    ks = keys()[cid]
    right = sum(set(picks) == set(ks[q]["ans"]) for q, picks in answers)
    if not _store(con, user["id"], cid, a, right, len(c["questions"]), answers, c["pass_mark"], now):
        raise HTTPException(status_code=409, detail="This attempt is not in progress.")  # sent twice: the first one stands
    return {"check": summary(c, atts, None, now), "review": review(user["id"], c, a)}


@router.get("/me/checks/{cid}/attempts/{n}")
def get_attempt(cid: str, n: int, user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    """The review of one of the caller's own marked attempts. Rows are read by the caller's id, so nobody else's."""
    c, atts, _, _ = _mine(cid, user, con)
    a = next((x for x in atts if x["n"] == n), None)
    if not a:
        raise HTTPException(status_code=404, detail="No such attempt")
    if a["score"] is None:
        raise HTTPException(status_code=409, detail="Submit this attempt first.")
    return {"review": review(user["id"], c, a)}
