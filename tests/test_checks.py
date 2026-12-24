"""The knowledge checks and the tier exams (app/checks.py, scripts/build_checks.py, docs/desk-parity/KC_EXAM.md).

The API tests run in test_api.py's world (a temp database, two sample chapters: V0-C98 is SOC 100 week 1) on a sample
check and a sample exam; the content tests read the sixteen real files. Run: python -m pytest tests/test_checks.py -q
"""
import json

import pytest

from test_api import account, c, pass_lab, raw, settings  # noqa: I001  (sets the temp database before the app loads)

import build_checks
from app import checks
from conftest import REAL

KC = {"id": "KC-01", "kind": "check", "week": 1, "title": "Week 1 knowledge check", "questions": [
    {"id": "q1", "kind": "single", "q": "One?", "opt": ["a1", "b1", "c1", "d1"], "ans": [2], "why": "WHY-ONE", "ref": ["V0-C98", "Cold open"]},
    {"id": "q2", "kind": "multi", "pick": 2, "q": "Two?", "opt": ["a2", "b2", "c2", "d2"], "ans": [1, 3], "why": "WHY-TWO", "ref": ["V0-C98", "Cold open"]},
    {"id": "q3", "kind": "single", "q": "Three?", "opt": ["a3", "b3", "c3"], "ans": [0], "why": "WHY-THREE", "ref": ["V0-C98", "Cold open"],
     "show": {"type": "log", "lines": ["a line"]}}]}
EXAM = KC | {"id": "SOC100", "kind": "exam", "week": None, "tier": "soc100", "title": "SOC 100 exam", "minutes": 1}
RIGHT = {"q1": ["c1"], "q2": ["b2", "d2"], "q3": ["a3"]}
PAPER_KEYS = {"id", "kind", "pick", "q", "show", "opt"}


@pytest.fixture(autouse=True)
def sample(monkeypatch):
    built = [build_checks.split(json.loads(json.dumps(x))) for x in (KC, EXAM)]
    monkeypatch.setattr(checks, "public", lambda: {"order": ["KC-01", "SOC100"], "items": {p["id"]: p for p, _ in built}})
    monkeypatch.setattr(checks, "keys", lambda: {p["id"]: k for p, k in built})
    monkeypatch.setattr(settings, "unlock_all_tasks", True)


def start(h: dict, cid: str = "KC-01") -> dict:
    r = c.post(f"/me/checks/{cid}/start", headers=h)
    assert r.status_code == 200, r.text
    return r.json()["paper"]


def sheet(paper: dict, want: dict) -> list[dict]:
    """The answers to send: for each question, the shown positions of the option texts wanted."""
    return [{"q": q["id"], "picks": [q["opt"].index(t) for t in want[q["id"]]]} for q in paper["questions"] if q["id"] in want]


def submit(h: dict, paper: dict, want: dict, cid: str = "KC-01"):
    return c.post(f"/me/checks/{cid}/submit", json={"attempt": paper["attempt"], "answers": sheet(paper, want)}, headers=h)


# ── The real content ─────────────────────────────────────────────────────────────────────────────────────────────────

def test_all_sixteen_real_files_are_valid_and_no_key_is_in_a_paper():
    content = REAL[1]()
    names = [f"KC-{w:02d}" for w in range(1, 15)] + ["SOC100", "SOC101"]
    whys = []
    for name in names:
        src = json.loads((build_checks.SEED / "soc" / ("exams" if name in build_checks.EXAMS else "checks") / f"{name}.json").read_text(encoding="utf-8"))
        assert build_checks.validate(src, name, content) == [], name
        pub, keys = build_checks.split(src)
        assert all(set(q) == PAPER_KEYS for q in pub["questions"]) and set(keys) == {q["id"] for q in pub["questions"]}
        # What a learner is actually sent for attempt 1: built from the public part only.
        paper = checks.paper(7, pub, {"n": 1, "started_at": 0.0}, 0.0)
        text = json.dumps(paper)
        assert all(set(q) == PAPER_KEYS for q in paper["questions"]) and '"ans"' not in text and '"why"' not in text and '"ref"' not in text
        whys += [(k["why"], text) for k in keys.values()]
    assert all(why not in text for why, text in whys) and len(whys) == 171
    # The built files the API reads are these sources, split.
    built = json.loads((build_checks.SEED / "soc_checks.json").read_text(encoding="utf-8"))
    assert built["order"] == names and sum(len(i["questions"]) for i in built["items"].values()) == 171


