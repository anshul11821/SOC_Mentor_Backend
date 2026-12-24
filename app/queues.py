"""SOC 101 alert triage queues: two graded practice queues (TQ1, TQ2), the capstone shift (CAP) and the L1 triage exam (L1).
TQ1 is the learner's own enterprise client and TQ2 their own education client (app/orgs.py, spec L). The capstone is the
enterprise client's too and the exam both clients', where the build gives a part `own` sets (docs/orgs/EXAM_ORGS_PLAN.md).

The contract is docs/range/QUEUE_SPEC.md; this module follows app/checks.py and says only where a queue differs.
Alerts and keys are built by scripts/build_queues.py into _seed/soc_queues.json (what a learner may be sent: no key in
it) and _seed/soc_queue_keys.json. A key leaves this module only in review(), and only once the spec says it may:
at once for practice, after a pass or the last attempt for the capstone and the exam (rules 3, spec M).

Marking is deterministic against the key (no model call, no person). Nothing is generated at run time. No result gates
a task. The practice queues gate nothing; a passed capstone and a passed L1 triage exam are needed for the SOC 101
certificate (programme.queue_needs, spec J4).

Storage: no table of its own. One `results` row per attempt, kind 'soc_queue', key '<item>#<n>', created_at = start;
score and passed are NULL until the last part is marked. detail = {"rules": 3, "sets": {"1": [set id]} (every attempt
started since 24 Dec 2026 and practice ones since 23 Dec: the sets it was served, by part, read by _sets ever after), "draft": {"answers": {ref: [verdict,
priority, cause]}, "note", "tickets"?}, "parts": {"1": {"at", "answers", "note"?, "points", "max", "right", "total", "hostile",
"cause", "missed", "tickets"?, ...}}, and once marked "at", "points", "max", "right", "total", "hostile", "cause", "missed",
"timed_out"?}. A stored `passed` is never worked out again: it stands as the rules of its attempt gave it.
"""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, FiniteFloat, TypeAdapter, ValidationError

from app import checks, core, orgs, programme, soc
from app.core import Db, current_user

router = APIRouter()
KIND = "soc_queue"
VERDICTS = ("TP", "BTP", "FP")
# A fresh practice set (public file: "unsettled") also offers Indeterminate and the one cause that goes with it. The
# older sets, the capstone and the exam do not: their keys were written to three verdicts.
UNSETTLED = ("IND", ["unsettled", "Nothing on this screen settles it: escalate"])
PRIORITIES = ("P1", "P2", "P3", "P4")
CAUSES = [["hostile", "Hostile activity"],
          ["authorised_change", "Authorised admin, change or patch-window work"],
          ["scanner", "The approved vulnerability scanner"],
          ["service_password", "A service account with an expired or rotated password"],
          ["travel_vpn", "A known user travelling or on the VPN"],
          ["duplicate", "A duplicate of another alert, raised by a second sensor"],
          ["noisy_rule", "A known noisy rule firing on normal activity"],
          ["broken_rule", "A broken rule that fires on everything"],
          ["user_error", "An ordinary user mistake"],
          ["business_normal", "Normal business activity for this client"]]
POINTS = (60, 20, 20)  # verdict, priority, what settles it: 100 an alert, each on its own. On the exam the score is shown and decides nothing
NOTE = {"pts": 500, "min_words": 40}  # the capstone day's handover note
# The rules of 22 Dec 2026, after the specialist's review (spec J). An attempt is stamped with RULES when it starts and
# is timed and marked by them. An attempt without the stamp was started under the first rules and keeps those, clock
# and pass rule both, so nobody's sitting changes under them. Rules 3 (24 Dec 2026, spec M) mark and time as rules 2 do;
# they change when the capstone's answers open, so a retake is not taken with the key in hand.
RULES = 3
PASS = {"practice": 85, "capstone": 80, "hostile": 95, "cause": 80}
# The seed says 90 since 23 Dec 2026 (build_queues.ITEMS). ponytail: the cap stays as a belt (a test pins it); what
# matters now is the other direction: a sitting started under the first rules keeps the 180 it was started with.
EXAM_MINUTES = 90
EXAM_MINUTES_1 = 180
PASS_RULE = {"practice": "85% of verdicts right.",
             "exam": "95% of the alerts right on hostile or not, 80% right on what settles it, and no high-severity true positive missed.",
             "capstone": "80% of the points across the three days, handover notes included, and no high-severity true positive missed on any day."}
PASS_RULE_1 = PASS_RULE | {"exam": "85% of verdicts right, and no high-severity true positive missed.",  # the first rules, for the attempts started under them
                           "capstone": "80% of the points across the three days, handover notes included."}
HELD = {"exam": "The answers open once you pass or use your last sitting.",
        "capstone": "The answers for all three days open once you pass or use your last attempt."}
HELD_2 = "The answers for all three days open once you submit day 3."  # a capstone attempt started before rules 3
TIMED_OUT = "The time for this sitting ran out. It was marked as it stood."


