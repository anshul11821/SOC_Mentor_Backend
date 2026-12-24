"""The SOC 101 alert triage queues (app/queues.py, scripts/build_queues.py, docs/range/QUEUE_SPEC.md).

The API tests run in test_api.py's world (a temp database, two sample chapters) on small sample sets split by the real
build_queues.split; the content tests read the real sets. The sample world here has no pool of clients (slots {}), so
it is the queues as every learner had them before 23 Dec 2026; tests/test_orgs.py has the two clients per learner.
Run: python -m pytest tests/test_triage.py -q
"""
import json
import shutil

import pytest

from test_api import account, c, pass_lab, raw, settings  # noqa: I001  (sets the temp database before the app loads)

import build_queues
from app import checks, main, queues

CAUSE = {"TP": "hostile", "BTP": "business_normal", "FP": "broken_rule"}


def seed(sid: str, verdicts: str, handover: dict | None = None) -> dict:
    """A sample set: one alert per letter of `verdicts` (T = TP at P1, B = BTP at P4, F = FP at P4). Every alert has
    real fields called verdict and reason, as generated alerts do, so the key's fields must not be mistaken for them."""
    rows = [{"T": ("TP", "P1"), "B": ("BTP", "P4"), "F": ("FP", "P4")}[v] for v in verdicts]
    refs = [f"{sid}-{n:02d}" for n in range(1, len(rows) + 1)]
    return {"id": sid, "client": {"name": f"Client of {sid}"},
            "alerts": [{"ref": r, "alert": {"id": f"id-{r}", "timestamp": f"2027-01-18T01:{n:02d}:36.500+0000", "rule": {"description": f"alert {r}"}, "data": {"verdict": "clean", "reason": "policy"}}} for n, r in enumerate(refs, 1)],
            "key": {r: {"id": f"id-{r}", "verdict": v, "priority": p, "cause": CAUSE[v], "step": "Chain step 1" if v == "TP" else None,
                        "reason": f"WHY-{r}", "evidence": f"EVID-{r}"} for r, (v, p) in zip(refs, rows)}} | (
                {"handover": handover, "story": {"title": f"TOLD-{sid}", "events": {r: f"TOLD-{r}" for r, v in zip(refs, verdicts) if v == "T"}}} if handover else {})


HAND = {"hosts": ["mnl-ws-01"], "users": ["maria.santos"], "watch": ["203.0.113.58", "forwarding rule", "svc_crm"]}
SEEDS = {s["id"]: s for s in (seed("TQ1", "TBBF"), seed("TQ2", "BTBF"), seed("L1A", "T" + "B" * 9), seed("L1B", "B" * 10),
                              seed("CAP1", "TBF", HAND), seed("CAP2", "BTB", HAND), seed("CAP3", "BBT", HAND))}
ITEMS = [build_queues._item("TQ1", "practice", "Queue 1", 1, "week", None, None, [(None, ["TQ1"], False)]),
         build_queues._item("TQ2", "practice", "Queue 2", 1, "week", None, None, [(None, ["TQ2"], False)]),
         build_queues._item("CAP", "capstone", "Capstone", 15, "tier", None, 3, [(f"Day {n}", [f"CAP{n}"], True) for n in (1, 2, 3)]),
         build_queues._item("L1", "exam", "L1 triage exam", 16, "tier", 1, 3, [(None, ["L1A", "L1B"], False)])]
PUB, KEYS = build_queues.split(SEEDS, ITEMS, {})
NOTE = ("Handover for the next shift. I escalated {ref} as a true positive: the account maria.santos signed in from 203.0.113.58 and a "
        "forwarding rule was added to her mailbox. Please keep watching that address and the mailbox, and call the client contact if it signs in again today.")
SECRETS = ("WHY-", "EVID-", "k_verdict", "k_priority", "k_cause", "k_reason", "k_evidence", "k_step", "k_also", "k_story", "TOLD-", '"must"', '"handover"', "Chain step")


@pytest.fixture(autouse=True)
def sample(monkeypatch):
    monkeypatch.setattr(queues, "public", lambda: PUB)
    monkeypatch.setattr(queues, "keys", lambda: KEYS)
    monkeypatch.setattr(settings, "unlock_all_tasks", True)


def start(h: dict, qid: str = "TQ1") -> dict:
    r = c.post(f"/me/queues/{qid}/start", headers=h)
    assert r.status_code == 200, r.text
    return r.json()["paper"]


def sheet(paper: dict, how: str = "right", but: dict | None = None) -> list[dict]:
    """Answers for the open part: every alert as the key has it ("right"), or wrong on all three ("wrong"); `but` =
    {ref: [verdict, priority, cause]} overrides."""
    out = []
    for s in paper["sets"]:
        for x in s["alerts"]:
            k = SEEDS[s["id"]]["key"][x["ref"]]
            v, p, cs = (k["verdict"], k["priority"], k["cause"]) if how == "right" else \
                ("BTP" if k["verdict"] != "BTP" else "FP", "P3", "scanner")
            v, p, cs = (but or {}).get(x["ref"], [v, p, cs])
            out.append({"ref": x["ref"], "verdict": v, "priority": p, "cause": cs})
    return out


def send(h: dict, paper: dict, answers: list, qid: str = "TQ1", note: str | None = None, to: str = "submit"):
    body = {"attempt": paper["attempt"], "part": paper["part"], "answers": answers} | ({"note": note} if note is not None else {})
    return c.post(f"/me/queues/{qid}/{to}", json=body, headers=h)


def backdate(email: str, key: str, seconds: float) -> None:
    con = raw()
    con.execute("UPDATE results SET created_at = created_at - ? WHERE kind = 'soc_queue' AND key = ? AND user_id = (SELECT id FROM users WHERE email = ?)",
                (seconds, key, email))
    con.commit()
    con.close()


# ── What a learner is sent ───────────────────────────────────────────────────────────────────────────────────────────

def test_a_learner_receives_exactly_these_keys_and_never_the_answer_key():
    h, _ = account()
    listing = c.get("/me/queues", headers=h)
    assert [q["id"] for q in listing.json()["queues"]] == ["TQ1", "TQ2", "CAP", "L1"] and listing.json()["combined"] is None
    assert set(listing.json()["queues"][0]) == {
        "id", "kind", "title", "client", "week", "tier", "alerts", "parts", "minutes", "attempts_allowed", "attempts_used", "attempts_left", "pass_rule",
        "best_score", "best_accuracy", "best_hostile", "passed", "open", "why_closed", "live", "attempts"}
    assert [(q["alerts"], q["parts"], q["minutes"], q["attempts_left"]) for q in listing.json()["queues"]] == [(4, 1, None, None), (4, 1, None, None), (9, 3, None, 3), (20, 1, 1, 3)]
    # No pool in this world: no item is anybody's own client, and an attempt records no set of its own.
    assert [q["client"] for q in listing.json()["queues"]] == [None] * 4 and c.get("/me/clients", headers=h).json() == {"clients": []}
    assert (c.get("/me", headers=h).json()["clients"], c.get("/me", headers=h).json()["drawn"]) == ([], False)
    first = c.post("/me/queues/CAP/start", headers=h)
    paper = first.json()["paper"]
    assert set(paper) == {"attempt", "part", "parts_done", "started_at", "ends_at", "seconds_left", "verdicts", "priorities", "causes", "note", "sets", "earlier", "draft"}
    assert paper["verdicts"] == ["TP", "BTP", "FP"] and paper["priorities"] == ["P1", "P2", "P3", "P4"] and len(paper["causes"]) == 10
    assert (paper["part"], paper["parts_done"], paper["note"], paper["draft"]) == (1, [], {"min_words": 40}, {"answers": {}, "note": "", "tickets": {}})
    # The open day only, each alert as its reference and the Wazuh alert unchanged: nothing else.
    assert [set(s) for s in paper["sets"]] == [{"id", "client", "alerts"}] and paper["sets"][0]["id"] == "CAP1"
    assert all(set(x) == {"ref", "alert"} for x in paper["sets"][0]["alerts"])
    assert paper["sets"][0]["alerts"] == SEEDS["CAP1"]["alerts"] and paper["sets"][0]["client"] == {"name": "Client of CAP1"}
    saved = send(h, paper, sheet(paper), "CAP", note="a draft note", to="draft")
    assert set(saved.json()) == {"saved_at", "seconds_left"}
    got = c.get("/me/queues/CAP", headers=h)
    for r in (listing, first, saved, got, c.get("/me/soc", headers=h), c.get("/me/record", headers=h), c.get("/me/export", headers=h)):
        assert r.status_code == 200 and not [s for s in SECRETS if s in r.text], r.url
    assert "queues" in c.get("/me/soc", headers=h).json() and "chapters" in c.get("/me/soc", headers=h).json()
    # No review exists before a part is marked, and nothing without a token.
    r = c.get("/me/queues/CAP/attempts/1", headers=h)
    assert r.status_code == 409 and r.json()["detail"] == "Submit a part first."
    assert c.get("/me/queues/NOPE", headers=h).status_code == 404 and c.get("/me/queues", headers={}).status_code == 401
    assert c.get("/me/queues/CAP/attempts/9", headers=h).status_code == 404