def test_a_question_with_the_wrong_number_of_right_options_is_refused():
    content = REAL[1]()
    src = json.loads((build_checks.SEED / "soc" / "checks" / "KC-01.json").read_text(encoding="utf-8"))

    def broken(change) -> str:
        x = json.loads(json.dumps(src))
        change(x["questions"])
        return " ".join(build_checks.validate(x, "KC-01", content))

    multi = next(i for i, q in enumerate(src["questions"]) if q["kind"] == "multi")
    single = next(i for i, q in enumerate(src["questions"]) if q["kind"] == "single")
    assert "exactly that many right options" in broken(lambda qs: qs[multi].update(ans=[0]))
    assert "exactly one right option" in broken(lambda qs: qs[single].update(ans=[0, 1]))
    assert "all of the above" in broken(lambda qs: qs[single]["opt"].__setitem__(3, "All of the above"))
    assert "not the exact heading" in broken(lambda qs: qs[single].update(ref=["V0-C01", "Nowhere"]))
    assert ".ref" in broken(lambda qs: qs[single].update(ref=["V1-C15", "Concepts"]))  # another week's chapter
    assert "no em dashes" in broken(lambda qs: qs[single].update(why=qs[single]["why"] + " — and more"))
    assert "6 to 9" in broken(lambda qs: qs.clear())


def test_the_shuffle_is_the_same_for_one_attempt_and_differs_between_attempts_and_learners():
    exam = json.loads((build_checks.SEED / "soc_checks.json").read_text(encoding="utf-8"))["items"]["SOC101"]
    order = lambda uid, n: [(q["id"], checks._order(uid, "SOC101", n, q)) for q in checks._questions(uid, exam, n)]  # noqa: E731
    assert order(7, 1) == order(7, 1) and order(7, 1) != order(7, 2) and order(7, 1) != order(8, 1)
    assert sorted(q for q, _ in order(7, 1)) == sorted(q["id"] for q in exam["questions"])
    assert all(sorted(o) == list(range(len(o))) for _, o in order(7, 2))


# ── The API ──────────────────────────────────────────────────────────────────────────────────────────────────────────

def test_a_paper_never_carries_a_key_and_a_reload_is_the_same_paper():
    h, _ = account()
    before = c.get("/me/checks", headers=h)
    assert [x["id"] for x in before.json()["checks"]] == ["KC-01"] and [x["id"] for x in before.json()["exams"]] == ["SOC100"]
    one = before.json()["checks"][0]
    assert one["open"] and one["best_score"] is None and one["passed"] is None and one["attempts_left"] is None and one["live"] is None
    first = c.post("/me/checks/KC-01/start", headers=h)
    paper = first.json()["paper"]
    assert paper["attempt"] == 1 and paper["ends_at"] is None and all(set(q) == PAPER_KEYS for q in paper["questions"])
    assert {q["id"]: sorted(q["opt"]) for q in paper["questions"]} == {q["id"]: sorted(q["opt"]) for q in KC["questions"]}
    # Starting again, and reading the check, give the sitting in progress: the same paper, question for question.
    again = c.post("/me/checks/KC-01/start", headers=h).json()
    got = c.get("/me/checks/KC-01", headers=h)
    assert again["paper"]["questions"] == paper["questions"] == got.json()["paper"]["questions"] and got.json()["check"]["live"]["attempt"] == 1
    soc_list = c.get("/me/soc", headers=h)
    assert soc_list.json()["checks"][0]["live"]["attempt"] == 1 and "chapters" in soc_list.json()
    for r in (before, first, got, soc_list, c.get("/me/record", headers=h), c.get("/me/export", headers=h)):
        for secret in ("WHY-", '"ans"', '"correct"', '"ref"'):
            assert secret not in r.text, (secret, r.url)
    # The review does not exist until the attempt is marked.
    r = c.get("/me/checks/KC-01/attempts/1", headers=h)
    assert r.status_code == 409 and r.json()["detail"] == "Submit this attempt first."
    assert c.get("/me/checks/KC-99", headers=h).status_code == 404 and c.get("/me/checks", headers={}).status_code == 401