def public() -> dict:
    return soc._read("soc_queues.json") or {"order": [], "items": {}, "sets": {}}


def keys() -> dict:
    return soc._read("soc_queue_keys.json")


def _item(qid: str) -> dict:
    q = public()["items"].get(qid)
    if not q:
        raise HTTPException(status_code=404, detail="Unknown queue")
    return q


def _choices(sets: list[str]) -> tuple[list[str], list[list[str]]]:
    """(the verdicts, the causes) a part made of `sets` offers."""
    more = any(public()["sets"][s].get("unsettled") for s in sets)
    return [*VERDICTS, *([UNSETTLED[0]] if more else [])], [*CAUSES, *([UNSETTLED[1]] if more else [])]


def _yours(q: dict, mine: dict) -> dict:
    """The item as this learner has it (`mine` is orgs.mine). An item with a slot, a practice queue, is on the
    learner's own client: its title names the client, `client` says who that is and `next` is the set a new attempt is
    served. The capstone and the exam have no slot: each of their parts is given this learner's clients' versions as `now`
    (from the part's `own`, one {client label: set id} for each set), and one client's item is named after it."""
    m = mine.get(q.get("slot"))
    if not m:
        yours = [x["tenant"] for x in mine.values()]
        parts = [p | {"now": [next((o[t] for t in yours if t in o), s) for o, s in zip(p["own"], p.get("now") or p["sets"])]} if p.get("own") else p for p in q["parts"]]
        if parts == q["parts"]:
            return q
        names = {public()["sets"][s]["client"]["name"] for p in parts for s in p["now"]}
        return q | {"parts": parts, "plain": q["title"]} | ({"title": f"{q['title']} at {names.pop()}"} if len(names) == 1 else {})
    client = public()["sets"][m["set"]]["client"]
    return q | {"title": f"{q['title']}: {client['name']}", "client": {f: client[f] for f in ("name", "tenant", "industry")}, "next": [m["set"]]}


def _sets(q: dict, n: int, a: dict | None) -> list[str]:
    """The set ids of part n. For attempt `a`: what its row recorded when it started (detail.sets), else the item's
    own list, which is every attempt stored before 23 Dec 2026 (so TQ1 or TQ2, the set it was made on), the capstone
    and the exam. For None, the next attempt: the current set of the learner's client, else the part's `now` (the client's
    version by _yours, or the current edition by build_queues.EDITIONS), else the item's own list."""
    part = q["parts"][n - 1]
    if a is None:
        return q.get("next") or part.get("now") or part["sets"]
    return (a["detail"].get("sets") or {}).get(str(n)) or part["sets"]


# ── Marking ──────────────────────────────────────────────────────────────────────────────────────────────────────────

def _ok(answer: list, k: dict) -> list[bool]:
    # A duplicate is a second alert for one event. The chapter's definitions support both readings (the second sensor
    # was right about a harmless event: benign; no second event happened: false positive), and the keys use both, so
    # either is marked right. It can never be a true positive.
    verdict = answer[0] == k["k_verdict"] or (k["k_cause"] in ("duplicate", "noisy_rule") and answer[0] in ("BTP", "FP"))
    # k_also, fresh sets only: the neighbouring priority the evidence supports as well (build_queues.also).
    # k_also_cause: the second cause the evidence supports as well (build_queues.ALSO_CAUSE).
    return [verdict, answer[1] is not None and answer[1] in (k["k_priority"], k.get("k_also")),
            answer[2] is not None and answer[2] in (k["k_cause"], k.get("k_also_cause"))]


# ponytail: one check for the duplicate rule.
assert _ok(["BTP", "P4", "duplicate"], {"k_verdict": "FP", "k_priority": "P4", "k_cause": "duplicate"}) == [True, True, True]
# The sets key a noisy rule both ways (FP 19, BTP 5), so the same leniency applies; harmless is never TP.
assert _ok(["BTP", "P4", "noisy_rule"], {"k_verdict": "FP", "k_priority": "P4", "k_cause": "noisy_rule"})[0] is True
assert _ok(["TP", "P4", "duplicate"], {"k_verdict": "FP", "k_priority": "P4", "k_cause": "duplicate"})[0] is False
assert [_ok(["TP", p, "hostile"], {"k_verdict": "TP", "k_priority": "P2", "k_cause": "hostile"} | x)[1] for x in ({}, {"k_also": "P1"}) for p in ("P1", "P2", "P3", None)] == [False, True, False, False, True, True, False, False]
assert [_ok(["BTP", "P4", c], {"k_verdict": "BTP", "k_priority": "P4", "k_cause": "noisy_rule"} | x)[2] for x in ({}, {"k_also_cause": "business_normal"}) for c in ("noisy_rule", "business_normal", "scanner", None)] == [True, False, False, False, True, True, False, False]


def _hostile_ok(answer: list, k: dict) -> bool:
    """Hostile or not: the answer is TP exactly when the key is. Benign against false positive does not matter here.
    No verdict at all is wrong."""
    return answer[0] is not None and (answer[0] == "TP") == (k["k_verdict"] == "TP")