def test_the_public_file_is_refused_if_a_key_leaks_into_it():
    leaky = json.loads(json.dumps(SEEDS))
    leaky["TQ1"]["client"]["about"] = leaky["TQ1"]["key"]["TQ1-01"]["reason"]
    with pytest.raises(AssertionError, match="reason"):
        build_queues.split(leaky, ITEMS, {})
    leaky = json.loads(json.dumps(SEEDS))
    leaky["TQ1"]["alerts"][0]["k_verdict"] = "TP"
    with pytest.raises(AssertionError, match="key field"):
        build_queues.split(leaky, ITEMS, {})


def test_a_fresh_set_owes_one_unsettled_alert_and_the_clients_records():
    good = seed("TQ1B", "TTTBF")
    good["key"]["TQ1B-04"] |= {"verdict": "IND", "priority": "P3", "cause": "unsettled"}
    good["client"]["records"] = {name: [{f: f"one {f} {n}" for f in fields} for n in range(3)] for name, fields in build_queues.RECORDS.items()}
    for x in good["alerts"]:
        x["alert"]["timestamp"] = "2027-01-18T00:00:00.000+0000"  # validate() reads it
    assert build_queues._fresh(good) == []

    def broken(change) -> str:
        x = json.loads(json.dumps(good))
        change(x)
        return " | ".join(build_queues._fresh(x))

    assert "exactly one alert that cannot be settled" in broken(lambda x: x["key"]["TQ1B-04"].update(verdict="BTP"))  # none
    assert "exactly one alert that cannot be settled" in broken(lambda x: x["key"]["TQ1B-05"].update(verdict="IND"))  # two
    assert "records.json must hold exactly" in broken(lambda x: x["client"]["records"].pop("travel"))
    assert "records.json must hold exactly" in broken(lambda x: x["client"].pop("records"))
    assert "say how to close an alert" in broken(lambda x: x["client"]["records"]["changes"][0].update(what="Restart. The alert is benign."))
    assert "a ticket is an alert in the queue" in broken(lambda x: x["alerts"][0]["alert"]["rule"].update(description="Change request CHG-1042 approved"))
    assert "records.changes: 2 entries" in broken(lambda x: x["client"]["records"]["changes"].pop())
    assert "TQ1B-01 quotes CHG-7" in broken(lambda x: (x["client"]["records"]["changes"][0].update(ref="CHG-7"), x["alerts"][0]["alert"].update(full_log="see CHG-7")))
    # The neighbouring priority is marked right on a fresh set, and only there; the learner is never sent it.
    good["key"]["TQ1B-01"] |= {"priority": "P2"}
    pub, keys = build_queues.split(SEEDS | {"TQ1B": good}, ITEMS, {})
    assert {r: k["k_also"] for r, k in keys["TQ1B"]["alerts"].items() if "k_also" in k} == {"TQ1B-01": "P1", "TQ1B-04": "P2"}
    assert "k_also" not in json.dumps([pub, {s: k for s, k in keys.items() if s != "TQ1B"}])
    # IND is in the list on a fresh set only, at P2 or P3.
    listed = lambda x: not [e for e in build_queues.validate(x) if e.startswith("TQ1B-04:")]  # noqa: E731
    assert listed(good) and not listed(good | {"key": good["key"] | {"TQ1B-04": good["key"]["TQ1B-04"] | {"priority": "P1"}}})


# ── Marking ──────────────────────────────────────────────────────────────────────────────────────────────────────────

def test_perfect_answers_score_100_and_pass_and_all_wrong_fails():
    h, _ = account()
    r = send(h, p := start(h), sheet(p))
    assert r.status_code == 200, r.text
    rev, q = r.json()["review"], r.json()["queue"]
    assert (rev["score"], rev["accuracy"], rev["right"], rev["total"], rev["passed"], rev["missed"], rev["held"]) == (100, 100, 4, 4, True, [], None)
    assert r.json()["next_part"] is None and (q["best_score"], q["best_accuracy"], q["passed"], q["attempts_used"], q["live"]) == (100, 100, True, 1, None)
    # Practice shows the key at once: per alert the answer, the key, the reason and the evidence.
    one = rev["parts"][0]["sets"][0]["alerts"][0]
    assert set(one) == {"ref", "alert", "answer", "key", "right", "points", "reason", "evidence", "step"}
    assert (one["answer"], one["key"], one["right"], one["points"]) == (["TP", "P1", "hostile"], {"verdict": "TP", "priority": "P1", "cause": "hostile"}, [True] * 3, 100)
    assert (one["reason"], one["evidence"], one["step"]) == ("WHY-TQ1-01", "EVID-TQ1-01", "Chain step 1")
    # All wrong, then nothing sent at all: 0, not passed, and the high-severity true positive is named in plain refs.
    for answers in (sheet(p2 := start(h), "wrong"), []):
        p2 = p2 if answers else start(h)
        rev = send(h, p2, answers).json()["review"]
        assert (rev["score"], rev["accuracy"], rev["passed"], rev["missed"], rev["missed_count"]) == (0, 0, False, ["TQ1-01"], 1)
    # Verdict 60, priority 20, cause 20, each on its own; `right` counts verdicts. 3 of 4 verdicts is 75%: under 85.
    p4 = start(h)
    rev = send(h, p4, sheet(p4, but={"TQ1-02": ["BTP", "P1", "scanner"], "TQ1-03": ["FP", "P4", "business_normal"], "TQ1-04": ["FP", None, None]})).json()["review"]
    assert [x["points"] for x in rev["parts"][0]["sets"][0]["alerts"]] == [100, 60, 40, 60]
    assert (rev["score"], rev["accuracy"], rev["right"], rev["passed"], rev["missed"]) == (65, 75, 3, False, [])
    # Unlimited practice attempts, each stored; the best stands. A sealed attempt takes nothing more.
    q = c.get("/me/queues/TQ1", headers=h).json()
    assert q["paper"] is None and [a["score"] for a in q["queue"]["attempts"]] == [100, 0, 0, 65] and q["queue"]["attempts_left"] is None
    assert (q["queue"]["best_score"], q["queue"]["passed"]) == (100, True)
    assert send(h, p4, sheet(p4)).status_code == 409
    assert c.get("/me/queues/TQ1/attempts/4", headers=h).json()["review"]["score"] == 65
    exp = c.get("/me/export", headers=h)
    assert len(exp.json()["queue_attempts"]) == 4 and not [s for s in SECRETS if s in exp.text]