def test_marking_single_and_multi_select_and_the_best_score_is_kept():
    h, _ = account()
    r = submit(h, start(h), RIGHT)
    assert r.status_code == 200, r.text
    rev, chk = r.json()["review"], r.json()["check"]
    assert (rev["score"], rev["right"], rev["total"], rev["passed"]) == (100, 3, 3, True) and all(q["right"] for q in rev["questions"])
    q2 = next(q for q in rev["questions"] if q["id"] == "q2")
    # Shown in the attempt's own order, with the right options, the reason and where it is taught.
    assert sorted(q2["opt"][i] for i in q2["correct"]) == ["b2", "d2"] and q2["picked"] == q2["correct"] and q2["why"] == "WHY-TWO"
    assert q2["ref"] == {"chapter": "V0-C98", "task_id": "T1.1", "title": "t", "sec": "Cold open"}
    assert (chk["best_score"], chk["passed"], chk["attempts_used"], chk["live"]) == (100, True, 1, None)
    # A sealed attempt takes nothing more.
    assert c.post("/me/checks/KC-01/submit", json={"attempt": 1, "answers": []}, headers=h).status_code == 409
    # Attempt 2: one of the two right ticks, a right tick plus a wrong one, a wrong single, a question left out.
    for want, right in (({"q1": ["c1"], "q2": ["b2"], "q3": ["a3"]}, 2), ({"q1": ["c1"], "q2": ["b2", "d2", "a2"], "q3": ["a3"]}, 2),
                        ({"q1": ["a1"], "q2": ["b2", "d2"]}, 1), ({}, 0)):
        r = submit(h, start(h), want)
        assert r.status_code == 200 and r.json()["review"]["right"] == right, (want, r.text)
    last = r.json()
    assert last["review"]["score"] == 0 and all(q["picked"] == [] and not q["right"] for q in last["review"]["questions"])
    # Unlimited attempts, each stored; the best one stands.
    chk = c.get("/me/checks", headers=h).json()["checks"][0]
    assert [a["score"] for a in chk["attempts"]] == [100, 67, 67, 33, 0] and [a["passed"] for a in chk["attempts"]] == [True, False, False, False, False]
    assert (chk["best_score"], chk["passed"], chk["attempts_used"], chk["attempts_left"]) == (100, True, 5, None)
    assert c.get("/me/checks/KC-01/attempts/2", headers=h).json()["review"]["score"] == 67
    exp = c.get("/me/export", headers=h)
    assert len(exp.json()["check_attempts"]) == 5 and "WHY-" not in exp.text


def test_a_question_added_later_is_not_in_the_review_of_an_older_attempt(monkeypatch):
    h, _ = account()
    before = submit(h, start(h), RIGHT).json()["review"]
    pub, ks = build_checks.split(KC | {"questions": [*KC["questions"], KC["questions"][0] | {"id": "q4", "why": "WHY-FOUR"}]})
    monkeypatch.setattr(checks, "public", lambda: {"order": ["KC-01"], "items": {"KC-01": pub}})
    monkeypatch.setattr(checks, "keys", lambda: {"KC-01": ks})
    assert c.get("/me/checks/KC-01/attempts/1", headers=h).json()["review"] == before
    again = submit(h, start(h), RIGHT | {"q4": ["c1"]}).json()["review"]
    assert (again["right"], again["total"], len(again["questions"])) == (4, 4, 4)


def test_an_answer_that_is_not_on_the_paper_is_refused_and_nothing_is_marked():
    h, _ = account()
    start(h)
    for bad in ([{"q": "q9", "picks": [0]}], [{"q": "q1", "picks": [0]}, {"q": "q1", "picks": [1]}], [{"q": "q1", "picks": [4]}],
                [{"q": "q1", "picks": [-1]}], [{"q": "q1", "picks": [0, 1]}], [{"q": "q2", "picks": [1, 1]}]):
        r = c.post("/me/checks/KC-01/submit", json={"attempt": 1, "answers": bad}, headers=h)
        assert r.status_code == 422, (bad, r.text)
    assert c.post("/me/checks/KC-01/submit", json={"attempt": 2, "answers": []}, headers=h).status_code == 409
    assert c.get("/me/checks/KC-01", headers=h).json()["check"]["attempts_used"] == 0


def test_a_learner_cannot_read_or_finish_another_learners_attempt():
    a, _ = account()
    b, _ = account("Bo Other")
    assert submit(a, start(a), RIGHT).status_code == 200
    assert c.get("/me/checks/KC-01/attempts/1", headers=a).status_code == 200
    r = c.get("/me/checks/KC-01/attempts/1", headers=b)
    assert r.status_code == 404 and "WHY-" not in r.text
    assert c.post("/me/checks/KC-01/submit", json={"attempt": 1, "answers": []}, headers=b).status_code == 409
    assert c.get("/me/checks", headers=b).json()["checks"][0]["attempts"] == []