def high(k: dict) -> bool:
    """A high-severity true positive: the key says TP at P1 or P2."""
    return k["k_verdict"] == "TP" and k["k_priority"] in ("P1", "P2")


def mark(part: dict, sets: list[str], answers: dict, note: str = "") -> dict:
    """One part, marked whole against `sets` (the attempt's own: _sets). An alert left out, or a null, is wrong. `right` counts verdicts, `hostile` the alerts
    right on hostile or not, `cause` the alerts right on what settles it; `missed` is every high-severity true
    positive not answered TP. Raises soc.BadAnswer when the part needs a note and has none."""
    ks = keys()
    points = right = hostile = cause = total = 0
    missed = []
    for sid in sets:
        for ref, k in ks[sid]["alerts"].items():
            a = answers.get(ref) or [None, None, None]
            ok = _ok(a, k)
            points += sum(p for p, o in zip(POINTS, ok) if o)
            right += ok[0]
            hostile += _hostile_ok(a, k)
            cause += ok[2]
            total += 1
            if high(k) and a[0] != "TP":
                missed.append(ref)
    out = {"answers": answers, "points": points, "max": total * 100, "right": right, "total": total, "hostile": hostile, "cause": cause, "missed": missed}
    if part["note"]:
        # ponytail: soc.grade's keyword floor. It checks that the facts are named (each escalated alert, a host or
        # user, something to watch), not that the note is good. Ceiling and upgrade path are the ones in soc.grade.
        nk = ks[sets[0]]["note"]
        g = soc.grade(nk, note)
        out |= {"note": g["detail"]["answer"], "note_points": round(g["score"]), "covered": g["detail"]["covered"]}
        out["points"] += out["note_points"]
        out["max"] += nk["pts"]
    return out


def _rules(a: dict) -> int:
    """The rules attempt `a` was started under: RULES, or 1 for one started before 22 Dec 2026."""
    return a["detail"].get("rules", 1)


def conditions(kind: str, t: dict, rules: int = RULES) -> list[dict]:
    """Everything an attempt must meet to pass, one row each: {"key", "ok", "got", "of", "needs"} (`needs` is a
    percentage of `of`; for "missed" it is 0 and `of` is None). passed() is all of them, and a review shows them, so
    the result and its reasons cannot disagree. Exact integers, never the rounded figure.
    Practice: 85% of verdicts, under either rules.
    Exam: hostile or not right on 95% of the alerts, what settles it right on 80%, and no high-severity true positive
    missed. The 60/20/20 score does not decide it.
    Capstone: 80% of the points, and none missed on any day.
    `rules` 1 (an attempt started before the change): the exam was 85% of verdicts and none missed, the capstone 80%
    of the points alone."""
    def share(key: str, got: int, of: int, needs: int) -> dict:
        return {"key": key, "ok": got * 100 >= needs * of, "got": got, "of": of, "needs": needs}

    none = {"key": "missed", "ok": not t["missed"], "got": len(t["missed"]), "of": None, "needs": 0}
    if kind == "practice":
        return [share("right", t["right"], t["total"], PASS[kind])]
    if rules < 2:
        return [share("points", t["points"], t["max"], 80)] if kind == "capstone" else [share("right", t["right"], t["total"], 85), none]
    if kind == "capstone":
        return [share("points", t["points"], t["max"], PASS[kind]), none]
    return [share("hostile", t["hostile"], t["total"], PASS["hostile"]), share("cause", t["cause"], t["total"], PASS["cause"]), none]


def passed(kind: str, t: dict, rules: int = RULES) -> bool:
    return all(c["ok"] for c in conditions(kind, t, rules))


# ponytail: one check for the exam rule. 19 of 20 on hostile or not and 16 of 20 causes pass; a weaker cause or a miss fails.
assert passed("exam", {"hostile": 19, "cause": 16, "total": 20, "missed": []}) and not passed("exam", {"hostile": 20, "cause": 15, "total": 20, "missed": []})
assert not passed("exam", {"hostile": 19, "cause": 20, "total": 20, "missed": ["L1A-01"]}) and not passed("capstone", {"points": 9, "max": 10, "missed": ["CAP1-01"]})
assert passed("capstone", {"points": 9, "max": 10, "missed": ["CAP1-01"]}, 1)  # the first rules had no miss clause on the capstone


def _timed(q: dict, a: dict | None = None) -> dict:
    """The item with the clock that applies to attempt `a` (None: the next one). An L1 sitting under rules 2 or 3 has 90
    minutes; one started before them keeps the 180 it was started with, whatever the seed says now."""
    if q["kind"] == "exam" and q["minutes"]:
        first = a is not None and _rules(a) < 2
        return q | {"minutes": max(q["minutes"], EXAM_MINUTES_1) if first else min(q["minutes"], EXAM_MINUTES)}
    return q


def _pct(a: int, b: int) -> int:
    return 100 * a // b if b else 0  # rounded down: a figure beside a threshold never reads as met when it is not


