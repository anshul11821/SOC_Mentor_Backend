"""Two clients per learner (app/orgs.py, app/queues.py; docs/orgs/ORG_PLAN.md section F, docs/range/QUEUE_SPEC.md section L).

The API tests run in test_api.py's world (a temp database) on a sample pool of three enterprise clients and two
education clients, split by the real build_queues.split. The last tests read the real built seed, the frozen pick and
the frozen set hashes in tests/fixtures/. Run: python -m pytest tests/test_orgs.py -q

    python tests/test_orgs.py freeze    adds what is not frozen yet to tests/fixtures/ (a new set's hash; the picks
                                        when there are none). It never changes an entry that is there.
"""
import hashlib
import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest

from test_api import account, c, raw, settings  # noqa: I001  (sets the temp database before the app loads)

import build_queues
import test_triage as triage
from app import checks, orgs, queues
from test_triage import HAND, SECRETS, send, start

NAMES = {"TQ1": "CloudTech Solutions Enterprise", "TQ1E": "Enterprise Shared Services Group", "TQ1M": "American Media Networks Corp",
         "TQ2": "Metropolitan Research University", "TQ2L": "LearnTech Educational Solutions", "L1A": "Apex Software Development Group",
         "L1B": "Strategic Advisory Consultants", "CAP1": "GlobalConnect Customer Solutions", "CAP2": "GlobalConnect Customer Solutions",
         "CAP3": "GlobalConnect Customer Solutions"}
TENANT = {"TQ1": "cloudtech", "TQ1E": "ess", "TQ1M": "amn", "TQ2": "metro", "TQ2L": "learntech"}


def seed(sid: str, verdicts: str, handover: dict | None = None, client: str | None = None) -> dict:
    """test_triage's sample set with a client card as far as orgs reads one."""
    name = NAMES[client or sid]
    return triage.seed(sid, verdicts, handover) | {"client": {"name": name, "tenant": TENANT.get(client or sid, name.lower()), "industry": f"Industry of {name}"}}


# An enterprise set holds 3 true positives and an education set 2, as the real ones do.
SEEDS = {s["id"]: s for s in (seed("TQ1", "TTTBF"), seed("TQ1E", "BTTTF"), seed("TQ1M", "FBTTT"), seed("TQ2", "TTBBF"), seed("TQ2L", "BFBTT"),
                              seed("L1A", "T" + "B" * 9), seed("L1B", "B" * 10), seed("CAP1", "TBF", HAND), seed("CAP2", "BTB", HAND), seed("CAP3", "BBT", HAND))}
SLOTS = {"A": ["TQ1", "TQ1E", "TQ1M"], "B": ["TQ2", "TQ2L"]}
ITEMS = [build_queues._item("TQ1", "practice", "Queue 1", 1, "week", None, None, [(None, ["TQ1"], False)], "A"),
         build_queues._item("TQ2", "practice", "Queue 2", 1, "week", None, None, [(None, ["TQ2"], False)], "B"),
         build_queues._item("CAP", "capstone", "Capstone", 15, "tier", None, 3, [(f"Day {n}", [f"CAP{n}"], True) for n in (1, 2, 3)]),
         build_queues._item("L1", "exam", "L1 triage exam", 16, "tier", 1, 3, [(None, ["L1A", "L1B"], False)])]
PUB, KEYS = build_queues.split(SEEDS, ITEMS, SLOTS)
POOL = orgs.pool_of(PUB)

FIXTURES = Path(__file__).parent / "fixtures"
PICKS, HASHES = FIXTURES / "org_picks.json", FIXTURES / "queue_sets.json"
REAL_SEEDS = build_queues.SEED / "soc" / "queues"
_REAL = [build_queues.SEED / f for f in ("soc_queues.json", "soc_queue_keys.json")]
REAL_PUB, REAL_KEYS = (json.loads(f.read_text(encoding="utf-8")) for f in _REAL) if all(f.exists() for f in _REAL) else ({}, {})
built = pytest.mark.skipif(not REAL_PUB.get("slots"), reason="the queues are not built with a pool (python scripts/build_queues.py)")
LOCAL_DB = build_queues.ROOT / "data" / "soc.db"


@pytest.fixture(autouse=True)
def sample(monkeypatch):
    monkeypatch.setattr(queues, "public", lambda: PUB)
    monkeypatch.setattr(queues, "keys", lambda: KEYS)
    monkeypatch.setattr(settings, "unlock_all_tasks", True)


def learner(a: str | None = None, b: str | None = None, pool: dict | None = None) -> tuple[dict, str, int]:
    """A new learner whose pick is (a, b), None for any: (auth headers, email, account id). Account ids cannot be
    chosen here, so accounts are made until the pick fits: every run of n ids holds each of the n pairs once."""
    for _ in range(40):
        h, email = account()
        uid = c.get("/me", headers=h).json()["id"]
        got = orgs.pick(uid, pool or POOL)
        if a in (None, got[0]) and b in (None, got[1]):
            return h, email, uid
    raise AssertionError(f"no account drew {(a, b)}")


def right(paper: dict, keys: dict | None = None, but: dict | None = None) -> list[dict]:
    """The key's own answers for the open part; `but` = {ref: [verdict, priority, cause]} overrides."""
    out = []
    for s in paper["sets"]:
        for ref, k in (keys or KEYS)[s["id"]]["alerts"].items():
            v, p, cs = (but or {}).get(ref, [k["k_verdict"], k["k_priority"], k["k_cause"]])
            out.append({"ref": ref, "verdict": v, "priority": p, "cause": cs})
    return out


def rows(uid: int) -> list[tuple]:
    con = raw()
    out = con.execute("SELECT key, passed, score, detail, created_at FROM results WHERE user_id = ? AND kind = 'soc_queue' ORDER BY key", (uid,)).fetchall()
    con.close()
    return out


def store(uid: int, key: str, detail: dict, score: float | None = None, passed: int | None = None) -> None:
    """A row put straight into the table, as an attempt stored before 23 Dec 2026 is: no detail.sets."""
    con = raw()
    con.execute("INSERT INTO results (user_id, kind, key, passed, score, detail, created_at) VALUES (?, 'soc_queue', ?, ?, ?, ?, ?)",
                (uid, key, passed, score, json.dumps(detail), time.time() - 60))
    con.commit()
    con.close()


def leaves(x, path: str = "") -> list[tuple[str, object]]:
    """Every (key, value) of a JSON reply, at any depth."""
    if isinstance(x, dict):
        return [kv for k, v in x.items() for kv in [(k, None), *leaves(v, k)]]
    if isinstance(x, list):
        return [kv for v in x for kv in leaves(v, path)]
    return [(path, x)]


def clean(replies: list, keys: dict, others: list[str], pub: dict) -> None:
    """No reply holds a key field, a key's sentence, a client card line a learner may not see, or anything of a set in
    `others` (the pool's sets that are not this learner's): the check of docs/range/CHECK.md section 1, as a test."""
    for r in replies:
        assert r.status_code == 200, (r.url, r.text)
        got = leaves(r.json())
        names = {k for k, _ in got}
        text = "\n".join(str(v) for _, v in got if isinstance(v, str))
        # Field names: the key's are k_<name> (an alert has real fields called reason and evidence, so those prove nothing).
        assert not [k for k in names if k.startswith("k_") or k in ("handover", "must")], r.url
        assert not [s for s in ("Queue profile", "Scenario material", "SOC tier", "Example chain") if s in text], r.url
        assert not [ref for sid in keys for ref, k in keys[sid]["alerts"].items() if k["k_reason"] in text or k["k_evidence"] in text], r.url
        for sid in others:
            assert f'"{sid}-' not in r.text and pub["sets"][sid]["client"]["name"] not in text, (r.url, sid)
            assert pub["sets"][sid]["client"]["tenant"] not in {v for _, v in got if isinstance(v, str)}, (r.url, sid)  # the label, as a whole value