def test_the_forty_decisions_are_counted_together_from_the_best_attempt_of_each():
    h, _ = account()
    send(h, p := start(h), sheet(p, but={"TQ1-01": ["BTP", "P1", "hostile"]}))  # 3 of 4, the true positive missed
    assert c.get("/me/queues", headers=h).json()["combined"] is None  # TQ2 not sat yet
    send(h, p := start(h, "TQ2"), sheet(p), "TQ2")
    assert c.get("/me/queues", headers=h).json()["combined"] == {"decisions": 8, "right": 7, "accuracy": 87, "passed": True, "tps": 2, "tps_found": 1}
    send(h, p := start(h), sheet(p))
    assert c.get("/me/record", headers=h).json()["combined"] | {"accuracy": 0} == {"decisions": 8, "right": 8, "accuracy": 0, "passed": True, "tps": 2, "tps_found": 2}


def test_an_answer_that_is_not_in_the_queue_is_refused_and_nothing_is_marked():
    h, _ = account()
    p = start(h)
    ok = {"ref": "TQ1-01", "verdict": "TP", "priority": "P1", "cause": "hostile"}
    for bad in ([ok | {"ref": "TQ2-01"}], [ok, ok], [ok | {"verdict": "IND"}], [ok | {"priority": "P5"}], [ok | {"cause": "aliens"}]):
        for to in ("draft", "submit"):
            r = send(h, p, bad, to=to)
            assert r.status_code == 422 and r.json()["detail"] == "An answer is not in this queue.", (bad, r.text)
    assert send(h, p | {"attempt": 2}, []).json()["detail"] == "This attempt is not in progress."
    assert send(h, p | {"part": 2}, []).json()["detail"] == "That part is not open."
    assert c.get("/me/queues/TQ1", headers=h).json()["queue"]["attempts_used"] == 0
    # Another learner can neither read nor finish it.
    b, _ = account("Bo Other")
    assert send(h, p, sheet(p)).status_code == 200
    assert c.get("/me/queues/TQ1/attempts/1", headers=b).status_code == 404 and send(b, p, []).status_code == 409


def test_the_draft_round_trips():
    h, _ = account()
    p = start(h)
    part = [{"ref": "TQ1-01", "verdict": "TP", "priority": None, "cause": None}, {"ref": "TQ1-03", "verdict": "BTP", "priority": "P4", "cause": "business_normal"}]
    assert send(h, p, part, to="draft").status_code == 200
    want = {"answers": {"TQ1-01": ["TP", None, None], "TQ1-03": ["BTP", "P4", "business_normal"]}, "note": "", "tickets": {}}
    # A reload, and starting again, give the same sitting with what was saved.
    assert c.get("/me/queues/TQ1", headers=h).json()["paper"]["draft"] == want == start(h)["draft"]
    # A save replaces the draft whole; a submit marks from its body, not from the draft, and empties the draft.
    send(h, p, part[:1], to="draft")
    assert start(h)["draft"]["answers"] == {"TQ1-01": ["TP", None, None]}
    assert send(h, p, sheet(p)).json()["review"]["score"] == 100
    assert start(h)["draft"] == {"answers": {}, "note": "", "tickets": {}}


# ── Tickets (docs/upgrade/TOOLS_SPEC.md section 3): kept with the attempt, never marked ──

def ticket(text: str = "seen", state: str = "open", **entry) -> dict:
    return {"opened": 1800000000000, "state": state, "entries": [{"at": 1800000000001, "kind": "note", "text": text} | entry]}


def filed(h: dict, paper: dict, answers: list, tickets, qid: str = "TQ1", note: str | None = None, to: str = "submit"):
    body = {"attempt": paper["attempt"], "part": paper["part"], "answers": answers, "tickets": tickets} | ({"note": note} if note else {})
    return c.post(f"/me/queues/{qid}/{to}", json=body, headers=h)


def test_tickets_round_trip_are_kept_on_the_part_and_never_change_the_marks():
    h, _ = account()
    p = start(h)
    mine = {"TQ1-01": ticket("203.0.113.58", "escalated", kind="evidence", field="data.srcip", **{"from": "TQ1-02"})}
    assert filed(h, p, [], mine, to="draft").status_code == 200
    assert start(h)["draft"]["tickets"] == mine and start(h)["earlier"] == []
    assert send(h, p, [], to="draft").status_code == 200  # left out: the stored ones stay, though the draft is replaced
    assert start(h)["draft"]["tickets"] == mine
    with_them = send(h, p, sheet(p, but={"TQ1-02": ["TP", "P1", "hostile"]})).json()["review"]  # submit leaves them out too
    assert with_them["parts"][0]["tickets"] == mine
    assert c.get("/me/queues/TQ1/attempts/1", headers=h).json()["review"]["parts"][0]["tickets"] == mine
    assert c.get("/me/export", headers=h).json()["queue_attempts"][0]["parts"]["1"]["tickets"] == mine
    p = start(h)
    without = send(h, p, sheet(p, but={"TQ1-02": ["TP", "P1", "hostile"]})).json()["review"]
    assert without["parts"][0]["tickets"] == {}
    same = ("score", "accuracy", "right", "total", "passed", "hostile", "cause", "missed", "conditions")
    assert [with_them[f] for f in same] == [without[f] for f in same]
    b, _ = account("Bo Other")
    assert c.get("/me/queues/TQ1/attempts/1", headers=b).status_code == 404 and c.get("/me/queues/TQ1", headers=b).json()["paper"] is None
    assert "203.0.113.58" not in c.get("/me/export", headers=b).text


def test_a_ticket_outside_the_limits_is_refused_and_nothing_is_stored(monkeypatch):
    monkeypatch.setattr(main, "MAX_BODY", 1_000_000)  # the app's own body cap (413) is lower than the tickets' 200 KB
    h, _ = account()
    p = start(h)
    one = ticket()
    big = {f"TQ1-0{n}": {"opened": 1, "state": "open", "entries": [{"at": 1, "kind": "note", "text": "x" * 2000}] * 30} for n in (1, 2, 3, 4)}
    bad = [{"TQ2-01": one}, {"TQ1-01": one | {"state": "solved"}}, {"TQ1-01": ticket(kind="mail")}, {"TQ1-01": ticket("x" * 2001)},
           {"TQ1-01": ticket(field="x" * 201)}, {"TQ1-01": ticket(**{"from": "x" * 21})}, {"TQ1-01": one | {"entries": one["entries"] * 61}}, big, []]
    for tickets in bad:
        for to in ("draft", "submit"):
            r = filed(h, p, [], tickets, to=to)
            assert r.status_code == 422 and r.json()["detail"] == queues.BAD_TICKETS, r.text[:300]
    assert start(h)["draft"]["tickets"] == {} and c.get("/me/queues/TQ1", headers=h).json()["queue"]["attempts_used"] == 0
    del big["TQ1-04"]  # 180 KB: inside the limit
    assert filed(h, p, [], big, to="draft").status_code == 200