def test_the_exam_allows_three_sittings_one_at_a_time_on_the_servers_clock():
    h, email = account()
    uid = raw().execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()[0]

    def backdate(n: int, seconds: float) -> None:
        con = raw()
        con.execute("UPDATE results SET created_at = created_at - ? WHERE user_id = ? AND kind = 'soc_check' AND key = ?", (seconds, uid, f"SOC100#{n}"))
        con.commit()
        con.close()

    e = c.get("/me/checks", headers=h).json()["exams"][0]
    assert (e["minutes"], e["pass_mark"], e["attempts_allowed"], e["attempts_left"], e["week"]) == (1, 70, 3, 3, None)
    p1 = start(h, "SOC100")
    assert 0 < p1["seconds_left"] <= 60 and p1["ends_at"] == p1["started_at"] + 60
    # Sitting 1 is sent 30 seconds after the limit: inside the grace, so it is marked. 2 of 3 is 67%, under the 70% mark.
    backdate(1, 90)
    r = submit(h, p1, {"q1": ["c1"], "q2": ["b2", "d2"]}, "SOC100")
    assert r.status_code == 200 and (r.json()["review"]["score"], r.json()["review"]["passed"]) == (67, False)
    # Sitting 2 is sent long after the limit: refused, closed at 0, and it still used an attempt.
    p2 = start(h, "SOC100")
    assert p2["attempt"] == 2 and c.get("/me/checks/SOC100", headers=h).json()["check"]["attempts_left"] == 1
    backdate(2, 60 + checks.GRACE_S + 1)
    r = submit(h, p2, RIGHT, "SOC100")
    assert r.status_code == 409 and r.json()["detail"] == checks.TIMED_OUT
    chk = c.get("/me/checks/SOC100", headers=h).json()
    assert chk["paper"] is None and chk["check"]["attempts"][1] | {"started_at": 0, "at": 0} == {
        "n": 2, "score": 0, "passed": False, "right": 0, "total": 3, "started_at": 0, "at": 0, "timed_out": True}
    assert c.get("/me/checks/SOC100/attempts/2", headers=h).json()["review"]["timed_out"] is True
    # Sitting 3 passes; the best of the three stands and there is no fourth.
    assert submit(h, start(h, "SOC100"), RIGHT, "SOC100").json()["check"] | {"attempts": 0} == chk["check"] | {
        "attempts": 0, "attempts_used": 3, "attempts_left": 0, "best_score": 100, "passed": True}
    r = c.post("/me/checks/SOC100/start", headers=h)
    assert r.status_code == 409 and r.json()["detail"] == "No attempt is left."


def test_a_check_opens_when_its_weeks_tasks_are_submitted_and_then_stays_open(monkeypatch):
    monkeypatch.setattr(settings, "unlock_all_tasks", False)
    h, _ = account()
    o = c.get("/me/checks", headers=h).json()
    assert [(x["open"], x["why_closed"]) for x in o["checks"] + o["exams"]] == [(False, "Opens once you submit T1.1.")] * 2
    r = c.post("/me/checks/KC-01/start", headers=h)
    assert r.status_code == 409 and r.json()["detail"] == "Opens once you submit T1.1."
    pass_lab(h, "V0-C98")
    o = c.get("/me/checks", headers=h).json()
    assert o["checks"][0]["open"] and o["exams"][0]["open"]
    start(h)
    # Starting the task again takes its submission away; a check already started does not lock again.
    assert c.post("/me/soc/V0-C98/reset", headers=h).status_code == 200
    o = c.get("/me/checks", headers=h).json()
    assert o["checks"][0]["open"] and not o["exams"][0]["open"]


def test_the_ai_mentor_is_off_only_while_an_exam_sitting_is_running():
    from app import tutor
    h, email = account()
    uid = raw().execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()[0]
    live = lambda: (lambda con: (tutor.exam_open(con, uid), con.close())[0])(raw())  # noqa: E731
    p = start(h)  # a knowledge check sitting does not switch it off
    assert live() is False
    submit(h, p, RIGHT)
    p = start(h, "SOC100")
    assert live() is True
    submit(h, p, RIGHT, "SOC100")
    assert live() is False