assert _pct(10750, 13500) == 79 and _pct(4, 5) == 80


def _mark_part(con: sqlite3.Connection, uid: int, q: dict, a: dict, answers: dict, note: str, at: float, timed_out: bool = False) -> bool:
    """Marks the open part of attempt `a` and, when it was the last, the attempt. False: see checks.save."""
    d = a["detail"]
    n = len(d.get("parts", {})) + 1
    tickets = (d.get("draft") or {}).get("tickets")  # the learner's own writing: kept with the part, never marked
    d.setdefault("parts", {})[str(n)] = mark(q["parts"][n - 1], _sets(q, n, a), answers, note) | {"at": at} | ({"tickets": tickets} if tickets else {})
    d["draft"] = {}
    if n == len(q["parts"]):
        ps = list(d["parts"].values())
        d |= {"at": at, "missed": [r for p in ps for r in p["missed"]]} | {f: sum(p[f] for p in ps) for f in ("points", "max", "right", "total")}
        d |= {f: sum(p[f] for p in ps) for f in ("hostile", "cause") if all(f in p for p in ps)}  # a day marked before RULES 2 has neither
        if timed_out:
            d["timed_out"] = True
        a["score"], a["passed"] = _pct(d["points"], d["max"]), int(passed(q["kind"], d, _rules(a)))
    return checks.save(con, uid, KIND, f"{q['id']}#{a['n']}", a)


def _expire(con: sqlite3.Connection, uid: int, q: dict, atts: list[dict], now: float) -> None:
    """A timed sitting left open past its limit is marked from its saved draft (not at 0) and uses the attempt.
    ponytail: only a one-part item without a note is timed (build_queues refuses any other), so there is one part to
    close and no note to demand."""
    for a in atts:
        m = _timed(q, a)["minutes"]
        if a["score"] is None and m and now > a["started_at"] + m * 60 + checks.GRACE_S:
            _mark_part(con, uid, q, a, (a["detail"].get("draft") or {}).get("answers", {}), "", a["started_at"] + m * 60, timed_out=True)


def _bring_home(q: dict, atts: list[dict], yours: dict) -> None:
    """An open attempt started before its learner had their own clients, with nothing decided, written or submitted, is
    moved to the learner's own sets: they work for two organisations and no other. One with work in it, and a timed
    sitting, stay on the sets they were served. In memory: the first draft or submit stores it with the attempt."""
    tenants = {m["tenant"] for m in yours.values()}
    for a in atts:
        d = a["detail"]
        work = d.get("draft") or {}
        if not tenants or a["score"] is not None or q["kind"] == "exam" or d.get("parts") or work.get("note") or work.get("tickets") or any(any(x) for x in (work.get("answers") or {}).values()):
            continue
        if any(public()["sets"][s]["client"]["tenant"] not in tenants for p in q["parts"] for s in _sets(q, p["n"], a)):
            d["sets"] = {str(p["n"]): _sets(q, p["n"], None) for p in q["parts"]}


# ── What a learner is sent ───────────────────────────────────────────────────────────────────────────────────────────

def _open_part(a: dict) -> int:
    return len(a["detail"].get("parts", {})) + 1


def paper(q: dict, a: dict, now: float) -> dict:
    """The open part of the sitting in progress. Built from the public file and the learner's own draft: no key."""
    n, p, draft = _open_part(a), public(), a["detail"].get("draft") or {}
    part = q["parts"][n - 1]
    verdicts, causes = _choices(_sets(q, n, a))
    return checks._clock(_timed(q, a), a, now) | {
        "part": n, "parts_done": list(range(1, n)), "verdicts": verdicts, "priorities": list(PRIORITIES), "causes": causes,
        "note": {"min_words": NOTE["min_words"]} if part["note"] else None,
        "sets": [_shown(p, sid) for sid in _sets(q, n, a)],
        "earlier": [_shown(p, sid) for m in range(1, n) for sid in _sets(q, m, a)],  # the days already submitted: a SIEM keeps yesterday
        "draft": {"answers": draft.get("answers", {}), "note": draft.get("note", ""), "tickets": draft.get("tickets", {})}}


def _shown(p: dict, sid: str) -> dict:
    """A set as a learner is sent it, from the public file."""
    return {"id": sid, "client": p["sets"][sid]["client"], "alerts": p["sets"][sid]["alerts"]}