def test_a_run_out_sitting_keeps_its_tickets():
    h, email = account()
    p = start(h, "L1")
    mine = {"L1A-01": ticket()}
    assert filed(h, p, [], mine, "L1", to="draft").status_code == 200
    backdate(email, "L1#1", 60 + checks.GRACE_S + 1)
    assert filed(h, p, [], {}, "L1").status_code == 409  # too late to change them
    assert c.get("/me/queues/L1/attempts/1", headers=h).json()["review"]["parts"][0]["tickets"] == mine


def test_the_capstone_sends_the_days_already_submitted_with_no_key_and_their_tickets_stay_on_their_day():
    h, _ = account()
    p = start(h, "CAP")
    assert p["earlier"] == []
    day1 = p["sets"]
    mine = {"CAP1-01": ticket()}
    r = filed(h, p, sheet(p), mine, "CAP", note=NOTE.format(ref="CAP1-01"))
    assert r.json()["review"]["held"] and r.json()["review"]["parts"][0]["tickets"] == mine  # shown while the answers are held
    got = c.get("/me/queues/CAP", headers=h)
    p = got.json()["paper"]
    assert p["earlier"] == day1 and p["draft"]["tickets"] == {}
    assert '"k_' not in got.text and not [s for s in SECRETS if s in got.text]
    assert filed(h, p, [], mine, "CAP", to="draft").status_code == 422  # day 1 is closed
    send(h, p, sheet(p), "CAP", note=NOTE.format(ref="CAP2-02"))
    assert [s["id"] for s in start(h, "CAP")["earlier"]] == ["CAP1", "CAP2"]


# ── The L1 triage exam ───────────────────────────────────────────────────────────────────────────────────────────────

def test_a_missed_high_severity_true_positive_fails_the_exam_at_95_percent_and_the_answers_are_held():
    h, _ = account()
    p = start(h, "L1")
    assert [s["id"] for s in p["sets"]] == ["L1A", "L1B"] and p["note"] is None and 0 < p["seconds_left"] <= 60
    # Everything right but the one P1 true positive, closed as benign: 19 of 20 on hostile or not, which is 95%.
    r = send(h, p, sheet(p, but={"L1A-01": ["BTP", "P1", "hostile"]}), "L1")
    rev = r.json()["review"]
    assert (rev["accuracy"], rev["right"], rev["hostile"], rev["cause"], rev["total"], rev["passed"], rev["missed_count"]) == (95, 19, 19, 20, 20, False, 1)
    assert (rev["rules"], rev["pass_rule"], rev["story"]) == (3, queues.PASS_RULE["exam"], None)
    # The reasons, one row a condition, exact: 19 of 20 meets the 95%, the miss is what failed it.
    assert rev["conditions"] == [{"key": "hostile", "ok": True, "got": 19, "of": 20, "needs": 95}, {"key": "cause", "ok": True, "got": 20, "of": 20, "needs": 80},
                                 {"key": "missed", "ok": False, "got": 1, "of": None, "needs": 0}]
    # Held: the count, never which alert, and no per-alert answers.
    assert rev["held"] == queues.HELD["exam"] and rev["missed"] is None and rev["parts"][0]["missed"] is None and rev["parts"][0]["sets"] is None
    assert not [s for s in SECRETS if s in r.text] and "L1A-01" not in r.text
    # The same accuracy without the miss passes: the wrong verdict is on a benign alert instead.
    p = start(h, "L1")
    rev = send(h, p, sheet(p, but={"L1A-02": ["FP", "P4", "business_normal"]}), "L1").json()["review"]
    assert (rev["accuracy"], rev["hostile"], rev["passed"], rev["missed_count"], rev["held"]) == (95, 20, True, 0, None)
    # Passed, so every sitting's answers open, the failed one's included.
    first = c.get("/me/queues/L1/attempts/1", headers=h).json()["review"]
    assert first["held"] is None and first["missed"] == ["L1A-01"] and first["parts"][0]["sets"][0]["alerts"][0]["reason"] == "WHY-L1A-01"
    q = c.get("/me/queues/L1", headers=h).json()["queue"]
    assert (q["passed"], q["best_accuracy"], q["best_hostile"], q["attempts_used"], q["attempts_left"]) == (True, 95, 100, 2, 1)


def l1(how: dict) -> dict:
    """One L1 sitting by a new learner, the key's answers but for `how`: its review."""
    h, _ = account()
    p = start(h, "L1")
    return send(h, p, sheet(p, but=how), "L1").json()["review"]


def test_the_exam_passes_on_hostile_or_not_and_the_cause_and_the_score_decides_nothing():
    benign = [f"L1A-{n:02d}" for n in range(2, 11)] + [f"L1B-{n:02d}" for n in range(1, 11)]  # the 19 the key calls BTP
    # Every benign alert closed as a false positive instead: 1 verdict of 20 is right, yet nothing hostile was missed
    # and nothing harmless was escalated, so it passes. Benign against false positive does not matter on the exam.
    rev = l1({r: ["FP", "P4", "business_normal"] for r in benign})
    assert (rev["accuracy"], rev["right"], rev["hostile"], rev["cause"], rev["score"], rev["passed"]) == (5, 1, 20, 20, 43, True)
    # One harmless alert escalated as hostile is 19 of 20 (95%): still a pass. Two is 90%: not.
    assert l1({"L1B-01": ["TP", "P4", "business_normal"]})["passed"] is True
    rev = l1({r: ["TP", "P4", "business_normal"] for r in benign[:2]})
    assert (rev["hostile"], rev["cause"], rev["missed_count"], rev["passed"]) == (18, 20, 0, False)
    # What settles it: 16 of 20 (80%) passes, 15 does not, with every verdict right. A high score is not a pass.
    assert l1({r: ["BTP", "P4", "scanner"] for r in benign[:4]})["passed"] is True
    rev = l1({r: ["BTP", "P4", "scanner"] for r in benign[:5]})
    assert (rev["accuracy"], rev["hostile"], rev["cause"], rev["score"], rev["passed"]) == (100, 20, 15, 95, False)
    # An alert with no verdict is wrong on hostile or not too: two left empty is 18 of 20.
    rev = l1({r: [None, "P4", "business_normal"] for r in benign[:2]})
    assert (rev["hostile"], rev["passed"]) == (18, False)


def test_an_attempt_started_under_the_first_rules_keeps_them_and_a_stored_result_is_never_marked_again():
    h, email = account()
    p = start(h, "L1")
    con = raw()  # as a sitting started before 22 Dec 2026 is stored: no "rules" stamp
    con.execute("UPDATE results SET detail = '{}' WHERE kind = 'soc_queue' AND key = 'L1#1' AND user_id = (SELECT id FROM users WHERE email = ?)", (email,))
    con.commit()
    con.close()
    # Every verdict right and 5 causes wrong: a pass at 85% of verdicts, the rule it was started under (not one today).
    rev = send(h, p, sheet(p, but={f"L1B-{n:02d}": ["BTP", "P4", "scanner"] for n in range(1, 6)}), "L1").json()["review"]
    assert (rev["rules"], rev["pass_rule"], rev["cause"], rev["passed"]) == (1, queues.PASS_RULE_1["exam"], 15, True)
    assert [(x["key"], x["ok"], x["needs"]) for x in rev["conditions"]] == [("right", True, 85), ("missed", True, 0)]
    # It is stored as passed and stays so: the listing reads the stored result and does not work it out again.
    q = c.get("/me/queues/L1", headers=h).json()["queue"]
    assert q["passed"] is True and q["attempts"][0]["passed"] is True and q["pass_rule"] == queues.PASS_RULE["exam"]
    # The clock: 90 minutes for a sitting under the new rules and for the next one; one started before keeps its 180.
    item = {"kind": "exam", "minutes": 180}
    assert queues._timed(item)["minutes"] == 90 and queues._timed(item, {"detail": {"rules": 2}})["minutes"] == 90
    live = {"n": 1, "score": None, "passed": None, "started_at": 0, "detail": {}}
    L1 = queues.public()["items"]["L1"] | {"minutes": 180}
    assert queues.summary(L1, [live], None, 1)["minutes"] == 180 and queues.summary(L1, [], None, 1)["minutes"] == 90  # a sitting in progress shows its own clock
    assert queues._timed(item, {"detail": {}})["minutes"] == 180 and queues._timed({"kind": "practice", "minutes": None})["minutes"] is None
    # The first capstone rule had no miss clause.
    t = {"points": 97, "max": 100, "missed": ["CAP1-01"]}
    assert queues.passed("capstone", t, 1) is True and queues.passed("capstone", t) is False


