"""The rules of the 24 Dec 2026 upgrade (docs/upgrade/SPEC.md contracts 1 to 4 and 8 to 10): extra tasks, diagrams and
charts, a written answer that says the opposite, the dates on a certificate, assessments on the CV, the rule library.

On small sample chapters in test_api.py's world. Run: python -m pytest tests/test_extras_and_charts.py -q
"""
import json
import random
import re

import pytest

from test_api import account, admin_account, c, pass_lab, raw, settings  # noqa: I001  (sets the temp database before the app loads)

import build_checks
import build_soc
from app import checks, config, main, orgs, programme, queues, soc, tutor
from conftest import REAL
from test_soc import CHAPTER, GOOD, tasked

STARTED = {  # chapter -> task id as learners have had them since tasks began. No row here may ever change.
    "V0-C01": "T1.1", "V0-C02": "T1.2", "V0-C03": "T2.1", "V0-C04": "T2.2", "V0-C05": "T3.1", "V0-C06": "T3.2", "V0-C07": "T4.1", "V0-C08": "T4.2",
    "V1-C01": "T5.1", "V1-C02": "T6.1", "V1-C03": "T6.2", "V1-C04": "T7.1", "V1-C05": "T8.1", "V1-C06": "T9.1", "V1-C07": "T9.2", "V1-C08": "T10.1",
    "V1-C09": "T10.2", "V1-C10": "T11.1", "V1-C11": "T12.1", "V1-C12": "T13.1", "V1-C13": "T13.2", "V1-C14": "T14.1", "V1-C15": "T14.2"}
DIAGRAM = {"title": "From a log to a verdict", "boxes": [{"name": "Log", "text": "A computer records an event"}, {"name": "Alert", "text": "A rule matched it"},
                                                         {"name": "Verdict", "text": "You decide what it was"}]}


def world(monkeypatch, *chs) -> None:
    built = {ch["id"]: build_soc.split(ch) for ch in chs}
    monkeypatch.setattr(soc, "content", lambda: {"order": list(built), "chapters": {k: p for k, (p, _) in built.items()}})
    monkeypatch.setattr(soc, "keys", lambda: {k: ks for k, (_, ks) in built.items()})
    monkeypatch.setattr(queues, "public", lambda: {"order": [], "items": {}, "sets": {}})
    monkeypatch.setattr(settings, "unlock_all_tasks", False)


def sample(cid: str, **over) -> dict:
    return tasked(id=cid, tier="soc100", volume=0, **over)


def listed(h: dict) -> dict:
    return {ch["id"]: ch for ch in c.get("/me/soc", headers=h).json()["chapters"]}


# ── Contract 1: extra tasks ──────────────────────────────────────────────────────────────────────────────────────────

def test_no_task_id_has_moved_and_an_extra_is_numbered_last_in_its_week():
    real = REAL[1]()
    ids = soc.task_ids(real)
    assert {k: v for k, v in ids.items() if k in STARTED} == STARTED
    assert all(soc.is_extra(real["chapters"][k]) for k in ids if k not in STARTED)  # anything new is an extra
    plain = [k for k in real["order"] if k in STARTED]
    chs = {k: real["chapters"][k] for k in plain} | {"V1-C06A": {"tier": "soc101", "week": 5, "extra": True}, "V1-C11A": {"tier": "soc101", "week": 8, "extra": True}}
    for at in (plain.index("V1-C07") + 1, plain.index("V1-C07")):  # straight after V1-C07, or wrongly before it
        order = plain[:at] + ["V1-C06A"] + plain[at:]
        order.insert(order.index("V1-C11") + 1, "V1-C11A")
        assert soc.task_ids({"order": order, "chapters": chs}) == STARTED | {"V1-C06A": "T9.3", "V1-C11A": "T12.2"}