def summary(q: dict, atts: list[dict], closed: str | None, now: float) -> dict:
    """`q` as _yours gave it: a practice queue's title names the learner's client, `client` says who that is (None on
    the capstone and the exam) and `alerts` counts the set a new attempt is served."""
    marked = [a for a in atts if a["score"] is not None]
    live = next((a for a in atts if a["score"] is None), None)
    acc = lambda a: _pct(a["detail"]["right"], a["detail"]["total"])  # noqa: E731
    # A sitting in progress on sets that are not this client's (started before they had their own) is not named after the client.
    title = q["plain"] if "plain" in q and live and _sets(q, 1, live) != _sets(q, 1, None) else q["title"]
    # Rounded down, not to the nearest: a figure shown beside a threshold must never read as met when it is not.
    part = lambda a, f: 100 * a["detail"][f] // (a["detail"]["total"] or 1) if f in a["detail"] else None  # noqa: E731  (None: marked before RULES 2)
    # Best kept: a passed attempt before one that is not, then the highest score (capstone), share right on hostile or
    # not (exam, verdict accuracy where an older sitting has no such count) or verdict accuracy (practice), then the earliest.
    fig = lambda a: a["score"] if q["kind"] == "capstone" else (part(a, "hostile") if q["kind"] == "exam" else None) or acc(a)  # noqa: E731
    best = max(marked, key=lambda a: (bool(a["passed"]), fig(a), -a["n"]), default=None)
    return {"id": q["id"], "kind": q["kind"], "title": title, "client": q.get("client"), "week": q["week"], "tier": q["tier"],
            "alerts": sum(len(public()["sets"][s]["alerts"]) for p in q["parts"] for s in _sets(q, p["n"], None)), "parts": len(q["parts"]),
            "minutes": _timed(q, live)["minutes"], "attempts_allowed": q["attempts"], "attempts_used": len(marked),
            "attempts_left": max(0, q["attempts"] - len(atts)) if q["attempts"] else None, "pass_rule": PASS_RULE[q["kind"]],
            "best_score": int(best["score"]) if best else None, "best_accuracy": acc(best) if best else None,
            "best_hostile": part(best, "hostile") if best else None,
            "passed": any(a["passed"] for a in marked) if marked else None, "open": closed is None, "why_closed": closed,
            "live": checks._clock(_timed(q, live), live, now) | {"part": _open_part(live)} if live else None,
            "attempts": [{"n": a["n"], "score": int(a["score"]), "accuracy": acc(a), "hostile": part(a, "hostile"), "cause": part(a, "cause"),
                          "passed": bool(a["passed"]), "right": a["detail"]["right"],
                          "total": a["detail"]["total"], "missed_count": len(a["detail"]["missed"]), "started_at": a["started_at"],
                          "at": a["detail"]["at"], "timed_out": bool(a["detail"].get("timed_out"))} for a in marked]}


def _why_closed(q: dict, user: dict, r: dict, atts: list[dict]) -> str | None:
    """The knowledge checks' rule: `week` = every task of that week submitted, `tier` = every task of the tier."""
    return checks._why_closed({"kind": "check" if q["gate"] == "week" else "exam", "week": q["week"], "tier": q["tier"]}, user, r, atts)


def combined(mine: dict[str, list[dict]]) -> dict | None:
    """The graded decisions of the practice queues together (the design's "40 graded triage decisions"), from the best
    attempt of each, against the set that attempt was served: highest `right`, then earliest. None until every one
    has a marked attempt. An enterprise set holds 3 true positives and an education set 2 (build_queues.TPS), so every
    learner's pair gives the same 5."""
    ks, best = keys(), []
    for q in public()["items"].values():
        if q["kind"] == "practice":
            marked = [a for a in mine.get(q["id"], []) if a["score"] is not None]
            if not marked:
                return None
            best.append((q, max(marked, key=lambda a: (a["detail"]["right"], -a["n"]))))
    if not best:
        return None
    right, total = (sum(a["detail"][f] for _, a in best) for f in ("right", "total"))
    tps = [(a["detail"]["parts"][str(p["n"])]["answers"].get(ref) or [None])[0] == "TP"
           for q, a in best for p in q["parts"] for sid in _sets(q, p["n"], a) for ref, k in ks[sid]["alerts"].items() if k["k_verdict"] == "TP"]
    return {"decisions": total, "right": right, "accuracy": _pct(right, total), "passed": right * 100 >= PASS["practice"] * total,
            "tps": len(tps), "tps_found": sum(tps)}


def overview(con: sqlite3.Connection, user: dict, r: dict | None = None) -> dict:
    """{"queues": the items in order with this learner's standing, "combined"}. Two queries: the attempts, and
    orgs.mine for the learner's two clients."""
    r = r if r is not None else programme.rows(con, user["id"])
    mine, now, p = checks._all(con, user["id"], KIND), time.time(), public()
    yours = orgs.mine(con, user["id"], p)
    out = []
    for qid in p["order"]:
        q, atts = _yours(p["items"][qid], yours), mine.get(qid, [])
        _expire(con, user["id"], q, atts, now)
        _bring_home(q, atts, yours)
        out.append(summary(q, atts, _why_closed(q, user, r, atts), now))
    return {"queues": out, "combined": combined(mine)}


def exam_live(con: sqlite3.Connection, uid: int) -> bool:
    """An L1 sitting of this learner's is running, clock not yet out. tutor.exam_open reads it beside checks.exam_live."""
    now, items = time.time(), public()["items"]
    for key, at, detail in con.execute("SELECT key, created_at, detail FROM results WHERE user_id = ? AND kind = ? AND score IS NULL", (uid, KIND)):
        q = items.get(key.rpartition("#")[0])
        if q and q["kind"] == "exam" and now <= at + (_timed(q, {"detail": json.loads(detail or "{}")})["minutes"] or 0) * 60 + checks.GRACE_S:
            return True
    return False