def test_the_exam_clock_is_the_servers_and_a_run_out_sitting_is_marked_from_its_draft():
    h, email = account()
    p1 = start(h, "L1")
    assert p1["ends_at"] == p1["started_at"] + 60
    # Sent 30 seconds after the limit: inside the grace, so the body is marked.
    backdate(email, "L1#1", 90)
    assert send(h, p1, sheet(p1), "L1").json()["review"]["passed"] is True
    # Sitting 2: ten right answers saved, then the clock runs out. The late submit is refused whatever it holds, the
    # sitting is marked from the draft (not at 0) and it used an attempt.
    p2 = start(h, "L1")
    assert send(h, p2, sheet(p2)[:10], "L1", to="draft").json()["seconds_left"] > 0
    backdate(email, "L1#2", 60 + checks.GRACE_S + 1)
    for to in ("submit", "draft"):
        r = send(h, p2, sheet(p2), "L1", to=to)
        assert r.status_code == 409 and r.json()["detail"] == queues.TIMED_OUT
    q = c.get("/me/queues/L1", headers=h).json()
    assert q["paper"] is None and q["queue"]["attempts"][1] | {"started_at": 0, "at": 0} == {
        "n": 2, "score": 50, "accuracy": 50, "hostile": 50, "cause": 50, "passed": False, "right": 10, "total": 20, "missed_count": 0, "started_at": 0, "at": 0, "timed_out": True}
    assert c.get("/me/queues/L1/attempts/2", headers=h).json()["review"]["timed_out"] is True


def test_attempts_are_capped_at_three_and_the_last_sitting_opens_the_answers():
    h, _ = account()
    for n in (1, 2, 3):
        p = start(h, "L1")
        assert p["attempt"] == n and start(h, "L1")["attempt"] == n  # one sitting at a time
        rev = send(h, p, sheet(p, "wrong"), "L1").json()["review"]
        assert rev["passed"] is False and (rev["held"] is None) == (n == 3)
    r = c.post("/me/queues/L1/start", headers=h)
    assert r.status_code == 409 and r.json()["detail"] == "No attempt is left."
    q = c.get("/me/queues/L1", headers=h).json()["queue"]
    assert (q["attempts_used"], q["attempts_left"], q["passed"], q["best_score"]) == (3, 0, False, 0)
    assert c.get("/me/queues/L1/attempts/1", headers=h).json()["review"]["missed"] == ["L1A-01"]


def test_the_ai_mentor_is_off_only_while_an_l1_sitting_is_running():
    from app import tutor
    h, email = account()
    uid = raw().execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()[0]
    live = lambda: (lambda con: (tutor.exam_open(con, uid), con.close())[0])(raw())  # noqa: E731
    start(h)  # a practice queue does not switch it off
    assert live() is False
    p = start(h, "L1")
    assert live() is True
    send(h, p, sheet(p), "L1")
    assert live() is False


# ── The capstone ─────────────────────────────────────────────────────────────────────────────────────────────────────

def test_the_handover_note_check_accepts_a_good_note_and_rejects_an_empty_one():
    h, _ = account()
    p = start(h, "CAP")
    for empty in (None, "", "   "):
        r = send(h, p, sheet(p), "CAP", note=empty)
        assert r.status_code == 422 and r.json()["detail"] == "Write the handover note before you submit the day.", r.text
    assert c.get("/me/queues/CAP", headers=h).json()["paper"]["part"] == 1  # nothing was marked
    # Day 1: a good note names the escalated alert, the user and something to watch, in 40 words or more.
    r = send(h, p, sheet(p), "CAP", note=NOTE.format(ref="CAP1-01"))
    rev = r.json()["review"]
    day = rev["parts"][0]
    assert r.json()["next_part"] == 2 and (rev["score"], rev["passed"]) == (None, None) and (day["score"], day["accuracy"], day["missed_count"]) == (100, 100, 0)
    assert (day["note"]["note_points"], day["note"]["short"]) == (500, False)
    # The same chain runs through all three days and through every attempt, so no key and no story of it is shown yet.
    assert rev["held"] == queues.HELD["capstone"] and rev["story"] is None and day["sets"] is None and day["missed"] is None and day["note"]["covered"] is None and day["note"]["must"] is None
    assert not [s for s in SECRETS if s in r.text.replace('"must":null', "")]
    # Day 2 opens with its own alerts only. A long note that names none of the facts earns 0 of the 500.
    p = c.get("/me/queues/CAP", headers=h).json()["paper"]
    assert (p["part"], p["parts_done"], [s["id"] for s in p["sets"]]) == (2, [1], ["CAP2"])
    r = send(h, p, sheet(p), "CAP", note="word " * 45)
    assert r.json()["review"]["parts"][1]["note"]["note_points"] == 0 and r.json()["review"]["parts"][1]["score"] == 37  # 300 of 800, rounded down
    # Day 3: the right facts in under 40 words earn 0 too. The attempt is marked and not passed, so with attempts left the
    # score and the counts are shown and the key is not (rules 3, spec M).
    p = c.get("/me/queues/CAP", headers=h).json()["paper"]
    r = send(h, p, sheet(p), "CAP", note="CAP3-03 maria.santos 203.0.113.58")
    rev, q = r.json()["review"], r.json()["queue"]
    assert r.json()["next_part"] is None and rev["held"] == queues.HELD["capstone"] and [d["note"]["short"] for d in rev["parts"]] == [False, False, True]
    # 900 alert points and 500 of 1,500 note points: 1,400 of 2,400 is 58%, under the 80% bar.
    assert (rev["score"], rev["passed"], rev["accuracy"], rev["right"], rev["total"]) == (58, False, 100, 9, 9)
    assert not [s for s in SECRETS if s in r.text.replace('"must":null', "")] and (rev["story"], rev["missed"], rev["missed_count"]) == (None, None, 0)
    assert [x["key"] for x in rev["conditions"]] == ["points", "missed"]
    assert (q["attempts_used"], q["attempts_left"], q["best_score"], q["passed"]) == (1, 2, 58, False)
    # A second attempt with a good note every day passes; the best is kept.
    for n in (1, 2, 3):
        p = start(h, "CAP")
        r = send(h, p, sheet(p), "CAP", note=NOTE.format(ref=f"CAP{n}-0{n}"))
    assert (r.json()["review"]["score"], r.json()["review"]["passed"], r.json()["queue"]["best_score"], r.json()["queue"]["passed"]) == (100, True, 100, True)
    # The pass opens the answers of every attempt, the first one's too, and with them the attack told day by day.
    rev = c.get("/me/queues/CAP/attempts/1", headers=h).json()["review"]
    assert rev["held"] is None and rev["parts"][0]["note"]["covered"] == [True, True, True] and rev["parts"][1]["note"]["covered"] == [False, False, False]
    assert rev["parts"][0]["note"]["must"][0] == ["CAP1-01", "id-CAP1-01"] and rev["parts"][2]["sets"][0]["alerts"][2]["reason"] == "WHY-CAP3-03"
    assert rev["story"] == r.json()["review"]["story"] == [
        {"day": n, "title": f"TOLD-CAP{n}", "total": 3, "events": [{"ref": f"CAP{n}-0{n}", "pos": n, "time": f"01:0{n}", "text": f"TOLD-CAP{n}-0{n}"}]} for n in (1, 2, 3)]