# ── The pick ─────────────────────────────────────────────────────────────────────────────────────────────────────────

def test_the_pick_is_the_same_on_every_call_and_even_across_600_account_ids():
    orgs.demo()
    got = [orgs.pick(uid, POOL) for uid in range(1, 601)]
    assert got == [orgs.pick(uid, POOL) for uid in range(1, 601)]  # a pure function: no clock, no secret, no random
    # Each of the six pairs 100 times, so each enterprise client 200 times and each education client 300.
    assert {pair: got.count(pair) for pair in set(got)} == {(a, b): 100 for a in POOL["A"] for b in POOL["B"]}
    assert [sum(a == x for a, _ in got) for x in POOL["A"]] == [200] * 3 and [sum(b == x for _, b in got) for x in POOL["B"]] == [300] * 2
    # Whatever the pool's size, every block of n ids in a row holds each of the n pairs exactly once.
    for pool in (POOL, {"A": POOL["A"][:2], "B": POOL["B"]}, {"A": POOL["A"], "B": POOL["B"][:1]}, {"A": POOL["A"][:1], "B": POOL["B"][:1]}):
        n = len(pool["A"]) * len(pool["B"])
        assert all(len({orgs.pick(uid, pool) for uid in range(k, k + n)}) == n for k in range(1, 601 - n, n)), pool
    # The plan's worked example (ORG_PLAN B2), ids 1 to 6.
    assert got[:6] == [("cloudtech", "learntech"), ("cloudtech", "metro"), ("ess", "metro"), ("amn", "metro"), ("amn", "learntech"), ("ess", "learntech")]
    # The same account reads the same two clients on every call, and they are the pick.
    h, _, uid = learner()
    me = c.get("/me", headers=h).json()
    assert me == c.get("/me", headers=h).json() and tuple(x["tenant"] for x in me["clients"]) == orgs.pick(uid, POOL)


# ── A learner who is not on the default clients ──────────────────────────────────────────────────────────────────────

def test_a_learner_on_other_clients_walks_both_queues_on_their_own_sets():
    h, _, uid = learner("amn", "learntech")
    me = c.get("/me", headers=h).json()
    assert me["drawn"] is True and me["clients"] == [
        {"slot": "A", "name": NAMES["TQ1M"], "tenant": "amn", "industry": f"Industry of {NAMES['TQ1M']}", "queue": "TQ1", "week": 1, "pinned": False},
        {"slot": "B", "name": NAMES["TQ2L"], "tenant": "learntech", "industry": f"Industry of {NAMES['TQ2L']}", "queue": "TQ2", "week": 1, "pinned": False}]
    cards = c.get("/me/clients", headers=h).json()["clients"]
    assert [set(x) for x in cards] == [{"slot", "queue", "week", "pinned", "card"}] * 2
    assert [x["card"] for x in cards] == [SEEDS["TQ1M"]["client"], SEEDS["TQ2L"]["client"]]
    qs = {q["id"]: q for q in c.get("/me/queues", headers=h).json()["queues"]}
    assert (qs["TQ1"]["title"], qs["TQ1"]["alerts"], qs["TQ1"]["client"]) == (f"Queue 1: {NAMES['TQ1M']}", 5, {k: SEEDS["TQ1M"]["client"][k] for k in ("name", "tenant", "industry")})
    assert qs["TQ2"]["title"] == f"Queue 2: {NAMES['TQ2L']}" and (qs["CAP"]["title"], qs["CAP"]["client"], qs["L1"]["client"]) == ("Capstone", None, None)
    # Queue 1 is American Media's own alerts, and nothing of CloudTech's.
    first = c.post("/me/queues/TQ1/start", headers=h)
    p = first.json()["paper"]
    assert [s["id"] for s in p["sets"]] == ["TQ1M"] and p["sets"][0]["client"] == SEEDS["TQ1M"]["client"] and p["sets"][0]["alerts"] == SEEDS["TQ1M"]["alerts"]
    assert '"TQ1-' not in first.text and NAMES["TQ1"] not in first.text
    # A draft is saved against those references and read back; one of another client's set is refused.
    part = [{"ref": "TQ1M-03", "verdict": "TP", "priority": None, "cause": None}]
    assert send(h, p, part, to="draft").status_code == 200 and send(h, p, [part[0] | {"ref": "TQ1-01"}], to="draft").status_code == 422
    assert c.get("/me/queues/TQ1", headers=h).json()["paper"]["draft"]["answers"] == {"TQ1M-03": ["TP", None, None]}
    r = send(h, p, right(p))
    rev = r.json()["review"]
    assert (rev["score"], rev["right"], rev["total"], rev["passed"]) == (100, 5, 5, True) and r.json()["queue"]["title"] == f"Queue 1: {NAMES['TQ1M']}"
    assert [s["id"] for s in rev["parts"][0]["sets"]] == ["TQ1M"] and rev["parts"][0]["sets"][0]["alerts"][2]["reason"] == "WHY-TQ1M-03"
    assert "WHY-TQ1-" not in r.text and "WHY-TQ1E-" not in r.text
    # The attempt's own row says which set it was served, the download carries it, and the learner is now pinned.
    assert json.loads(rows(uid)[0][3])["sets"] == {"1": ["TQ1M"]}
    assert c.get("/me/export", headers=h).json()["queue_attempts"][0]["sets"] == {"1": ["TQ1M"]}
    assert [x["pinned"] for x in c.get("/me", headers=h).json()["clients"]] == [True, False]
    # Queue 2 is LearnTech's. Together: every decision and the five seeded true positives, as for any other pair.
    p = start(h, "TQ2")
    assert [s["id"] for s in p["sets"]] == ["TQ2L"] and send(h, p, right(p), "TQ2").json()["review"]["score"] == 100
    assert c.get("/me/queues", headers=h).json()["combined"] == {"decisions": 10, "right": 10, "accuracy": 100, "passed": True, "tps": 5, "tps_found": 5}
    # The capstone and the exam are the same sets for everyone, and their rows record no set of their own.
    assert [s["id"] for s in start(h, "L1")["sets"]] == ["L1A", "L1B"] and [s["id"] for s in start(h, "CAP")["sets"]] == ["CAP1"]
    assert ["sets" in json.loads(d) for k, _, _, d, _ in rows(uid) if k[:2] in ("L1", "CA")] == [False, False]


def test_no_key_and_nothing_of_another_clients_set_reaches_a_learner():
    h, _, _ = learner("amn", "learntech")
    others = ["TQ1", "TQ1E", "TQ2"]  # the pool's sets that are not this learner's
    first = c.post("/me/queues/TQ1/start", headers=h)
    p = first.json()["paper"]
    saved = send(h, p, right(p)[:2], to="draft")
    replies = [c.get(u, headers=h) for u in ("/me", "/me/clients", "/me/queues", "/me/queues/TQ1", "/me/queues/TQ2", "/me/soc", "/me/record", "/me/export")]
    clean([first, saved, *replies], KEYS, others, PUB)
    for r in (first, saved, *replies):
        assert not [s for s in SECRETS if s in r.text], r.url
    # Once marked, a practice review shows this set's key and no other set's.
    r = send(h, p, right(p))
    assert "WHY-TQ1M-01" in r.text and not [sid for sid in (*others, "TQ2L", "L1A", "CAP1") if f"WHY-{sid}-" in r.text or f'"{sid}-' in r.text]
    # Nobody else's clients either: the routes read the caller's id and nothing from the request.
    b, _, _ = learner("cloudtech", "metro")
    assert [x["card"]["tenant"] for x in c.get("/me/clients", headers=b).json()["clients"]] == ["cloudtech", "metro"]
    assert c.get("/me/clients", headers={}).status_code == 401 and c.get("/me/queues/TQ1/attempts/1", headers=b).status_code == 404