def export(con: sqlite3.Connection, uid: int) -> list[dict]:
    """For GET /me/export: every attempt, what the learner answered and wrote, and the marks. No key."""
    return [{"queue": qid, "attempt": a["n"], "started_at": a["started_at"], "score": a["score"], "passed": a["passed"]} | a["detail"]
            for qid, atts in sorted(checks._all(con, uid, KIND).items()) for a in atts]


def _held(q: dict, atts: list[dict], a: dict) -> str | None:
    """The sentence shown instead of the answers, or None once they may be read. The exam and the capstone are the same
    alerts on every attempt, so their answers open only when there is nothing left to pass, or no attempt left."""
    if q["kind"] == "practice":
        return None
    # A capstone attempt started before rules 3 was promised its answers after day 3, and keeps that. Not before: the
    # same attack chain runs through all three days, so a day's key would give away the next day's (spec H2).
    if q["kind"] == "capstone" and _rules(a) < 3:
        return HELD_2 if a["score"] is None else None
    marked = [x for x in atts if x["score"] is not None]
    return None if any(x["passed"] for x in marked) or len(marked) >= (q["attempts"] or 1) else HELD[q["kind"]]


def _points_now(r: dict, sids: list[str], ks: dict) -> int:
    """What a marked part's alerts would score against the key as it is today (the note's points are not in it)."""
    return sum(pt for sid in sids for ref, k in ks[sid]["alerts"].items() for pt, o in zip(POINTS, _ok(r["answers"].get(ref) or [None, None, None], k)) if o)


# ponytail: one check for the re-keyed flag: the same answers against a key that changed since they were marked.
assert _points_now({"answers": {"A": ["TP", "P1", "x"]}}, ["s"], {"s": {"alerts": {"A": {"k_verdict": "TP", "k_priority": "P2", "k_cause": "x"}}}}) == 80


def _story(day: int, sid: str) -> dict:
    """One capstone day of the attack: every hostile alert in the order it fired, its place among the day's alerts and
    what happened (k_story, written in the set's seed). Key material: only for a review that is open."""
    k, alerts = keys()[sid], public()["sets"][sid]["alerts"]
    return {"day": day, "title": k["k_story_title"], "total": len(alerts),
            "events": [{"ref": x["ref"], "pos": n, "time": x["alert"]["timestamp"][11:16], "text": k["alerts"][x["ref"]]["k_story"]}
                       for n, x in enumerate(alerts, 1) if "k_story" in k["alerts"][x["ref"]]]}


def review(q: dict, atts: list[dict], a: dict) -> dict:
    """The marked parts of one attempt. The only place the key is read out, and not while the answers are held."""
    d, held, p, ks = a["detail"], _held(q, atts, a), public(), keys()
    parts = []
    for part in q["parts"]:
        r = d.get("parts", {}).get(str(part["n"]))
        if not r:
            continue
        note = sets = None
        sids = _sets(q, part["n"], a)
        if part["note"]:
            nk, words = ks[sids[0]]["note"], len(r["note"].split())
            note = {"note": r["note"], "note_points": r["note_points"], "words": words, "short": words < nk["min_words"],
                    "covered": None if held else r["covered"], "must": None if held else nk["must"]}
        if not held:
            sets = []
            for sid in sids:
                rows = []
                for x in p["sets"][sid]["alerts"]:
                    k, ans = ks[sid]["alerts"][x["ref"]], r["answers"].get(x["ref"]) or [None, None, None]
                    ok = _ok(ans, k)
                    rows.append(x | {"answer": ans, "right": ok,
                                     "key": {"verdict": k["k_verdict"], "priority": k["k_priority"], "cause": k["k_cause"]} | ({"also_cause": k["k_also_cause"]} if "k_also_cause" in k else {}),
                                     "points": sum(pt for pt, o in zip(POINTS, ok) if o), "reason": k["k_reason"], "evidence": k["k_evidence"], "step": k["k_step"]})
                sets.append({"id": sid, "client": p["sets"][sid]["client"], "alerts": rows})
        # Marked under an earlier key: the stored points are not what today's key gives. Never re-marked; the screen says so.
        rekeyed = _points_now(r, sids, ks) != r["points"] - (r.get("note_points") or 0)
        parts.append({"n": part["n"], "title": part["title"], "at": r["at"], "rekeyed": rekeyed, "score": _pct(r["points"], r["max"]), "accuracy": _pct(r["right"], r["total"]),
                      "right": r["right"], "total": r["total"], "missed": None if held else r["missed"], "missed_count": len(r["missed"]),
                      "note": note, "sets": sets, "tickets": r.get("tickets", {})})  # their own writing, so shown while held too
    done = a["score"] is not None
    # The capstone's one attack, day by day. None while the answers are held, and on any other item.
    days = [] if held or q["kind"] != "capstone" else [(x["n"], _sets(q, x["n"], a)[0]) for x in parts]
    story = [_story(n, sid) for n, sid in days if "k_story_title" in ks[sid]] or None
    marked = list(d.get("parts", {}).values())
    right, total, missed = sum(x["right"] for x in marked), sum(x["total"] for x in marked), [m for x in marked for m in x["missed"]]
    # Counts, as `right` is: alerts right on hostile or not, and on what settles it. None where a part was marked before RULES 2.
    hostile, cause = (sum(x[f] for x in marked) if all(f in x for x in marked) else None for f in ("hostile", "cause"))
    rules = _rules(a)
    return {"attempt": a["n"], "score": int(a["score"]) if done else None, "accuracy": _pct(right, total), "passed": bool(a["passed"]) if done else None,
            "right": right, "total": total, "hostile": hostile, "cause": cause, "rules": rules, "pass_rule": (PASS_RULE if rules >= 2 else PASS_RULE_1)[q["kind"]],
            "conditions": conditions(q["kind"], d, rules) if done else None,  # counts only, so they may be read while the answers are held
            "missed": None if held else missed, "missed_count": len(missed), "at": d.get("at"),
            "timed_out": bool(d.get("timed_out")), "held": held, "rekeyed": any(x["rekeyed"] for x in parts), "story": story, "parts": parts}