def test_the_capstone_answers_open_on_the_last_attempt_and_an_older_attempt_keeps_its_promise():
    h, email = account()

    def shift() -> dict:
        for n in (1, 2, 3):
            p = start(h, "CAP")
            if p["attempt"] == 1 and n == 1:  # as an attempt started before rules 3 is stored
                con = raw()
                con.execute("UPDATE results SET detail = json_set(detail, '$.rules', 2) WHERE kind = 'soc_queue' AND key = 'CAP#1' AND user_id = (SELECT id FROM users WHERE email = ?)", (email,))
                con.commit()
                con.close()
            r = send(h, p, sheet(p, "wrong"), "CAP", note="word " * 45)
            if n < 3:
                assert r.json()["review"]["held"] == (queues.HELD_2 if p["attempt"] == 1 else queues.HELD["capstone"])
        return r.json()["review"]

    first = shift()  # it was told its answers open after day 3, so they do
    assert (first["rules"], first["passed"], first["held"], len(first["story"])) == (2, False, None, 3) and first["missed"] == ["CAP1-01", "CAP2-02", "CAP3-03"]
    second = shift()
    assert (second["rules"], second["passed"], second["held"], second["missed"], second["missed_count"]) == (3, False, queues.HELD["capstone"], None, 3)
    assert second["story"] is None and all(p["sets"] is None for p in second["parts"])
    assert shift()["held"] is None  # the last attempt is used
    assert c.get("/me/queues/CAP/attempts/2", headers=h).json()["review"]["missed"] == ["CAP1-01", "CAP2-02", "CAP3-03"]


def test_a_second_cause_is_marked_right_and_shown_only_in_the_review(monkeypatch):
    monkeypatch.setattr(build_queues, "ALSO_CAUSE", {"TQ1-02": ("business_normal", "noisy_rule"), "TQ1-01": ("scanner", "noisy_rule")})  # the second does not fit its key
    pub, keys = build_queues.split(SEEDS, ITEMS, {})
    assert "k_also_cause" not in json.dumps(pub)
    monkeypatch.setattr(queues, "keys", lambda: keys)
    h, _ = account()
    r = start(h)
    rev = send(h, r, sheet(r, but={"TQ1-02": ["BTP", "P4", "noisy_rule"], "TQ1-03": ["BTP", "P4", "noisy_rule"]})).json()["review"]
    got = rev["parts"][0]["sets"][0]["alerts"]
    assert got[1]["right"] == [True] * 3 and got[1]["key"]["also_cause"] == "noisy_rule" and "also_cause" not in got[0]["key"]
    assert got[2]["right"][2] is False


def test_a_changed_alert_never_reaches_an_attempt_made_before_it(monkeypatch):
    """An edition (build_queues.EDITIONS) keeps the references and changes one alert. A stored attempt, finished or open,
    reads the alerts it was made on; the next attempt gets the edition and records it."""
    h, email = account()
    old = start(h, "L1")
    monkeypatch.setitem(build_queues.EDITIONS, "L1BX", ("L1B", "L1B-02"))
    new = json.loads(json.dumps(SEEDS["L1B"])) | {"id": "L1BX"}
    new["alerts"][1]["alert"]["rule"]["description"] = "the changed alert"
    new["key"]["L1B-02"] |= {"verdict": "TP", "priority": "P2", "cause": "hostile", "reason": "WHY-CHANGED"}
    items = json.loads(json.dumps(ITEMS))
    items[3]["parts"][0]["now"] = ["L1A", "L1BX"]
    pub, keys = build_queues.split(SEEDS | {"L1BX": new}, items, {})
    assert keys["L1BX"]["alerts"]["L1B-02"]["k_also"] == "P1" and not [r for s, ks in keys.items() for r, k in ks["alerts"].items() if "k_also" in k and s != "L1BX"]
    monkeypatch.setattr(queues, "public", lambda: pub)
    monkeypatch.setattr(queues, "keys", lambda: keys)
    monkeypatch.setitem(SEEDS, "L1BX", new)
    p = start(h, "L1")
    assert p["attempt"] == old["attempt"] and p["sets"] == old["sets"]  # the sitting that was open is untouched
    send(h, p, sheet(p, "wrong"), "L1")
    p = start(h, "L1")
    assert [s["id"] for s in p["sets"]] == ["L1A", "L1BX"] and p["sets"][1]["alerts"][1]["alert"]["rule"]["description"] == "the changed alert"
    assert send(h, p, sheet(p), "L1").json()["review"]["score"] == 100
    ids = [[s["id"] for s in c.get(f"/me/queues/L1/attempts/{n}", headers=h).json()["review"]["parts"][0]["sets"]] for n in (1, 2)]
    assert ids == [["L1A", "L1B"], ["L1A", "L1BX"]]


def test_a_missed_high_severity_true_positive_fails_the_capstone_whatever_the_points():
    h, _ = account()

    def shift(but: dict) -> dict:
        for n in (1, 2, 3):
            p = start(h, "CAP")
            r = send(h, p, sheet(p, but=but), "CAP", note=NOTE.format(ref=f"CAP{n}-0{n}"))
        return r.json()

    # Day 2's true positive closed as benign, everything else right: 2,340 of 2,400 points (97.5%, shown as 97) and not passed.
    got = shift({"CAP2-02": ["BTP", "P1", "hostile"]})
    assert (got["review"]["score"], got["review"]["missed_count"], got["review"]["passed"], got["review"]["pass_rule"]) == (97, 1, False, queues.PASS_RULE["capstone"])
    assert got["review"]["missed"] is None  # how many, not which: the retake is the same alerts
    assert got["review"]["conditions"] == [{"key": "points", "ok": True, "got": 2340, "of": 2400, "needs": 80}, {"key": "missed", "ok": False, "got": 1, "of": None, "needs": 0}]
    assert (got["queue"]["best_score"], got["queue"]["passed"]) == (97, False)
    # Nothing missed and every priority wrong: 2,220 points (92%), a pass. The best kept is the pass, not the higher score.
    got = shift({r: [k["verdict"], "P3", k["cause"]] for s in ("CAP1", "CAP2", "CAP3") for r, k in SEEDS[s]["key"].items()})
    assert (got["review"]["score"], got["review"]["missed"], got["review"]["passed"]) == (92, [], True)
    assert (got["queue"]["best_score"], got["queue"]["passed"]) == (92, True)


# ── The certificate (programme.queue_needs, spec J4) ─────────────────────────────────────────────────────────────────

def cert(h: dict, tier: str = "soc101") -> dict:
    return next(x for x in c.get("/me/certificates", headers=h).json()["certificates"] if x["tier"] == tier)