def test_a_learner_part_way_through_sees_no_other_lock_when_the_extras_arrive(monkeypatch):
    real = REAL[1]()
    plain = [k for k in real["order"] if k in STARTED]
    chs = {k: real["chapters"][k] for k in plain}
    more = chs | {"V1-C06A": {"tier": "soc101", "week": 5, "extra": True}, "V1-C11A": {"tier": "soc101", "week": 8, "extra": True}}
    order = plain[:]
    order.insert(order.index("V1-C07") + 1, "V1-C06A")
    order.insert(order.index("V1-C11") + 1, "V1-C11A")
    monkeypatch.setattr(settings, "unlock_all_tasks", False)
    rnd, user = random.Random(7), {"role": "user"}
    for done in [plain[:n] for n in range(len(plain) + 1)] + [rnd.sample(plain, rnd.randrange(len(plain))) for _ in range(40)]:
        r = {"_sub": {k: {"at": 1.0, "msg": True} for k in done}, "_tries": {}}
        monkeypatch.setattr(soc, "content", lambda: {"order": plain, "chapters": chs})
        before = programme.gate(user, r)
        monkeypatch.setattr(soc, "content", lambda: {"order": order, "chapters": more})
        after = programme.gate(user, r)
        assert {k: after[k] for k in plain} == before
        soc101 = [k for k in plain if chs[k]["tier"] == "soc101"]
        assert after["V1-C06A"] == [STARTED[k] for k in soc101[:7] if k not in done]  # it waits for the ordinary tasks before it


def test_an_extra_task_opens_in_turn_and_counts_nowhere(monkeypatch):
    one, extra, two = sample("V0-C97", n=1), sample("V0-C97A", n=1.5, extra=True, attack=["T1566.002"]), sample("V0-C98", n=2)
    assert build_soc.validate(extra, "V0-C97A") == []
    world(monkeypatch, one, extra, two)
    kc = {"id": "KC-01", "kind": "check", "week": 1, "tier": "soc100"}
    h, _ = account("Extra Learner")
    uid = c.get("/me", headers=h).json()["id"]
    gate = lambda: checks._why_closed(kc, {"role": "user"}, programme.rows(raw(), uid), [])  # noqa: E731
    got = listed(h)
    assert [(x["task_id"], x["extra"], x["open"], x["locked_by"]) for x in got.values()] == [
        ("T1.1", False, True, None), ("T1.3", True, False, "T1.1"), ("T1.2", False, False, "T1.1")]
    assert c.post("/me/soc/V0-C97A/step/1", json={}, headers=h).json() == {"detail": "Submit T1.1 first."}
    pass_lab(h, "V0-C97", reply=1)
    got = listed(h)
    assert got["V0-C97A"]["open"] and got["V0-C98"]["open"] and gate() == "Opens once you submit T1.2."
    # The certificate, the check and the later task do not wait for it.
    pass_lab(h, "V0-C98", reply=1)
    assert gate() is None
    cert = c.get("/me/certificates", headers=h).json()["certificates"][0]
    assert cert.items() >= {"status": "issued", "chapters": 2, "passed": 2, "max": 220, "missing": []}.items() and len(cert["requirements"]) == 2
    cv = c.get("/me/cv", headers=h).json()
    # Failed, and then passed on a second go: neither moves a total, a certificate, or its distinction.
    pass_lab(h, "V0-C97A", [None, 0, [1], ["x", "y"], GOOD[4], "nothing useful to say here at all"], reply=0)
    assert c.get("/me/certificates", headers=h).json()["certificates"][0] == cert
    c.post("/me/soc/V0-C97A/reset", headers=h)
    pass_lab(h, "V0-C97A", reply=1)
    after = c.get("/me/cv", headers=h).json()
    assert after["stats"] == cv["stats"] == {"labs_passed": 2, "labs_total": 2, "average_percent": 100.0, "first_try": 2} and after["summary"] == cv["summary"]
    assert [(x["chapter"], x["extra"]) for x in after["labs"]] == [("V0-C97", False), ("V0-C97A", True), ("V0-C98", False)] and after["skills"] == ["T1566.002"]
    assert [x["extra"] for x in c.get("/me/record", headers=h).json()["chapters"]] == [False, True, False]
    admin, _ = admin_account()
    row = next(u for u in c.get("/admin/users?q=Extra Learner", headers=admin).json()["users"] if u["id"] == uid)
    assert (row["labs_done"], row["labs_passed"]) == (2, 2)
    assert [x["extra"] for x in c.get("/admin/content", headers=admin).json()["chapters"]] == [False, True, False]
    said = tutor.build_messages(soc.content()["chapters"]["V0-C97A"], None, False, "q", [])[1]["content"]
    assert "extra practice task" in said and "extra practice task" not in tutor.build_messages(soc.content()["chapters"]["V0-C97"], None, False, "q", [])[1]["content"]