# ── Routes ───────────────────────────────────────────────────────────────────────────────────────────────────────────

def _mine(qid: str, user: dict, con: sqlite3.Connection) -> tuple[dict, list[dict], str | None, float]:
    """(the item as the caller has it, their attempts with a run-out sitting marked, why it is closed or None, now)."""
    yours = orgs.mine(con, user["id"], public())
    q, now = _yours(_item(qid), yours), time.time()
    atts = checks._all(con, user["id"], KIND).get(qid, [])
    _expire(con, user["id"], q, atts, now)
    _bring_home(q, atts, yours)
    return q, atts, _why_closed(q, user, programme.rows(con, user["id"]), atts), now


@router.get("/me/queues")
def get_queues(user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    return overview(con, user)


@router.get("/me/clients")
def get_clients(user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    """The caller's two clients, enterprise first, each with its client card. Nothing of another client, and no key."""
    return {"clients": orgs.cards(con, user["id"], public())}


@router.get("/me/queues/{qid}")
def get_queue(qid: str, user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    """The item's standing and, when a sitting is in progress, its open part with the saved draft."""
    q, atts, closed, now = _mine(qid, user, con)
    live = next((a for a in atts if a["score"] is None), None)
    return {"queue": summary(q, atts, closed, now), "paper": paper(q, live, now) if live else None}


@router.post("/me/queues/{qid}/start")
def post_start(qid: str, user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    """Starts the next attempt and stamps its start, or returns the one in progress: one sitting at a time.
    A practice retake is served the client's next set (orgs.next_set). ponytail: each client has two, and the capstone
    and the exam have one, so a third practice attempt or a second capstone can be passed from memory. More sets is the
    upgrade (spec G3).
    An attempt writes the sets it is served into its own row (detail.sets, by part), and reads those ever after."""
    q, atts, closed, now = _mine(qid, user, con)
    if closed:
        raise HTTPException(status_code=409, detail=closed)
    live = next((a for a in atts if a["score"] is None), None)
    if not live:
        if q["attempts"] and len(atts) >= q["attempts"]:
            raise HTTPException(status_code=409, detail="No attempt is left.")
        core.hit(f"queue:{user['id']}", 30, 3600)
        live = {"n": len(atts) + 1, "started_at": now, "score": None, "passed": None,
                "detail": {"rules": RULES} | ({"sets": {str(p["n"]): _sets(q, p["n"], None) for p in q["parts"]}} if q.get("next") or any(p.get("now") for p in q["parts"]) else {})}
        con.execute("INSERT OR IGNORE INTO results (user_id, kind, key, detail, created_at) VALUES (?, ?, ?, ?, ?)",
                    (user["id"], KIND, f"{qid}#{live['n']}", json.dumps(live["detail"]), now))
        atts.append(live)
    return {"queue": summary(q, atts, None, now), "paper": paper(q, live, now)}


TRIES, BUSY = 5, "The server is busy. Try again in a moment."


class AnswerIn(BaseModel):
    ref: str = Field(max_length=20)
    verdict: str | None = Field(None, max_length=20)
    priority: str | None = Field(None, max_length=20)
    cause: str | None = Field(None, max_length=40)


class EntryIn(BaseModel):
    at: FiniteFloat | int  # epoch ms
    kind: Literal["note", "client", "reply", "evidence"]
    text: str = Field(max_length=2000)
    field: str | None = Field(None, max_length=200)
    from_: str | None = Field(None, alias="from", max_length=20)


class TicketIn(BaseModel):
    opened: FiniteFloat | int
    state: Literal["open", "waiting", "escalated", "closed"]
    entries: list[EntryIn] = Field(max_length=60)


TICKETS = TypeAdapter(dict[str, TicketIn])
MAX_TICKETS = 200_000  # bytes, all the tickets of a part together
BAD_TICKETS = "A ticket could not be saved: it is not for an alert in this part, or something in it is not allowed or is too long."


def _tickets(raw: object, refs: set[str]) -> dict:
    """The body's tickets as they are stored, or the 422."""
    try:
        got = TICKETS.validate_python(raw)
        out = TICKETS.dump_python(got, by_alias=True, exclude_none=True)
        if set(out) <= refs and len(json.dumps(out, ensure_ascii=False).encode()) <= MAX_TICKETS:  # encode() refuses half a character
            return out
    except (ValidationError, UnicodeEncodeError):
        pass
    raise HTTPException(status_code=422, detail=BAD_TICKETS)


class PartIn(BaseModel):
    attempt: int = Field(ge=1)
    part: int = Field(ge=1)
    answers: list[AnswerIn] = Field(max_length=200)  # the whole open part; an alert left out is undecided
    note: str = Field("", max_length=soc.MAX_TEXT)
    tickets: object = None  # checked by _tickets, for one plain sentence; None keeps what is stored


def _part(qid: str, body: PartIn, user: dict, con: sqlite3.Connection) -> tuple[dict, list[dict], dict, dict, float]:
    """(the item, the attempts, the sitting in progress, the body's answers by ref, now), or the 409 or 422."""
    q, atts, _, now = _mine(qid, user, con)
    a = next((x for x in atts if x["n"] == body.attempt), None)
    if not a or a["score"] is not None:
        raise HTTPException(status_code=409, detail=TIMED_OUT if a and a["detail"].get("timed_out") else "This attempt is not in progress.")
    if body.part != _open_part(a):
        raise HTTPException(status_code=409, detail="That part is not open.")
    sets = public()["sets"]
    refs = {x["ref"] for sid in _sets(q, body.part, a) for x in sets[sid]["alerts"]}
    verdicts, causes = _choices(_sets(q, body.part, a))
    answers: dict[str, list] = {}
    for x in body.answers:
        if x.ref not in refs or x.ref in answers or x.verdict not in (None, *verdicts) or x.priority not in (None, *PRIORITIES) \
                or x.cause not in (None, *(k for k, _ in causes)):
            raise HTTPException(status_code=422, detail="An answer is not in this queue.")
        answers[x.ref] = [x.verdict, x.priority, x.cause]
    if body.tickets is not None:  # into the draft as read: the draft save keeps it there, a submit marks it into the part
        a["detail"].setdefault("draft", {})["tickets"] = _tickets(body.tickets, refs)
    return q, atts, a, answers, now


@router.post("/me/queues/{qid}/draft")
def post_draft(qid: str, body: PartIn, user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    """Replaces the stored draft of the open part with what is sent (tickets left out stay). The server holds the copy: a reload, another
    device or a clock that runs out all read it."""
    core.hit(f"queue_draft:{user['id']}", 600, 3600)
    for _ in range(TRIES):  # read again when another request wrote first: _part then refuses if that was the submit
        q, _, a, answers, now = _part(qid, body, user, con)
        kept = {k: v for k, v in (a["detail"].get("draft") or {}).items() if k == "tickets"}
        a["detail"]["draft"] = {"answers": answers, "note": body.note} | kept
        if checks.save(con, user["id"], KIND, f"{qid}#{a['n']}", a):
            return {"saved_at": now, "seconds_left": checks._clock(_timed(q, a), a, now)["seconds_left"]}
    raise HTTPException(status_code=503, detail=BUSY)


@router.post("/me/queues/{qid}/submit")
def post_submit(qid: str, body: PartIn, user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    """Marks the open part from the body (the body wins over the draft) and returns the review as far as it may be
    read. `next_part` is null when that was the last part: the attempt is then marked."""
    for _ in range(TRIES):  # an autosave that landed in between does not stop the submit
        q, atts, a, answers, now = _part(qid, body, user, con)
        try:
            if _mark_part(con, user["id"], q, a, answers, body.note, now):
                break
        except soc.BadAnswer:
            raise HTTPException(status_code=422, detail="Write the handover note before you submit the day.") from None
    else:
        raise HTTPException(status_code=503, detail=BUSY)
    return {"queue": summary(q, atts, None, now), "review": review(q, atts, a), "next_part": _open_part(a) if a["score"] is None else None}


@router.get("/me/queues/{qid}/attempts/{n}")
def get_attempt(qid: str, n: int, user: dict = Depends(current_user), con: sqlite3.Connection = Db) -> dict:
    """One of the caller's own attempts, as far as it is marked. Rows are read by the caller's id, so nobody else's."""
    q, atts, _, _ = _mine(qid, user, con)
    a = next((x for x in atts if x["n"] == n), None)
    if not a:
        raise HTTPException(status_code=404, detail="No such attempt")
    if not a["detail"].get("parts"):
        raise HTTPException(status_code=409, detail="Submit a part first.")
    return {"review": review(q, atts, a)}