def test_the_soc_101_certificate_also_needs_a_passed_capstone_and_a_passed_l1_exam():
    h, _ = account("Cert Seeker")
    cap, exam = "Pass the capstone shift (week 15).", "Pass the L1 triage exam (week 16)."
    got = cert(h)
    assert got["status"] == "preview" and len(got["missing"]) == 3 and got["missing"][0].startswith("Pass T")
    assert [(x["id"], x["kind"], x["passed"], x["attempts_left"]) for x in got["also"]] == [("CAP", "capstone", False, 3), ("L1", "exam", False, 3)]
    # Every task passed is no longer enough for SOC 101, and the page says exactly what is left.
    pass_lab(h, "V1-C99")
    got = cert(h)
    assert got["status"] == "preview" and not got["earned"] and got["missing"] == [f"{cap} You have 3 attempts left.", f"{exam} You have 3 sittings left."]
    # SOC 100 has no capstone and no triage exam: its tasks alone, as before. The practice queues count for neither.
    pass_lab(h, "V0-C98")
    assert (cert(h, "soc100")["status"], cert(h, "soc100")["also"], cert(h, "soc100")["missing"]) == ("issued", [], [])
    send(h, p := start(h), sheet(p))
    # The exam passed, the capstone under way, then done: only then is it issued, dated when the last of them was passed.
    send(h, p := start(h, "L1"), sheet(p), "L1")
    assert cert(h)["missing"] == [f"{cap} You have 3 attempts left."]
    for n in (1, 2, 3):
        p = start(h, "CAP")
        assert cert(h)["missing"] == [f"{cap} Your attempt in progress is not finished yet."]
        done = send(h, p, sheet(p), "CAP", note=NOTE.format(ref=f"CAP{n}-0{n}")).json()
    got = cert(h)
    assert (got["status"], got["earned"], got["missing"], [x["passed"] for x in got["also"]]) == ("issued", True, [], [True, True])
    assert got["issued_at"] == done["review"]["at"] and c.get("/verify/" + got["id"]).json()["valid"] is True
    # No sitting left and not passed: said plainly, and nothing is issued.
    h, _ = account("Out Of Sittings")
    pass_lab(h, "V1-C99")
    for _n in (1, 2, 3):
        send(h, p := start(h, "L1"), sheet(p, "wrong"), "L1")
    assert cert(h)["missing"][1] == f"{exam} It is not passed and no sitting is left, so this certificate cannot be issued as things stand."
    assert cert(h)["status"] == "preview"


def test_a_certificate_issued_before_the_capstone_and_the_exam_counted_stays_issued(monkeypatch):
    h, _ = account("Early Holder")
    monkeypatch.setattr(queues, "public", lambda: {"order": [], "items": {}, "sets": {}})  # the rule as it was: tasks alone
    pass_lab(h, "V1-C99")
    before = cert(h)
    assert before["status"] == "issued"
    monkeypatch.setattr(queues, "public", lambda: PUB)
    got = cert(h)
    assert (got["status"], got["earned"], got["id"], got["issued_at"], got["missing"]) == ("issued", True, before["id"], before["issued_at"], [])
    assert [x["passed"] for x in got["also"]] == [False, False] and c.get("/verify/" + got["id"]).json()["valid"] is True


# ── Opening ──────────────────────────────────────────────────────────────────────────────────────────────────────────

def test_a_queue_opens_under_the_knowledge_checks_rule_and_then_stays_open(monkeypatch):
    monkeypatch.setattr(settings, "unlock_all_tasks", False)
    h, _ = account()
    qs = {q["id"]: q for q in c.get("/me/queues", headers=h).json()["queues"]}
    # TQ1 waits for its week's task (V0-C98 is week 1), the capstone and the exam for every SOC 101 task (V1-C99).
    assert (qs["TQ1"]["open"], qs["TQ1"]["why_closed"]) == (False, "Opens once you submit T1.1.") and not qs["CAP"]["open"] and not qs["L1"]["open"]
    r = c.post("/me/queues/TQ1/start", headers=h)
    assert r.status_code == 409 and r.json()["detail"] == "Opens once you submit T1.1."
    pass_lab(h, "V0-C98")
    qs = {q["id"]: q for q in c.get("/me/queues", headers=h).json()["queues"]}
    assert qs["TQ1"]["open"] and not qs["L1"]["open"]
    start(h)
    assert c.post("/me/soc/V0-C98/reset", headers=h).status_code == 200
    assert c.get("/me/queues/TQ1", headers=h).json()["queue"]["open"]  # started once, it never locks again


# ── The real sets ────────────────────────────────────────────────────────────────────────────────────────────────────

REAL_SEEDS = build_queues.SEED / "soc" / "queues"
OUT = build_queues.RANGE / "out"


@pytest.mark.skipif(any(not (REAL_SEEDS / f"{s}.json").exists() for s in build_queues.SETS), reason="the seed files are not all built")
def test_the_real_sets_are_valid_and_build_without_a_key_in_the_public_file(monkeypatch):
    seeds = {s: json.loads((REAL_SEEDS / f"{s}.json").read_text(encoding="utf-8")) for s in build_queues.SETS}
    assert {s: build_queues.validate(x) for s, x in seeds.items()} == {s: [] for s in seeds} and build_queues.cross(seeds) == []
    pub, keys = build_queues.split(seeds)
    assert [(q["id"], sum(len(pub["sets"][s]["alerts"]) for p in q["parts"] for s in p["sets"])) for q in pub["items"].values()] == [
        ("TQ1", 20), ("TQ2", 20), ("CAP", 120), ("L1", 40)]
    assert pub["items"]["L1"]["minutes"] == 90 == queues._timed(pub["items"]["L1"])["minutes"]  # a sitting is 90 minutes (spec J)
    # The design's five seeded true positives, for every pair of clients a learner can be given.
    tp = lambda s: sum(k["k_verdict"] == "TP" for k in keys[s]["alerts"].values())  # noqa: E731
    assert {tp(a) + tp(b) for a in pub["slots"]["A"].values() for b in pub["slots"]["B"].values()} == {5}
    assert list(pub["slots"]["A"].values()) == build_queues.SLOTS["A"] and list(pub["slots"]["B"].values()) == build_queues.SLOTS["B"]
    assert [(q["id"], q["slot"], q["title"]) for q in pub["items"].values()][:2] == [("TQ1", "A", "Graded triage queue 1"), ("TQ2", "B", "Graded triage queue 2")]
    card = set(pub["sets"]["TQ1"]["client"])
    assert card == set(build_queues.CARD) | {"domains", "sites", "agents", "devices"}
    # A fresh set's card also holds the client's records, and it alone offers Indeterminate (docs/range/FRESH_SETS.md).
    assert all(set(pub["sets"][s]["client"]) == card | {"records"} for s in build_queues.FRESH)
    assert {s for s, x in pub["sets"].items() if x.get("unsettled")} == set(build_queues.FRESH)
    text = json.dumps(pub, ensure_ascii=False)
    assert "for row" not in text  # the prompt's "Server for row 41" is resolved to that row's product on the card
    # Nothing of the prompt that states the true-positive rate or names the attack chain reaches the card.
    assert not [s for s in ("Queue profile", "true positives", "Example chain", "criticality", "Scenario material") if s in text]
    assert all(k["k_evidence"] not in text for ks in keys.values() for k in ks["alerts"].values())
    # The built files the API reads are these seeds, split.
    assert json.loads((build_queues.SEED / "soc_queues.json").read_text(encoding="utf-8")) == pub
    assert json.loads((build_queues.SEED / "soc_queue_keys.json").read_text(encoding="utf-8")) == keys
    # A full key answers every real queue at 100, and each capstone day's own facts make a full-marks note. (The
    # practice queues here are the items' own sets, TQ1 and TQ2; test_orgs.py answers every client's set.)
    for q in pub["items"].values():
        for part, sets in [(p, s) for p in q["parts"] for s in (p["sets"], p.get("now", p["sets"]))]:
            ans = {ref: [k["k_verdict"], k["k_priority"], k["k_cause"]] for s in sets for ref, k in keys[s]["alerts"].items()}
            note = " ".join(g[0] for g in keys[sets[0]]["note"]["must"]) + " word" * 40 if part["note"] else ""
            monkeypatch.setattr(queues, "keys", lambda: keys)  # the fixture's sample keys are swapped for the real ones here
            m = queues.mark(part, sets, ans, note)
            assert m["points"] == m["max"] and m["right"] == m["total"] and m["missed"] == [], (q["id"], part["n"])