# ── Fresh sets: a retake is the other set, and only a fresh one offers Indeterminate (docs/range/FRESH_SETS.md) ────────

def test_a_retake_is_served_the_other_set_and_indeterminate_is_offered_only_on_the_fresh_one(monkeypatch):
    fresh = seed("TQ1B", "TTTBF", client="TQ1")
    fresh["key"]["TQ1B-04"] |= {"verdict": "IND", "priority": "P3", "cause": "unsettled"}
    pub, keys = build_queues.split(SEEDS | {"TQ1B": fresh}, ITEMS, {"A": ["TQ1B", "TQ1E", "TQ1M"], "B": SLOTS["B"]})
    assert pub["turns"]["TQ1B"] == ["TQ1B", "TQ1"] and [s for s, x in pub["sets"].items() if x.get("unsettled")] == ["TQ1B"]
    monkeypatch.setattr(queues, "public", lambda: pub)
    monkeypatch.setattr(queues, "keys", lambda: keys)
    h, _, _ = learner("cloudtech")

    def refused(p: dict, qid: str = "TQ1") -> None:
        ref = p["sets"][0]["alerts"][0]["ref"]
        assert p["verdicts"] == list(queues.VERDICTS) and p["causes"] == queues.CAUSES and len(p["causes"]) == 10, qid
        for x in ({"verdict": "IND", "cause": None}, {"verdict": None, "cause": "unsettled"}):
            for to in ("draft", "submit"):
                assert send(h, p, [{"ref": ref, "priority": "P3"} | x], qid, to=to).status_code == 422, (qid, x, to)

    p = start(h)
    assert [s["id"] for s in p["sets"]] == ["TQ1B"] and p["verdicts"] == ["TP", "BTP", "FP", "IND"]
    assert len(p["causes"]) == 11 and p["causes"][-1] == queues.UNSETTLED[1]
    assert send(h, p, right(p, keys)[3:4], to="draft").status_code == 200
    r = send(h, p, right(p, keys))
    assert (r.status_code, r.json()["review"]["score"]) == (200, 100), r.text
    first = c.get("/me/queues/TQ1/attempts/1", headers=h).json()
    refused(p := start(h))  # the retake: the older set, three verdicts
    assert [s["id"] for s in p["sets"]] == ["TQ1"] and send(h, p, right(p, keys)).status_code == 200
    assert c.get("/me/queues/TQ1/attempts/1", headers=h).json() == first and [s["id"] for s in first["review"]["parts"][0]["sets"]] == ["TQ1B"]
    assert [s["id"] for s in c.get("/me/queues/TQ1/attempts/2", headers=h).json()["review"]["parts"][0]["sets"]] == ["TQ1"]
    assert [s["id"] for s in start(h)["sets"]] == ["TQ1B"]  # and in turn again
    # Nothing else offers it: the other practice queue, the capstone and the exam.
    for qid in ("TQ2", "CAP", "L1"):
        refused(start(h, qid), qid)


# ── Pinned once work exists; stored attempts ─────────────────────────────────────────────────────────────────────────

def test_a_learner_keeps_the_client_of_their_first_attempt_whatever_the_pick_says():
    h, _, uid = learner("amn", "learntech")
    store(uid, "TQ1#1", {})  # a sitting started before 23 Dec 2026 and left open: no detail.sets, so it was made on TQ1
    me = c.get("/me", headers=h).json()["clients"]
    assert [(x["name"], x["pinned"]) for x in me] == [(NAMES["TQ1"], True), (NAMES["TQ2L"], False)]
    # It opens on the set it was made on, and is marked against that set.
    got = c.get("/me/queues/TQ1", headers=h).json()
    assert [s["id"] for s in got["paper"]["sets"]] == ["TQ1"] and got["queue"]["title"] == f"Queue 1: {NAMES['TQ1']}"
    rev = send(h, got["paper"], right(got["paper"])).json()["review"]
    assert rev["score"] == 100 and [s["id"] for s in rev["parts"][0]["sets"]] == ["TQ1"]
    assert "sets" not in json.loads(rows(uid)[0][3])  # marking did not rewrite which set it was
    # A second attempt is CloudTech's set again, not the pick's, and says so in its own row.
    assert [s["id"] for s in start(h)["sets"]] == ["TQ1"] and json.loads(rows(uid)[1][3])["sets"] == {"1": ["TQ1"]}


def test_a_corrected_set_is_a_new_id_and_an_old_attempt_still_reads_the_set_it_was_made_on(monkeypatch):
    h, _, uid = learner("amn")
    send(h, p := start(h), right(p, but={"TQ1M-01": ["TP", "P1", "hostile"]}))  # 4 of 5 on TQ1M
    before = c.get("/me/queues/TQ1/attempts/1", headers=h).json()
    h3, _, _ = learner("amn")
    send(h3, p := start(h3), right(p))
    # American Media's set is corrected: TQ1M2 is its current set, and TQ1M stays built.
    seeds = SEEDS | {"TQ1M2": seed("TQ1M2", "TFBTT", client="TQ1M")}
    pub2, keys2 = build_queues.split(seeds, ITEMS, {"A": ["TQ1", "TQ1E", "TQ1M2"], "B": SLOTS["B"]})
    monkeypatch.setattr(queues, "public", lambda: pub2)
    monkeypatch.setattr(queues, "keys", lambda: keys2)
    assert c.get("/me/queues/TQ1/attempts/1", headers=h).json() == before  # the old review is what it was
    assert c.get("/me", headers=h).json()["clients"][0] | {"industry": ""} == {"slot": "A", "name": NAMES["TQ1M"], "tenant": "amn", "industry": "", "queue": "TQ1", "week": 1, "pinned": True}
    assert [s["id"] for s in start(h)["sets"]] == ["TQ1M2"] and json.loads(rows(uid)[1][3])["sets"] == {"1": ["TQ1M2"]}
    assert c.get("/me/soc", headers=h).status_code == 200 and c.get("/me/record", headers=h).status_code == 200
    # The client leaves the pool altogether: a learner who worked it keeps it, on the last set they were served.
    pub3, keys3 = build_queues.split(SEEDS, ITEMS, {"A": ["TQ1", "TQ1E"], "B": SLOTS["B"]})
    monkeypatch.setattr(queues, "public", lambda: pub3)
    monkeypatch.setattr(queues, "keys", lambda: keys3)
    assert c.get("/me", headers=h3).json()["clients"][0]["name"] == NAMES["TQ1M"] and c.get("/me/soc", headers=h3).status_code == 200
    assert [s["id"] for s in start(h3)["sets"]] == ["TQ1M"]