def test_an_extra_is_named_by_its_letter_and_nothing_else_may_be():
    errs = lambda **o: " | ".join(build_soc.validate(tasked(**o), o.get("id", "V1-C99")))  # noqa: E731
    assert errs(id="V1-C99A", n=99.5, extra=True) == "" == errs()
    for o in ({"id": "V1-C99A"}, {"extra": True}, {"extra": "yes"}):
        assert "extra must be true on a chapter whose id ends in a letter" in errs(**o), o


def test_a_locked_task_names_the_whole_condition(monkeypatch):
    world(monkeypatch, *(sample(f"V0-C9{i}", n=i, week=i // 4 + 1) for i in range(1, 7)))
    h, _ = account()
    got = listed(h)
    ids = [x["task_id"] for x in got.values()]
    assert got["V0-C91"].items() >= {"open": True, "locked_by": None, "locked_why": None}.items()
    assert got["V0-C92"]["locked_why"] == f"Submit {ids[0]} first."
    assert got["V0-C94"]["locked_why"] == f"Submit {ids[0]}, {ids[1]} and {ids[2]} first."
    last = got["V0-C96"]
    assert last["locked_by"] == ids[0] and last["locked_why"] == f"Submit every task before this one first: 5 still to go, starting with {ids[0]}."
    one = c.get("/me/soc/V0-C96", headers=h).json()
    assert one["submit_why"] == one["locked_why"] == last["locked_why"] == c.post("/me/soc/V0-C96/step/1", json={}, headers=h).json()["detail"]


# ── Contracts 2 and 3: the diagram and the charts ────────────────────────────────────────────────────────────────────

LOG = {"type": "log", "title": "auth.log, UTC", "lines": ["2026-07-31T05:12:44Z Accepted password for p.donovan from 198.51.100.41", "00:10 first failure, 38102 in all", "06:10 last failure"]}
TIMELINE = {"kind": "timeline", "unit": "UTC", "from": "00:00", "to": "06:15", "rows": [{"label": "Group B", "note": "38,102 failures", "from": "00:10", "to": "06:10"}],
            "marks": {"label": "Correct passwords", "items": [{"at": "05:12", "label": "p.donovan", "note": "198.51.100.41", "hollow": True}], "hollowMeans": "Refused at MFA", "solidMeans": "Let in"}}
BARS = {"kind": "bars", "unit": "alerts", "bars": [{"label": "Mail", "value": 12}, {"label": "Proxy", "value": 1204}]}


def charted(chart: dict, n: int = 2, block: dict = LOG, **over) -> dict:
    ch = tasked()
    ch["lab"]["steps"][n - 1].update(data=[json.loads(json.dumps(block)) | {"chart": chart}], **over)
    return ch


def changed(base: dict, path: str, v) -> dict:
    out = json.loads(json.dumps(base))
    at, *rest = [int(p) if p.isdigit() else p for p in path.split(".")][::-1]
    o = out
    for p in rest[::-1]:
        o = o[p]
    o[at] = v
    return out


def errs_of(ch: dict) -> str:
    return " | ".join(build_soc.validate(ch, "V1-C99"))


def test_a_chart_may_only_repeat_what_the_steps_evidence_says():
    assert errs_of(charted(TIMELINE)) == ""
    table = {"type": "table", "title": "Counts", "h": ["Source", "Alerts"], "r": [["Mail", "12"], ["Proxy", "1,204"]]}
    assert errs_of(charted(BARS, block=table)) == ""
    for chart, block, said in (
            (changed(TIMELINE, "marks.items.0.at", "05:13"), LOG, "chart: 05:13 is not in this step's evidence"),
            (changed(TIMELINE, "marks.items.0.at", "05:12:45"), LOG, "chart: 05:12:45 is not in this step's evidence"),
            (changed(TIMELINE, "marks.items.0.at", "05:44"), LOG, "chart: 05:44 is not"),
            (changed(TIMELINE, "rows.0.note", "38,103 failures"), LOG, "chart: 38,103 is not"),
            (changed(TIMELINE, "marks.items.0.note", "198.51.100.4"), LOG, "chart: 198.51.100.4 is not"),
            (changed(TIMELINE, "rows.0.to", "07:00"), LOG, "as times inside the chart's own"),
            (changed(TIMELINE, "from", "6:00"), LOG, "from and to are times on one day"),
            (changed(TIMELINE, "marks.hollowMeans", ""), LOG, "needs hollowMeans"),
            ({k: v for k, v in TIMELINE.items() if k not in ("rows", "marks")}, LOG, "needs rows, or marks"),
            (changed(BARS, "bars.0.value", 2), table, "chart: 2 is not"),  # the 2 inside 12 is not a 2
            (changed(BARS, "bars.0.value", "12"), table, "a value (a number"),
            (BARS | {"kind": "pie"}, table, "needs kind"),
            (BARS, {"type": "text", "title": "t", "md": "12 and 1204"}, "only on a table or log block")):
        assert said in errs_of(charted(chart, block=block)), (said, errs_of(charted(chart, block=block)))
    # Its own times do not vouch for it, and a label that states what the evidence leaves to the learner is an answer.
    assert "chart.marks.items.0.label gives away its answer (the correct option: 'Password spraying')" in errs_of(
        charted(changed(TIMELINE, "marks.items.0.label", "password spraying"), opt=["One guess", "Password spraying", "c"]))


def test_a_diagram_has_a_size_and_never_states_an_option_or_a_value(capsys):
    assert errs_of(tasked(diagram=DIAGRAM)) == ""
    for path, v, said in (("boxes.0.name", "x" * 25, "boxes[0].name: 1 to 24 characters, it has 25"), ("boxes.1.text", "x" * 71, "boxes[1].text: 1 to 70"),
                          ("boxes", DIAGRAM["boxes"][:2], "3 to 7 boxes, not 2"), ("title", "", "needs a title"), ("boxes.2.text", "Stop \u2014 think", "no em dashes"),
                          ("boxes.0.text", "It starts winword.exe", "step 4: diagram.boxes.0.text gives away its answer"),
                          ("boxes.0.text", "Look for T1059.001", "step 5: diagram.boxes.0.text gives away its answer")):
        assert said in errs_of(tasked(diagram=changed(DIAGRAM, path, v))), (said, errs_of(tasked(diagram=changed(DIAGRAM, path, v))))
    assert errs_of(tasked(diagram=changed(DIAGRAM, "boxes.2.text", "True positive, or one of the others"))) == ""  # the reading's own words
    assert "DIAGRAM: From a log to a verdict\nLog: A computer records an event -> Alert:" in tutor.build_messages(tasked(diagram=DIAGRAM), None, False, "q", [])[1]["content"]


def test_a_reveal_chart_arrives_with_the_answer_and_not_before(monkeypatch):
    worked = {"kind": "bars", "unit": "accounts", "bars": [{"label": "KEYCHART", "value": 777}, {"label": "Others", "value": 3}]}
    ch = sample("V0-C97", diagram=DIAGRAM)
    ch["lab"]["steps"][1].update(data=[LOG | {"chart": TIMELINE}], reveal_chart=worked)
    ch["lab"]["steps"][5]["wrong"] = [{"any": ["close it unread"], "say": "KEYSAY it was never opened."}]
    assert build_soc.validate(ch, "V0-C97") == []  # 777 is in no evidence: this chart may work something out
    assert "reveal_chart.bars" in errs_of(charted(TIMELINE, reveal_chart=worked | {"bars": []}))
    world(monkeypatch, ch, sample("V0-C98"))
    h, _ = account()
    got = c.get("/me/soc/V0-C97", headers=h)
    assert got.json()["chapter"]["diagram"] == DIAGRAM and got.json()["chapter"]["lab"]["steps"][1]["data"][0]["chart"] == TIMELINE
    first = c.post("/me/soc/V0-C97/step/1", json={}, headers=h)
    for hidden in ("KEYCHART", "reveal_chart", "KEYSAY", '"wrong"'):
        assert hidden not in got.text + first.text, hidden
    done = c.post("/me/soc/V0-C97/step/2", json={"answer": 1}, headers=h).json()
    assert done["result"]["reveal"]["reveal_chart"] == worked == c.get("/me/soc/V0-C97", headers=h).json()["results"]["2"]["reveal"]["reveal_chart"]


def test_names_in_a_chart_a_diagram_and_their_keys_are_renamed_with_the_chapter():
    ch = charted(changed(TIMELINE, "rows.0.label", "ESS-APP-07"), reveal_chart=changed(BARS, "bars.0.label", "ess-app-07"))
    ch |= {"diagram": changed(DIAGRAM, "boxes.0.name", "ESS-APP-07")}
    ch["lab"]["steps"][5]["wrong"] = [{"any": ["leave ESS-APP-07 on"], "say": "ESS-APP-07 is still beaconing."}]
    out = orgs.walk(ch, orgs.swapper({"ESS-APP-07": "BUD-APP-07"}))
    pub, keys = build_soc.split(out)
    text = json.dumps([pub, keys])
    assert not re.search("ess-app-07", text, re.I) and len(re.findall("bud-app-07", text, re.I)) == 5
    # A longer name that no longer fits its box is refused by the build, not cut off in front of a learner.
    cfg = {"slots": {"A": ["ess", "long"]}, "clients": {k: {"native_patterns": []} for k in ("ess", "long")}}
    m = {"role": "A", "native": "ess", "terms": {"ESS-APP-07": {"ess": "ESS-APP-07", "long": "A-VERY-LONG-CLIENT-HOST-07"}}}
    assert "diagram.boxes[0].name: 1 to 24 characters, it has 26" in " ".join(build_soc.org_errors("V1-C99", ch, m, cfg))


# ── Contract 4: the right words for the wrong thing ──────────────────────────────────────────────────────────────────

WRONG = [{"any": ["trust the title", "close high alerts without opening"], "say": "A title is a claim to test."}]


def test_a_written_answer_that_says_the_opposite_gets_half_at_most_and_a_negation_is_not_the_opposite():
    key = {"kind": "write", "pts": 10, "min_words": 5, "must": [["evidence"], ["parent process"]], "wrong": WRONG}
    said = lambda t: soc.grade(key, t)  # noqa: E731
    good = "I read the evidence and the parent process before I decide."
    assert said(good) == {"score": 10.0, "passed": True, "detail": {"answer": good, "words": 11, "short": False, "covered": [True, True]}}
    bad = said("I now trust the title and ignore the evidence and the parent process.")
    assert (bad["score"], bad["passed"], bad["detail"]["contradicts"], bad["detail"]["covered"]) == (5.0, False, ["A title is a claim to test."], [True, True])
    assert said("I trust the title and the parent process of it all.")["score"] == 5.0  # half its points already: not halved again
    for ok in ("I never trust the title:", "I do not trust the title,", "I don\u2019t just trust the title,", "Avoid the urge to trust the title;", "I no longer trust the title,",
               "You shouldn't trust the title,", "Read it rather than trust the title:", "We cannot simply trust the title:"):
        assert said(f"{ok} I read the evidence and the parent process.")["passed"], ok
    # Four words back and no further; and a phrase starts a word.
    assert not said("I do not wait for it, I simply trust the title over evidence or parent process.")["passed"]
    assert said("Entrust the title to nobody: read the evidence and the parent process.")["passed"]
    assert "opposite of the method" in programme._lost_why("write", {"detail": bad["detail"]})
    assert "opposite" not in programme._lost_why("write", {"detail": {"covered": [True, False]}})


def test_the_build_checks_a_wrong_list():
    def errs(step: int, wrong) -> str:
        ch = tasked()
        ch["lab"]["steps"][step - 1]["wrong"] = wrong
        return errs_of(ch)
    assert errs(6, WRONG) == ""
    assert "wrong: only on a write step" in errs(2, WRONG) and "wrong: only on" in errs(6, [{"any": [], "say": "x"}]) and "wrong: only on" in errs(6, [{"any": ["a"]}])
    assert "marked down by its own list" in errs(6, [{"any": ["m"], "say": "The model answer is the letter m."}])


# ── Contracts 8, 9 and 10: the certificate's dates, the CV's assessments, the rule library ───────────────────────────

def test_a_certificate_says_when_the_tier_was_started_and_a_restart_does_not_move_it(monkeypatch):
    world(monkeypatch, sample("V0-C97"), sample("V0-C98"))
    h, _ = account("Date Holder")
    uid = c.get("/me", headers=h).json()["id"]
    assert c.get("/me/certificates", headers=h).json()["certificates"][0]["started_at"] is None
    pass_lab(h, "V0-C97", reply=1), pass_lab(h, "V0-C98", reply=1)
    con = raw()
    con.execute("UPDATE results SET created_at = 5000.0 WHERE user_id = ? AND key = 'V0-C97-1'", (uid,))
    con.commit()
    read = lambda: c.get("/me/certificates", headers=h).json()["certificates"][0]  # noqa: E731
    cert = read()
    assert cert["started_at"] == 5000.0 < cert["issued_at"] and c.get(f"/verify/{cert['id']}").json()["started_at"] == 5000.0
    assert c.get("/me/cv", headers=h).json()["certificates"][0]["started_at"] == 5000.0
    for tries in (1, 2):  # the answers go, the date stays: also the second time, and also before any new answer
        assert c.post("/me/soc/V0-C97/reset", headers=h).json()["tries"] == tries
        assert read()["started_at"] == 5000.0 == c.get(f"/verify/{cert['id']}").json()["started_at"]
        pass_lab(h, "V0-C97", reply=1)
    assert read()["started_at"] == 5000.0


def test_the_cv_lists_a_passed_capstone_and_exam_with_their_scores_and_nothing_else(monkeypatch):
    items = {q: {"id": q, "kind": k, "title": f"{q} title", "tier": "soc101", "week": 15, "attempts": 3} for q, k in (("TQ1", "practice"), ("CAP", "capstone"), ("L1", "exam"))}
    monkeypatch.setattr(queues, "public", lambda: {"order": list(items), "items": items, "sets": {}})
    h, email = account("Cap Stone")
    uid = c.get("/me", headers=h).json()["id"]
    assert c.get("/me/cv", headers=h).json()["assessments"] == []
    con = raw()
    for key, score, passed, right in (("TQ1#1", 100, 1, 20), ("CAP#1", 70, 0, 90), ("CAP#2", 88, 1, 110), ("CAP#3", 84, 1, 105), ("L1#1", 60, 0, 25), ("L1#2", None, None, None)):
        con.execute("INSERT INTO results (user_id, kind, key, passed, score, detail, created_at) VALUES (?, 'soc_queue', ?, ?, ?, ?, 1.0)",
                    (uid, key, passed, score, json.dumps({"at": 100.0 + (score or 0), "right": right, "total": 120, "missed": ["CAP1-08"]})))
    con.commit()
    cv = c.get("/me/cv", headers=h).json()
    assert cv["assessments"] == [{"id": "CAP", "title": "CAP title", "kind": "capstone", "score": 88, "right": 110, "total": 120, "passed_at": 188.0}]
    slug = c.post("/me/cv/public", json={"public": True}, headers=h).json()["slug"]
    pub = c.get(f"/cv/{slug}")
    assert pub.json()["assessments"] == cv["assessments"] and "CAP1-08" not in pub.text and email not in pub.text


def test_the_library_returns_every_rule_with_nothing_configured(monkeypatch):
    # On the live server it returned none: the folder was outside the repo that is deployed.
    d = config.load({}).rules_dir
    assert d.is_relative_to(config.ROOT) and config.ROOT == config.Path(__file__).resolve().parents[1]
    monkeypatch.setattr(settings, "rules_dir", d)
    monkeypatch.setattr(main, "_RULES", None)
    h, _ = account()
    rules = c.get("/library/rules", headers=h).json()["rules"]
    files = sorted(f.relative_to(d).as_posix() for f in d.rglob("*.yml"))
    assert sorted(r["file"] for r in rules) == files and len(files) >= 32
    assert all(r["title"] and r["id"] and r["level"] and r["raw"] for r in rules) and len({r["id"] for r in rules}) == len(rules)


def test_the_check_builder_asks_nothing_about_an_extra_task():
    chs = {"V0-C97": {"tier": "soc100", "week": 1}, "V0-C97A": {"tier": "soc100", "week": 1, "extra": True}}
    for paper in ({"kind": "check", "week": 1}, {"kind": "exam", "tier": "soc100"}):
        assert build_checks.chapters_of(paper, {"order": list(chs), "chapters": chs}) == ["V0-C97"]