@pytest.mark.skipif(any(not (REAL_SEEDS / f"{s}.json").exists() for s in build_queues.SETS), reason="the seed files are not all built")
def test_the_ai_cases_are_one_changed_alert_a_set_and_claim_no_proof_of_a_voice():
    seeds = {s: json.loads((REAL_SEEDS / f"{s}.json").read_text(encoding="utf-8")) for s in build_queues.SETS}
    pub, keys = build_queues.split(seeds)
    assert [p["now"] for q in ("CAP", "L1") for p in pub["items"][q]["parts"] if "now" in p] == [["CAP2R2"], ["CAP3R2"], ["L1AR2", "L1BR2"]]
    tps = lambda s: [r for r, k in keys[s]["alerts"].items() if k["k_verdict"] == "TP"]  # noqa: E731
    assert [len(tps(s)) for s in ("CAP1", "CAP2R2", "CAP3R2", "L1AR2", "L1BR2")] == [3, 4, 4, 3, 3]
    # Each day tells every true positive once, in order, and the chain's steps run 1 to 11 across the three days.
    assert all([r for r, k in keys[s]["alerts"].items() if "k_story" in k] == tps(s) for s in build_queues.CAPS)
    assert [keys[s]["alerts"][r]["k_step"] for s in ("CAP1", "CAP2R2", "CAP3R2") for r in tps(s)] == [f"Chain step {n}" for n in range(1, 12)]
    # The two Copilot alerts differ where the evidence is, the address, and not in the rule.
    a, b = (x["alert"] for x in seeds["CAP3R2"]["alerts"][18:20])
    assert a["rule"] | {"firedtimes": 2} == b["rule"] and a["data"]["office365"]["ClientIP"] == "192.0.2.20" and b["data"]["office365"]["ClientIP"] == "198.51.100.73"
    # No key says a voice was cloned.
    for sid, ref in (("CAP2R2", "CAP2-25"), ("TQ1EB", "TQ1EB-09")):
        assert "cannot show" in keys[sid]["alerts"][ref]["k_reason"], ref
    # An edition that touches anything else is refused.
    bad = json.loads(json.dumps(seeds["L1BR2"]))
    bad["key"]["L1B-03"]["priority"] = "P2"
    assert "L1BR2: every alert" in " ".join(build_queues.cross(seeds | {"L1BR2": bad}))


@pytest.mark.skipif(not (OUT / "TQ1").is_dir(), reason="tools/range/out is not here (a deployed backend has no tools/)")
def test_build_queues_refuses_a_tampered_set(tmp_path):
    def tampered(change) -> str:
        folder = tmp_path / "TQ1"
        shutil.rmtree(folder, ignore_errors=True)
        shutil.copytree(OUT / "TQ1", folder)
        lines = (folder / "alerts.ndjson").read_text(encoding="utf-8").splitlines()
        key = json.loads((folder / "key.json").read_text(encoding="utf-8"))
        change(lines, key)
        (folder / "alerts.ndjson").write_text("\n".join(lines) + "\n", encoding="utf-8")
        (folder / "key.json").write_text(json.dumps(key), encoding="utf-8")
        return " | ".join(build_queues.from_folder("TQ1", folder)[1])

    def alert(lines, i, change):
        a = json.loads(lines[i])
        change(a)
        lines[i] = json.dumps(a)

    assert tampered(lambda lines, key: None) == ""  # the copy itself is sound
    # An alert changed after the checker passed it: check_alerts.py is run on what is there, and says which line.
    assert "check_alerts.py: line 3" in tampered(lambda lines, key: alert(lines, 2, lambda a: a["agent"].update(ip="10.99.0.1")))
    assert "check_alerts.py" in tampered(lambda lines, key: alert(lines, 0, lambda a: a["rule"].update(level=15)))
    # A key that is not the key of these alerts.
    assert "not exactly the alerts' ids" in tampered(lambda lines, key: key[4].update(id="1.2"))
    assert "not exactly the alerts' ids" in tampered(lambda lines, key: key.pop())
    assert "not exactly the alerts' ids" in tampered(lambda lines, key: lines.pop())
    assert "not in its list" in tampered(lambda lines, key: key[0].update(verdict="IND"))
    assert "must go together" in tampered(lambda lines, key: key[0].update(cause="hostile", verdict="BTP"))
    assert "reason and evidence" in tampered(lambda lines, key: key[0].update(reason=" "))
    assert "em dash" in tampered(lambda lines, key: key[0].update(reason="One thing — and another."))
    assert "this set has 20 and 3" in tampered(lambda lines, key: next(k for k in key if k["verdict"] == "TP").update(verdict="BTP", cause="scanner"))
    assert "training, simulated or scenario" in tampered(lambda lines, key: alert(lines, 1, lambda a: a.update(full_log=a.get("full_log", "") + " scenario")))
    # A seed file edited by hand is refused by the same checks, and so are capstone days out of order.
    seeds = {s: json.loads((REAL_SEEDS / f"{s}.json").read_text(encoding="utf-8")) for s in build_queues.SETS}
    assert build_queues.cross(seeds | {"CAP2": seeds["CAP3"], "CAP3": seeds["CAP2"]}) != []
    bad = json.loads(json.dumps(seeds["CAP1"]))
    bad["handover"]["watch"][0] = "not-in-any-alert.example"
    assert "does not appear in this day's alerts" in " ".join(build_queues.validate(bad))
    del bad["handover"]
    assert "needs handover" in " ".join(build_queues.validate(bad))


# ── Two requests at once ─────────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("qid,note", [("TQ1", None), ("CAP", NOTE.format(ref="CAP1-01"))])
def test_a_late_autosave_never_wipes_marks_and_an_autosave_never_stops_a_submit(monkeypatch, qid, note):
    """The other request runs to its end between this one's read and its write. Marks were lost this way (the desk then
    failed on every page for that learner)."""
    real, h = checks.save, account()[0]

    def between(other):
        def save(*a):
            monkeypatch.setattr(checks, "save", real)
            assert other().status_code == 200
            return real(*a)
        monkeypatch.setattr(checks, "save", save)
    p = start(h, qid)
    between(lambda: send(h, p, sheet(p), qid, note))
    assert send(h, p, sheet(p, "wrong"), qid, note, to="draft").status_code == 409  # the submit stands
    assert c.get(f"/me/queues/{qid}/attempts/1", headers=h).json()["review"]["right"] == len(sheet(p))
    assert c.get("/me/queues", headers=h).status_code == c.get("/me/record", headers=h).status_code == 200
    h = account()[0]
    p = start(h, qid)
    between(lambda: send(h, p, sheet(p, "wrong"), qid, note, to="draft"))
    r = send(h, p, sheet(p), qid, note)  # what was submitted is marked, not the draft
    assert r.status_code == 200 and r.json()["review"]["right"] == len(sheet(p))