def test_attempts_stored_before_the_change_open_on_their_own_set_and_are_never_marked_again():
    h, _, uid = learner("ess", "learntech")  # the pick says neither CloudTech nor Metropolitan
    # As the local database holds them: a marked TQ1 attempt (no "sets", no "rules", no hostile or cause counts) and a
    # TQ2 sitting left open with a draft.
    answers = {x["ref"]: [x["verdict"], x["priority"], x["cause"]] for x in right({"sets": [{"id": "TQ1"}]}, but={"TQ1-04": ["TP", "P1", "hostile"]})}
    m = {k: v for k, v in queues.mark(ITEMS[0]["parts"][0], ["TQ1"], answers).items() if k not in ("hostile", "cause")} | {"at": 1797935721.86}
    store(uid, "TQ1#1", {"parts": {"1": m}, "draft": {}, "at": m["at"]} | {f: m[f] for f in ("missed", "points", "max", "right", "total")}, score=92.0, passed=0)
    store(uid, "TQ2#1", {"draft": {"answers": {"TQ2-01": ["TP", "P1", "hostile"]}, "note": ""}})
    before = rows(uid)
    # Their two clients are the ones they worked, for good.
    assert [(x["name"], x["pinned"]) for x in c.get("/me", headers=h).json()["clients"]] == [(NAMES["TQ1"], True), (NAMES["TQ2"], True)]
    rev = c.get("/me/queues/TQ1/attempts/1", headers=h).json()["review"]
    assert (rev["score"], rev["passed"], rev["right"], rev["total"], rev["rules"]) == (92, False, 4, 5, 1)  # the stored result, as stored
    assert [x["ref"] for x in rev["parts"][0]["sets"][0]["alerts"]] == [f"TQ1-0{n}" for n in range(1, 6)] and rev["parts"][0]["sets"][0]["alerts"][3]["answer"] == ["TP", "P1", "hostile"]
    got = c.get("/me/queues/TQ2", headers=h).json()
    assert [s["id"] for s in got["paper"]["sets"]] == ["TQ2"] and got["paper"]["draft"]["answers"] == {"TQ2-01": ["TP", "P1", "hostile"]}
    qs = {q["id"]: q for q in c.get("/me/queues", headers=h).json()["queues"]}
    assert (qs["TQ1"]["best_score"], qs["TQ1"]["passed"], qs["TQ1"]["attempts_used"], qs["TQ1"]["title"]) == (92, False, 1, f"Queue 1: {NAMES['TQ1']}")
    for u in ("/me/clients", "/me/soc", "/me/record", "/me/export"):
        assert c.get(u, headers=h).status_code == 200
    assert rows(uid) == before  # reading changed no stored row: nothing re-marked, no set written into an old attempt


@pytest.mark.skipif(not LOCAL_DB.exists(), reason="no local database here")
@built
def test_the_local_databases_stored_attempts_still_open_on_the_set_they_were_made_on(monkeypatch):
    """Read-only (mode=ro): every stored TQ1 and TQ2 attempt without detail.sets reads TQ1 or TQ2, its stored answers
    are references of that set, and its learner is pinned to that set's client."""
    monkeypatch.setattr(queues, "public", lambda: REAL_PUB)
    con = sqlite3.connect(f"file:{LOCAL_DB.as_posix()}?mode=ro", uri=True)
    old = 0
    for (uid,) in con.execute("SELECT DISTINCT user_id FROM results WHERE kind = ?", (queues.KIND,)).fetchall():
        mine, yours = checks._all(con, uid, queues.KIND), orgs.mine(con, uid, REAL_PUB)
        for qid, slot in (("TQ1", "A"), ("TQ2", "B")):
            atts = mine.get(qid, [])
            if not atts:
                assert yours[slot]["pinned"] is False
                continue
            q = queues._yours(REAL_PUB["items"][qid], yours)
            first = queues._sets(q, 1, atts[0])[0]
            assert yours[slot]["pinned"] and yours[slot]["tenant"] == REAL_PUB["sets"][first]["client"]["tenant"] == q["client"]["tenant"]
            for a in atts:
                sid = queues._sets(q, 1, a)
                refs = {x["ref"] for x in REAL_PUB["sets"][sid[0]]["alerts"]}
                d = a["detail"]
                given = set((d.get("draft") or {}).get("answers", {})) | {r for p in d.get("parts", {}).values() for r in p["answers"]}
                assert given <= refs, (uid, qid, a["n"])
                if "sets" not in d:
                    old += 1
                    assert sid == [qid] and (a["score"] is not None or [s["id"] for s in queues.paper(q, a, time.time())["sets"]] == [qid])
    con.close()
    if not old:
        pytest.skip("this database holds no attempt stored before detail.sets, so nothing was proved")


# ── The build ────────────────────────────────────────────────────────────────────────────────────────────────────────

def test_the_build_refuses_a_pool_that_would_not_be_fair():
    with pytest.raises(AssertionError, match="same client"):
        build_queues.split(SEEDS | {"TQ1X": seed("TQ1X", "TTTBF", client="TQ1")}, ITEMS, {"A": ["TQ1", "TQ1X"], "B": ["TQ2"]})
    with pytest.raises(AssertionError, match="3 true positives"):
        build_queues.split(SEEDS, ITEMS, {"A": ["TQ1", "TQ2L"], "B": ["TQ2"]})
    with pytest.raises(AssertionError, match="exactly one item"):
        build_queues.split(SEEDS, [q | {"slot": "A"} for q in ITEMS[:2]] + ITEMS[2:], SLOTS)
    with pytest.raises(AssertionError, match="not in SLOTS"):
        build_queues.split(SEEDS, ITEMS, {"A": SLOTS["A"]})
    # No key and no key sentence in the public file, with the pool in it.
    text = json.dumps(PUB)
    assert PUB["slots"] == {"A": {"cloudtech": "TQ1", "ess": "TQ1E", "amn": "TQ1M"}, "B": {"metro": "TQ2", "learntech": "TQ2L"}}
    assert not [s for s in SECRETS if s in text]


@pytest.mark.skipif(not (REAL_SEEDS / "TQ1.json").exists(), reason="the seed files are not built")
def test_the_build_refuses_a_practice_set_that_is_not_the_shape_of_the_others():
    real = json.loads((REAL_SEEDS / "TQ1.json").read_text(encoding="utf-8"))
    assert build_queues.validate(real) == []

    def broken(change) -> str:
        s = json.loads(json.dumps(real))
        change(s, [k for k in s["key"].values() if k["verdict"] == "TP"])
        return " | ".join(build_queues.validate(s))

    assert "this set has 20 and 3" in broken(lambda s, tps: tps[0].update(verdict="BTP", cause="scanner"))
    assert "is P1 or P2" in broken(lambda s, tps: tps[0].update(priority="P3"))
    assert "never used: scanner" in broken(lambda s, tps: [k.update(cause="user_error") for k in s["key"].values() if k["cause"] == "scanner"])
    assert "one calendar day" in broken(lambda s, tps: s["alerts"][-1]["alert"].update(timestamp=s["alerts"][-1]["alert"]["timestamp"].replace("-11T", "-12T")))


# ── The real pool ────────────────────────────────────────────────────────────────────────────────────────────────────

@built
def test_every_pair_of_the_real_pool_is_two_answerable_queues_with_five_true_positives_and_no_key_sent(monkeypatch):
    monkeypatch.setattr(queues, "public", lambda: REAL_PUB)
    monkeypatch.setattr(queues, "keys", lambda: REAL_KEYS)
    pool = orgs.pool_of(REAL_PUB)
    assert pool["A"] and pool["B"] and not set(pool["A"]) & set(pool["B"])
    in_pool = [s for slot in REAL_PUB["slots"].values() for s in slot.values()]
    for a in pool["A"]:
        for b in pool["B"]:
            h, _, _ = learner(a, b, pool)
            sets = [REAL_PUB["slots"]["A"][a], REAL_PUB["slots"]["B"][b]]
            others = [s for s in in_pool if s not in sets]
            me = c.get("/me", headers=h).json()
            assert [x["tenant"] for x in me["clients"]] == [a, b] and me["drawn"] is (len(in_pool) > 2)
            for qid, sid in zip(("TQ1", "TQ2"), sets):
                first = c.post(f"/me/queues/{qid}/start", headers=h)
                p = first.json()["paper"]
                assert [s["id"] for s in p["sets"]] == [sid] and len(p["sets"][0]["alerts"]) == 20 and all(x["ref"].startswith(sid + "-") for x in p["sets"][0]["alerts"])
                saved = send(h, p, right(p, REAL_KEYS)[:5], qid, to="draft")
                clean([first, saved, *(c.get(u, headers=h) for u in ("/me", "/me/clients", "/me/queues", f"/me/queues/{qid}", "/me/soc"))], REAL_KEYS, others, REAL_PUB)
                r = send(h, p, right(p, REAL_KEYS), qid)
                rev = r.json()["review"]
                assert (rev["score"], rev["right"], rev["total"], rev["passed"], rev["missed"]) == (100, 20, 20, True, []), (a, b, qid)
                assert [s["id"] for s in rev["parts"][0]["sets"]] == [sid] and r.json()["queue"]["title"].endswith(": " + REAL_PUB["sets"][sid]["client"]["name"])
            assert c.get("/me/queues", headers=h).json()["combined"] == {"decisions": 40, "right": 40, "accuracy": 100, "passed": True, "tps": 5, "tps_found": 5}, (a, b)


def set_hash(seed: dict) -> str:
    """A released set as an old review depends on it: the alerts, the key, the client card and the handover."""
    return hashlib.sha256(json.dumps({f: seed.get(f) for f in ("alerts", "key", "client", "handover")}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@pytest.mark.skipif(not PICKS.exists(), reason="the pick is frozen when the pool is switched on")
@built
def test_no_learners_pick_has_moved():
    """Editing the pool, its order or the salt would move learners who have no attempt yet. If this fails, undo that."""
    frozen = json.loads(PICKS.read_text(encoding="utf-8"))
    pool = orgs.pool_of(REAL_PUB)
    assert pool == frozen["pool"]
    assert [list(orgs.pick(uid, pool)) for uid in range(1, len(frozen["picks"]) + 1)] == frozen["picks"] and len(frozen["picks"]) == 600


@pytest.mark.skipif(not HASHES.exists(), reason="the sets are frozen when the pool is switched on")
def test_a_released_set_is_never_removed_or_edited_in_place():
    """A learner's old review reads the set live, so a released set must stay byte for byte what it was marked
    against. A correction is a new set id (build_queues.SLOTS); then run `python tests/test_orgs.py freeze`."""
    frozen = json.loads(HASHES.read_text(encoding="utf-8"))
    assert set(frozen) <= set(build_queues.SETS) and set(frozen) >= {"TQ1", "TQ2", "L1A", "L1B", "CAP1", "CAP2", "CAP3"}
    assert {s: set_hash(json.loads((REAL_SEEDS / f"{s}.json").read_text(encoding="utf-8"))) for s in frozen} == frozen
    assert set(build_queues.SETS) == set(frozen), "a set is built and not frozen: python tests/test_orgs.py freeze"


# ── Stage 2: every task with a client under the learner's own client's names (ORG_PLAN.md F9 to F13, "Stage 2 as built") ───────────
#
# These read the real built chapters, keys and pool, and the term files in _seed/soc/orgs/.

import base64  # noqa: E402
import re  # noqa: E402

import build_soc  # noqa: E402
import conftest  # noqa: E402
from app import core, programme, soc, tutor  # noqa: E402
from test_api import admin_account  # noqa: E402

CFG = orgs._file("clients") or {"slots": {}, "clients": {}}
CLIENT = {label: v["name"] for label, v in CFG["clients"].items()}
VARIANTS = [(cid, o) for cid, m in orgs.maps().items() for o in orgs.variants(m, CFG["slots"])]
REAL_POOL = orgs.pool_of(REAL_PUB)
AMN, CT, ESSG = "american-media-networks-corp", "cloudtech-solutions-enterprise", "enterprise-shared-services-group"
MRU, LT = "metropolitan-research-university", "learntech-educational-solutions"
WEB_SOURCES = build_queues.ROOT.parent / "web" / "src" / "lib" / "desk-sources.json"
stage2 = pytest.mark.skipif(not VARIANTS or not REAL_PUB.get("slots") or not set(orgs.maps()) <= set(conftest.REAL[1]()["chapters"]),
                            reason="needs the term files, the built chapters and the built pool (python scripts/build_soc.py)")
PADDING = "This is my own note for the next analyst, in my own words, so that nobody has to ask me what I meant by it."


@pytest.fixture
def renamed(monkeypatch):
    """The real chapters, keys and pool in place of the samples."""
    monkeypatch.setattr(soc, "keys", conftest.REAL[0])
    monkeypatch.setattr(soc, "content", conftest.REAL[1])
    monkeypatch.setattr(queues, "public", lambda: REAL_PUB)
    monkeypatch.setattr(queues, "keys", lambda: REAL_KEYS)


def named(label: str) -> str:
    """A label's clients as a screen names them: "A and B" for a task worked across both."""
    return " and ".join(CLIENT[x] for x in label.split("|"))


def said(payload) -> str:
    """Every string of a payload, joined by line breaks, and what each encoded command in it decodes to: the name of a
    server inside Base64 is met by whoever decodes it."""
    text = "\n".join(soc._strings(payload))
    coded = re.findall(r"-enc ([A-Za-z0-9+/]{40,}={0,2})", text)
    return "\n".join([text, *(base64.b64decode(b[:len(b) // 4 * 4]).decode("utf-16le", "ignore") for b in coded)])


def left(cid: str, payload, label: str = "") -> list[str]:
    """What a payload still says of the chapter's own client: the build's own patterns (build_soc.org_left), on every
    string value at any depth. The patterns are made once and run once over the strings joined by line breaks, which no
    pattern can match across: made again for every string, they were nearly all of this file's 20 minutes."""
    text = said(payload)
    return [x.group(0) for pat in build_soc.org_left(orgs.maps()[cid], CFG, label) for x in re.finditer(pat, text, re.I)]


def others(label: str, payload) -> list[str]:
    """What a payload says of any client of the pool that is not `label`."""
    text = said(payload)
    return [x.group(0) for o, v in [*CFG["clients"].items(), ("", {"native_patterns": CFG["strangers"]})] if o not in label.split("|")
            for pat in v["native_patterns"] for x in re.finditer(pat, text, re.I)]


def key_for(cid: str, label: str) -> dict:
    """The chapter's key under one client's names, made here from the term file and not read from the server."""
    ps = orgs.pairs(cid, label)
    return orgs.walk(soc.keys()[cid], orgs.swapper(ps)) if ps else soc.keys()[cid]


def answer(key: dict, form: str = "lower"):
    """A right answer to one step, from its key. A fill field in lower or upper case, or `spaced` ("bud app 07" for
    BUD-APP-07) where the key accepts that. A written answer is our own sentence holding one phrase of every
    must-group: the model answer itself would be refused as copied."""
    kind = key["kind"]
    if kind == "fill":
        out = []
        for f in key["fields"]:
            a = f["ans"].upper() if form == "upper" else f["ans"].lower()
            out.append(a.replace("-", " ") if form == "spaced" and a.replace("-", " ") in [x.lower() for x in f["accept"]] else a)
        return out
    if kind == "write":
        text = "My finding: " + "; ".join(g[0] for g in key["must"]) + ". "
        while len(text.split()) < key["min_words"]:
            text += PADDING + " "
        return text
    return key["model"] if kind == "query" else key["ans"]


def work(h: dict, cid: str, ks: dict, form: str = "lower", upto: int | None = None) -> list:
    """Answers the task's steps in order from `ks`, replies to the Inbox message when it arrives and, when every step
    is answered, submits. Every reply, in order."""
    out = []
    for n in sorted(int(n) for n in ks if n != soc.MSG)[:upto]:
        r = c.post(f"/me/soc/{cid}/step/{n}", json={"answer": answer(ks[str(n)], form)}, headers=h)
        assert r.status_code == 200, (cid, n, r.text)
        out.append(r)
        if r.json()["message"]["state"] == "waiting":
            out.append(c.post(f"/me/soc/{cid}/message", json={"pick": ks[soc.MSG]["ans"]}, headers=h))
    if upto is None:
        out.append(c.post(f"/me/soc/{cid}/submit", headers=h))
    assert all(r.status_code == 200 for r in out), [(str(r.url), r.text) for r in out if r.status_code != 200]
    return out


def old_row(uid: int, key: str, score: float, detail: dict, kind: str = "soc_step") -> None:
    """A row as it was stored before the task followed the learner's client."""
    con = raw()
    con.execute("INSERT INTO results (user_id, kind, key, passed, score, detail, created_at) VALUES (?, ?, ?, 1, ?, ?, ?)",
                (uid, kind, key, score, json.dumps(detail), 1_700_000_000.0))
    con.commit()
    con.close()


@stage2
def test_the_build_proves_every_term_file_and_refuses_one_that_no_longer_covers_its_chapter():
    """F9 to F11 on the source chapters, by the function the build runs (build_soc.org_errors): for every renamed
    chapter and every other client of its slot the renamed chapter reads back exactly, no name of the chapter's own
    client is left, no help text gives an answer away, and the renamed key marks its own answers right (every fill
    answer and each accepted form, in lower and upper case too; every model answer and model search)."""
    # Every task has a term file but T4.2, which names no client. 13 tasks at slot A (two other clients), 9 at slot B
    # (one other) and T14.1 and T14.2 across both (five other pairs each).
    assert set(conftest.REAL[1]()["chapters"]) - {cid for cid, _ in VARIANTS} == {"V0-C08"} and len(VARIANTS) == 13 * 2 + 9 + 2 * 5
    for cid in orgs.maps():
        assert build_soc.org_errors(cid, build_soc.load(cid)) == [], cid
    ch, m = build_soc.load("V1-C12"), orgs.maps()["V1-C12"]

    def broken(change) -> str:
        terms = json.loads(json.dumps(m["terms"]))
        change(terms)
        return " | ".join(build_soc.org_errors("V1-C12", ch, m | {"terms": terms}))

    assert "'ESS-APP-07' still names the chapter's own client" in broken(lambda t: t.pop("ESS-APP-07"))  # a host with no term
    assert "'essapp07' still names the chapter's own client" in broken(lambda t: t.pop("essapp07"))  # the glued form a key accepts
    two = broken(lambda t: t.update({"ESS-FS-03": t["ESS-FS-02"]}))  # two hosts given one name
    assert "does not read back" in two and "step 7: the renamed key does not mark the model answer right" in two
    assert "a term has no form for this client" in broken(lambda t: t["ESS host"].pop(AMN))
    assert "does not read back" in broken(lambda t: t["ESS host"].update({CT: "index"}))  # a new form that is already a word of the chapter
    assert "needs a role" in " ".join(build_soc.org_errors("V1-C12", ch, m | {"native": "nobody"}))
    assert build_soc.org_errors("V0-C08", build_soc.load("V0-C08")) == []  # no term file: the same for everyone


@stage2
@pytest.mark.parametrize("cid,label", VARIANTS)
def test_the_copy_a_learner_is_served_changes_the_terms_and_nothing_else(renamed, cid, label):
    """F9 and F10 on what the server serves (the built seed, renamed by orgs._copy): mapped back it is the canonical
    chapter and key; outside the term list not one character differs; no name of the chapter's own client and none of
    any third client is in it; and the canonical objects are not touched."""
    ps = orgs.pairs(cid, label)
    canon = {"chapter": soc.content()["chapters"][cid], "key": soc.keys()[cid]}
    before = json.dumps(canon, ensure_ascii=False)
    ch, ks = orgs._copy(cid, label)
    assert orgs._copy(cid, label)[0] is ch and ch is not canon["chapter"]  # made once, kept
    got = json.loads(json.dumps({"chapter": ch, "key": ks}))
    keyed = [(b.pop("t0"), b0["title"], b["title"]) for s, s0 in zip(got["chapter"]["lab"]["steps"], canon["chapter"]["lab"]["steps"])
             for b, b0 in zip(s.get("data", []), s0.get("data", [])) if "t0" in b]
    assert all(t0 == orgs.title_key(was) and was != now for t0, was, now in keyed)  # `t0` stands for the title it replaced, and is not that title
    assert orgs.walk(got, orgs.swapper({v: k for k, v in ps.items()})) == canon
    src, tgt = orgs.term_rx(ps), orgs.term_rx(ps.values())
    pairs = list(zip(soc._strings(canon), soc._strings(got), strict=True))
    assert all(src.sub("\0", a) == tgt.sub("\0", b) for a, b in pairs)
    assert sum(a != b for a, b in pairs) > 5  # and it did rename something
    assert not left(cid, {"chapter": ch, "key": ks}, label) and not others(label, {"chapter": ch, "key": ks})
    assert json.dumps(canon, ensure_ascii=False) == before
    native = orgs.maps()[cid]["native"]
    assert orgs._copy(cid, native) == (canon["chapter"], canon["key"]) and orgs._copy(cid, native)[0] is canon["chapter"]
    assert orgs._copy(cid, "no-such-client")[0] is canon["chapter"] and orgs._copy("V0-C08", label)[0] is soc.content()["chapters"]["V0-C08"]


@stage2
@pytest.mark.skipif(not WEB_SOURCES.exists(), reason="the web app is not beside the backend here")
def test_every_evidence_block_of_a_renamed_task_still_finds_its_desk_tool(renamed):
    """The web files a block under a tool by the chapter's own title (web/src/lib/desk-sources.json, toolOf). A
    renamed title is not in that file, so the block carries `t0`, the key of the title it replaced: looked up as
    lib/desk-tools.ts does it, every block of every renamed copy has a tool and none falls into Other evidence."""
    sources = json.loads(WEB_SOURCES.read_text(encoding="utf-8"))
    for cid, label in VARIANTS:
        by_key = {orgs.title_key(t): tool for t, tool in sources[cid].items()}
        assert len(by_key) == len(sources[cid]), cid  # no two titles of a chapter share a key
        for s in orgs._copy(cid, label)[0]["lab"]["steps"]:
            for b in s.get("data", []):
                title = f"Alert {b['alert']['id']}" if b["type"] == "alert" else b.get("title")
                assert title is None or sources[cid].get(title) or by_key.get(b.get("t0")), (cid, label, s["n"], title)


# The walks, one case for each pair so that they can run side by side: three pairs cover every other client of every task,
# and T14.1 and T14.2 have a copy for every pair, so the other three pairs work it too. (enterprise, education, how answers are
# typed, the roles worked)
WALKS = [(AMN, MRU, "spaced", ("A", "B", "AB")), (CT, MRU, "lower", ("A", "B", "AB")), (ESSG, LT, "upper", ("A", "B", "AB")),
         (AMN, LT, "upper", ("AB",)), (CT, LT, "spaced", ("AB",)), (ESSG, MRU, "lower", ("AB",))]
PAIRS = [(a, b) for a in REAL_POOL["A"] for b in REAL_POOL["B"]]


def walked(a: str, b: str, roles: tuple) -> dict[str, str]:
    """chapter -> the label it is shown under, for the tasks one walk works."""
    return {cid: {"A": a, "B": b, "AB": f"{a}|{b}"}[m["role"]] for cid, m in orgs.maps().items() if m["role"] in roles}


@stage2
def test_the_walks_below_cover_every_variant_and_every_pair():
    assert {x for a, b, _, roles in WALKS for x in walked(a, b, roles).items()} >= set(VARIANTS)
    assert {(a, b) for a, b, *_ in WALKS} == set(PAIRS)


@stage2
@pytest.mark.parametrize("a,b,form,roles", WALKS)
def test_learners_of_other_clients_work_every_renamed_task_to_full_marks_under_their_own_names(renamed, a, b, form, roles):
    """F12, for every variant and the native cases: learners whose pairs cover every other client of
    every task. Each answers every step from the key renamed for their client (fill answers in lower case,
    spaced, or upper case), replies to the Inbox message and submits: full marks. Nothing they are sent for that task
    names the chapter's own client or a third one, before or after marking: the chapter, each step's result and model
    answer, the Inbox, the task list, the record, the score table, the certificates' list, the CV and the export. An
    admin is told which client the learner was shown. A learner whose client is the chapter's own gets the chapter
    exactly as it was before any of this."""
    admin, _ = admin_account()
    done = set()
    h, _, uid = learner(a, b, REAL_POOL)
    for cid, label in walked(a, b, roles).items():
        m = orgs.maps()[cid]
        is_renamed, canon = label != m["native"], soc.content()["chapters"][cid]
        first = c.get(f"/me/soc/{cid}", headers=h).json()
        assert first["yours"] == m["role"] and first["results"] == {} and first["chapter"]["tenant"] == named(label)
        # No key in what is sent before an answer: not a step's, not a fill field's, not the best reply's.
        # ("why" proves nothing as a field name: a step's public help has one.)
        assert not {k for k, _ in leaves(first)} & {"ans", "model", "must", "accept", "reasons", "reveal"}
        if not is_renamed:
            assert first["chapter"]["lab"] == json.loads(json.dumps(canon["lab"]))
            assert orgs.chapter(cid, {"_org": {cid: label}}) is canon and orgs.keys(cid, {"_org": {cid: label}}) is soc.keys()[cid]
            assert left(cid, first)  # the chapter's own names, untouched
        replies = work(h, cid, key_for(cid, label), form)
        lab = replies[-1].json()["lab"]
        assert lab["passed"] and lab["score"] == lab["max"] == 110, (cid, label, lab)
        after = c.get(f"/me/soc/{cid}", headers=h).json()
        assert len(after["results"]) == lab["steps"] and all("reveal" in x for x in after["results"].values())
        core._hits.clear()  # this walk exports once per task, and /me/export allows ten an hour
        row = lambda path, field="chapters": next(x for x in c.get(path, headers=h).json()[field] if x.get("id", x.get("chapter")) == cid)  # noqa: E731
        rec, cv, export = row("/me/record"), row("/me/cv", "labs"), c.get("/me/export", headers=h).json()
        inbox = [x for x in c.get("/me/inbox", headers=h).json()["messages"] if x["chapter"] == cid]
        certs = [q for x in c.get("/me/certificates", headers=h).json()["certificates"] for q in x["requirements"] if q["chapter"] == cid]
        shown = next(x for x in c.get(f"/admin/users/{uid}", headers=admin).json()["chapters"] if x["id"] == cid)
        assert rec["tenant"] == cv["tenant"] == row("/me/soc")["tenant"] == shown["tenant"] == named(label)
        assert rec["yours"] == row("/me/soc")["yours"] == m["role"] and len(inbox) == 1 and len(certs) == 1 and len(rec["items"]) > 3
        assert shown["shown_as"] == rec["shown_as"] == (named(label) if is_renamed else None)
        if is_renamed:
            sent = [first, after, rec, cv, inbox, certs, row("/me/soc"), export["answers"][cid],
                    next(x for x in export["chapters"] if x["id"] == cid), *[r.json() for r in replies]]
            assert not left(cid, sent, label) and not others(label, sent), (cid, label, left(cid, sent, label)[:5], others(label, sent)[:5])
            assert json.dumps(sent).count(named(label)) >= 4
            done.add((cid, label))
    # A task with no term file names no client, and is the same for everyone.
    r = programme.rows(raw(), uid)
    assert set(r["_org"]) == set(orgs.maps()) and orgs.chapter("V0-C08", r) is soc.content()["chapters"]["V0-C08"]
    assert c.get("/me/soc/V0-C08", headers=h).json()["yours"] is None
    assert done == set(walked(a, b, roles).items()) & set(VARIANTS)


@stage2
@pytest.mark.parametrize("a,b", PAIRS)
def test_every_client_a_learner_meets_in_the_weeks_is_one_of_their_own_two(renamed, a, b):
    """The owner's rule (24 Dec 2026): two organisations to one learner. For every pair, the task list, the record and
    every chapter as sent name no client but the learner's own two."""
    h, _, _ = learner(a, b, REAL_POOL)
    rows_ = c.get("/me/soc", headers=h).json()["chapters"]
    assert {n for x in rows_ if x["tenant"] for n in x["tenant"].split(" and ")} == {CLIENT[a], CLIENT[b]}
    sent = [rows_, c.get("/me/record", headers=h).json()["chapters"], *[c.get(f"/me/soc/{x['id']}", headers=h).json() for x in rows_]]
    assert not others(f"{a}|{b}", sent), (a, b, others(f"{a}|{b}", sent)[:8])


@stage2
def test_work_stored_before_a_task_followed_the_client_is_read_in_the_names_it_has_now(renamed):
    """Steps 1 to 8 of T13.1 were answered under the chapter's own names. The task is shown at the learner's client all
    the same, their marks stand, the stored answer is read in the new name, and step 9 is marked against that name."""
    h, _, uid = learner(AMN, MRU, REAL_POOL)
    cid, ks = "V1-C12", soc.keys()["V1-C12"]
    for n in range(1, 9):
        old_row(uid, f"{cid}-{n}", ks[str(n)]["pts"], {"answer": "seen on ESS-APP-07"})
    got = c.get(f"/me/soc/{cid}", headers=h).json()
    assert got["yours"] == "A" and got["chapter"]["tenant"] == CLIENT[AMN] and not left(cid, got)
    assert all(got["results"][str(n)]["score"] == ks[str(n)]["pts"] and got["results"][str(n)]["detail"]["answer"] == "seen on BUD-APP-07" for n in range(1, 9))
    assert c.post(f"/me/soc/{cid}/message", json={"pick": ks[soc.MSG]["ans"]}, headers=h).status_code == 200
    r = c.post(f"/me/soc/{cid}/step/9", json={"answer": ["BUD-APP-07", "2026-08-02"]}, headers=h).json()["result"]
    assert r["passed"] and r["reveal"]["ans"][0] == "BUD-APP-07"
    # The names an older version of the chapter used (`was`) go the same way, for its own client's learner too.
    was = {"was": {"OLD-APP-07": "ESS-APP-07"}}
    with pytest.MonkeyPatch.context() as p:
        p.setattr(orgs, "_file", lambda name, real=orgs._file: real(name) | (was if name == cid else {}))
        assert [orgs.mend(cid, x, {"answer": "old-app-07"})["answer"] for x in (ESSG, AMN)] == ["ess-app-07", "bud-app-07"]


@stage2
def test_an_answer_given_under_todays_names_is_read_back_as_it_was_typed(renamed):
    """`was` must not match inside a name of today: JUMP-02 (old) is the tail of WAW-JUMP-02 (now)."""
    for cid, m in orgs.maps().items():
        for label in (m["native"], *orgs.variants(m, CFG["slots"])):
            sent = {"key": orgs._copy(cid, label)[1], "lab": orgs._copy(cid, label)[0]["lab"]}
            assert orgs.mend(cid, label, sent) == sent, (cid, label)
            # No old name may come back as another client's host: BKP-02 was once read as BER-BKP-02 to every learner.
            for old in m.get("was", {}):
                got = orgs.mend(cid, label, {"a": old})
                assert not others(label, got), (cid, label, old, got)
    pair = f"{ESSG}|{LT}"
    assert orgs.mend("V1-C15", pair, {"a": "Client A fin-ws-0390, Client B, BKP-03"})["a"] == "ESSG prg-fin-0390, LearnTech, PRG-BKP-03"
    assert orgs.mend("V1-C14", pair, {"a": "JUMP-02 and IST-JUMP-02"})["a"] == "IST-JUMP-02 and IST-JUMP-02"


@stage2
def test_the_checks_the_exams_and_the_glossary_name_no_organisation_at_all():
    """They are the same paper for every learner, so any client's name there is somebody else's."""
    for f in ("soc_checks", "soc_check_keys", "soc_glossary"):
        found = others("", json.loads((build_queues.ROOT / "_seed" / f"{f}.json").read_text(encoding="utf-8")))
        assert not found, (f, found[:5])


@stage2
def test_a_task_worked_across_both_clients_is_named_for_the_learners_own_two(monkeypatch):
    """The role "AB": each term serves one slot, and the terms of a slot whose client is the chapter's own stay."""
    m = {"role": "AB", "native": f"{CT}|{MRU}", "terms": {"CloudTech": {ESSG: "ESSG", AMN: "American Media"}, "Metropolitan": {LT: "LearnTech"}}}
    monkeypatch.setattr(orgs, "_file", lambda name, real=orgs._file: m if name == "V1-C99" else real(name))
    assert orgs.variants(m, CFG["slots"]) == [f"{a}|{b}" for a in (CT, ESSG, AMN) for b in (MRU, LT)][1:]
    assert orgs.pairs("V1-C99", f"{CT}|{MRU}") is None and orgs.pairs("V1-C99", f"{CT}|{LT}") == {"Metropolitan": "LearnTech"}
    assert orgs.pairs("V1-C99", f"{AMN}|{LT}") == {"CloudTech": "American Media", "Metropolitan": "LearnTech"}
    r = {"_org": {"V1-C99": f"{ESSG}|{LT}"}}
    assert orgs.shown_as("V1-C99", r) == f"{CLIENT[ESSG]} and {CLIENT[LT]}" and orgs.yours("V1-C99", r) == "AB"
    assert not re.search(build_soc.org_left(m, CFG, f"{CT}|{LT}")[0], "CloudTech") and re.search(build_soc.org_left(m, CFG, f"{CT}|{LT}")[0], "Metropolitan")


def c_admin() -> dict:
    return admin_account()[0]


@stage2
def test_a_typed_search_a_written_answer_and_the_mentor_all_use_the_learners_own_copy(renamed, monkeypatch):
    """The readers a walk with the model switched off does not reach. The search a learner types runs over the table
    they were shown; a written answer goes to the marking model with the renamed question and rubric; the mentor is
    given the task under the learner's names, and its reply is checked against the key under those names too."""
    h, _, _ = learner(AMN, MRU, REAL_POOL)
    cid, ks, canon = "V1-C12", key_for("V1-C12", AMN), soc.keys()["V1-C12"]
    run = lambda q: c.post(f"/me/soc/{cid}/step/7/run", json={"q": q}, headers=h).json()["rows"]  # noqa: E731
    assert "BUD-FS-02" in ks["7"]["model"] and run(ks["7"]["model"]) == ks["7"]["ans"] == canon["7"]["ans"]
    assert run(canon["7"]["model"]) == []  # no row of their table names the chapter's own host
    work(h, cid, ks, upto=8)

    seen, say = [], ["The silent one is BUD-APP-07."]

    def model(messages, **opts):
        seen.append(messages)
        return say[0], {}

    monkeypatch.setattr(tutor, "complete", model)
    monkeypatch.setattr(settings, "groq_api_key", "gsk_test")
    ask = lambda: c.post("/me/tutor/ask", json={"chapter": cid, "step": 9, "question": "Which host has gone quiet?"}, headers=h).json()  # noqa: E731
    assert ask()["answer"] == tutor.WITHHELD  # the learner's own answer, stated outright
    assert "BUD-APP-07" in json.dumps(seen[0]) and "American Media" in json.dumps(seen[0]) and not left(cid, seen[0])
    say[0] = "ESS-APP-07 is a host name from another example."  # not this learner's answer: nothing to withhold
    assert ask()["answer"] == say[0]

    assert c.post(f"/me/soc/{cid}/step/9", json={"answer": answer(ks["9"], "spaced")}, headers=h).json()["result"]["passed"]
    seen.clear()
    say[0] = json.dumps({"lines": [{"n": i, "met": True, "note": "Stated."} for i in range(1, len(ks["10"]["must"]) + 3)]})
    r = c.post(f"/me/soc/{cid}/step/10", json={"answer": answer(ks["10"])}, headers=h)
    assert r.status_code == 200 and r.json()["result"]["passed"] and r.json()["result"]["detail"]["marked_by"] == "ai", r.text
    sent = json.loads(seen[0][1]["content"])
    assert sent["rubric"][0] == {"n": 1, "type": "fact", "terms": ["bud-app-07"]} and not left(cid, sent)
    assert r.json()["result"]["reveal"]["model"].startswith("BUD-APP-07") and not left(cid, r.json())


if __name__ == "__main__" and sys.argv[1:] == ["freeze"]:
    FIXTURES.mkdir(exist_ok=True)
    was = json.loads(HASHES.read_text(encoding="utf-8")) if HASHES.exists() else {}
    now = {s: set_hash(json.loads((REAL_SEEDS / f"{s}.json").read_text(encoding="utf-8"))) for s in build_queues.SETS} | was  # what is frozen wins
    HASHES.write_text(json.dumps(now, indent=1) + "\n", encoding="utf-8")
    print(f"queue_sets.json: {len(now)} sets, {len(now) - len(was)} added")
    if not PICKS.exists():
        pool = orgs.pool_of(REAL_PUB)
        PICKS.write_text(json.dumps({"pool": pool, "picks": [list(orgs.pick(uid, pool)) for uid in range(1, 601)]}) + "\n", encoding="utf-8")
        print(f"org_picks.json: ids 1 to 600 on {len(pool['A'])} by {len(pool['B'])}")
