"""The SOC programme: every authored chapter keeps the contract, no answer reaches the learner's copy, and each step
kind grades as the contract says. No database, no network.

Run: python tests/test_soc.py
"""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import build_soc  # noqa: E402
from app import soc  # noqa: E402

# The sample chapter below predates the two build rules (a guide on every step, no read-and-tick). They are switched
# off for it and tested on their own in test_the_two_desk_rules_and_a_defanged_answer; the 23 real chapters are
# validated with the rules on by the build itself.
build_soc.HOW_REQUIRED, build_soc.READ_ALLOWED = False, True

ALERT = {"type": "alert", "alert": {"id": "A1", "title": "t", "severity": "High"}}
CHAPTER = {
    "id": "V1-C99", "volume": 1, "n": 99, "tier": "soc101", "week": 1, "title": "t", "source": "x.md",
    "read": [{"h": "Cold open", "md": "text"}],
    "lab": {"id": "L", "title": "t", "brief": "b", "artifact": "a", "steps": [
        {"n": 1, "kind": "read", "t": "Read", "pts": 0},
        {"n": 2, "kind": "pick", "t": "Pick", "pts": 10, "opt": ["a", "b", "c"], "ans": 1, "why": "w"},
        {"n": 3, "kind": "multi", "t": "Tick", "pts": 20, "opt": ["a", "b", "c", "d"], "ans": [0, 2], "why": "w"},
        {"n": 4, "kind": "fill", "t": "Fill", "pts": 20, "fields": [{"label": "Parent", "ans": "winword.exe", "accept": ["word"]}, {"label": "PID", "ans": "4180"}], "why": "w"},
        {"n": 5, "kind": "verdict", "t": "Judge", "pts": 30, "data": [ALERT], "tech_opt": ["T1059.001 PowerShell", "T1566.001 Attachment", "T1110 Brute force", "T1027 Obfuscation"],
         "ans": {"verdict": "TP", "escalate": True, "techniques": ["T1059.001", "T1566.001"]}, "why": "w", "critical": True},
        {"n": 6, "kind": "write", "t": "Write", "pts": 20, "min_words": 5, "must": [["isolate", "contain"], ["FIN-WS-0447"]], "model": "m"},
    ]},
    "written": ["the alert"],
}
PUB, KEYS = build_soc.split(CHAPTER)

BEST = "I will check the sign-in logs for that account now and come back to you within the hour with what they show."
MSG = {
    "at": 3, "role": "Client IT Manager",
    "text": "One of our finance people says a pop-up asked her to sign in again this morning and she did. She wants to know "
            "if she should change her password or carry on working. I have a board meeting in ten minutes. What do you want "
            "me to tell her, and do you need anything from us right now?",
    "opt": ["Tell her to carry on working; a pop-up like that is normal and we would have seen an alert if it mattered.", BEST,
            "Tell her nothing yet; I am closing this as a false alarm because no alert fired for her account today."],
    "ans": 1, "why": "KEYWHY the analyst checks before reassuring anyone.",
    "reasons": ["KEYREASON-A she keeps working on a stolen session.", "KEYREASON-B the client gets a time and a next step.", "KEYREASON-C nothing was checked."],
    "ref": "Guidance: Cold open",
}


def tasked(base: dict = CHAPTER, at: int = 3, **over) -> dict:
    """The sample chapter with everything docs/TASKS.md adds: a task block, and o/help/src on every step."""
    ch = json.loads(json.dumps(base)) | over
    for st in ch["lab"]["steps"]:
        st["o"] = "Done when the check has taken your answer."
        st["help"] = {"why": "A real shift starts with this.", "h1": "Look again at what the alert shows.",
                      "h3": "Compare each line with the reading, one at a time, and rule things out."}
        st["src"] = [{"k": "read", "sec": "Cold open", "find": "the rule for this kind of alert"}] \
            + ([{"k": "data", "block": 0, "find": "the severity field"}] if st.get("data") else [])
    ch["task"] = {
        "title": "Triage one endpoint alert and hand it over", "obj": "The alert has a verdict and the next shift knows what to do.",
        "owner": "Shift Lead", "hrs": 1.25, "skill": "Triage an endpoint alert from the evidence and write it up.",
        "card": {"do": "Judge one alert and write the note.", "read": "Cold open, and the alert.", "deliver": "A handover note."},
        "subs": [{"code": "HND-NOTE", "name": "Handover note", "fmt": "Platform (automatic)"}],
        "krs": [{"t": "The evidence is read and sorted", "steps": [1, 2, 3, 4]}, {"t": "The alert is judged and written up", "steps": [5, 6]}],
        "msg": MSG | {"at": at},
    }
    return ch


TASKED = tasked()
GOOD = [None, 1, [0, 2], ["winword.exe", "4180"], {"verdict": "TP", "escalate": True, "techniques": ["T1059.001", "T1566.001"]},
        "Isolate FIN-WS-0447 now and tell the lead"]


def test_the_sample_chapter_is_valid_and_a_broken_one_is_not():
    assert build_soc.validate(CHAPTER, "V1-C99") == []
    bad = json.loads(json.dumps(CHAPTER))
    bad["lab"]["steps"][1]["pts"] = 11  # 101 points
    bad["lab"]["steps"][4]["ans"]["techniques"] = ["T9999"]  # not among the options
    del bad["lab"]["steps"][5]["model"]
    errs = " ".join(build_soc.validate(bad, "V1-C99"))
    assert "add up to 101" in errs and "tech_opt" in errs and "model" in errs


def _broken(change) -> str:
    bad = tasked()
    change(bad)
    return " | ".join(build_soc.validate(bad, "V1-C99"))


def test_a_task_is_valid_and_each_kind_of_broken_one_is_named():
    assert build_soc.validate(TASKED, "V1-C99") == []
    t, st = (lambda ch: ch["task"]), (lambda ch, n: ch["lab"]["steps"][n - 1])
    for change, said in (
            (lambda ch: t(ch).pop("obj"), "task: missing obj"),
            (lambda ch: t(ch).update(title="Lab 1.6: do the thing"), "task.title"),
            (lambda ch: t(ch).update(title="x" * 71), "task.title"),
            (lambda ch: t(ch).update(owner="Dave from accounts"), "task.owner"),
            (lambda ch: t(ch).update(hrs=1.1), "task.hrs"),
            (lambda ch: t(ch)["card"].pop("deliver"), "task.card: missing deliver"),
            (lambda ch: t(ch).update(subs=[]), "task.subs: 1 to 3"),
            (lambda ch: t(ch)["subs"][0].update(code="handover"), "task.subs[0].code"),
            (lambda ch: t(ch).update(krs=t(ch)["krs"][:1]), "task.krs: 2 to 4"),
            (lambda ch: t(ch)["krs"][1].update(steps=[4, 5]), "missing [6], more than once [4]"),
            (lambda ch: t(ch)["msg"].update(at=1), "task.msg.at"),
            (lambda ch: t(ch)["msg"].update(at=7), "task.msg.at"),
            (lambda ch: t(ch)["msg"].update(role="Asha"), "task.msg.role"),
            (lambda ch: t(ch)["msg"].update(text="Too short to be a message."), "40 to 110 words, it has 6"),
            (lambda ch: t(ch)["msg"].update(opt=["a", "b"]), "task.msg.opt: three"),
            (lambda ch: t(ch)["msg"].update(ans=3), "task.msg.ans"),
            (lambda ch: t(ch)["msg"].pop("why"), "task.msg: missing why"),
            (lambda ch: t(ch)["msg"].update(reasons=["only one"]), "task.msg.reasons"),
            (lambda ch: t(ch).pop("msg"), "task.msg: must be an object"),
            (lambda ch: t(ch).update(obj="Done \u2014 and dusted."), "task.obj: no em dashes"),
            (lambda ch: st(ch, 2).pop("o"), "step 2: missing o"),
            (lambda ch: st(ch, 3)["help"].pop("h3"), "step 3 help: missing h3"),
            (lambda ch: st(ch, 4).update(src=[]), "step 4: src needs 1 to 3"),
            (lambda ch: st(ch, 4)["src"][0].update(sec="Cold  Open"), "step 4 src[0]: sec 'Cold  Open' is not the exact heading"),
            (lambda ch: st(ch, 2)["src"].append({"k": "data", "block": 0, "find": "x"}), 'step 2 src[1]: block must be the index of one of this step\'s 0 data block(s); a step with no data'),
            (lambda ch: st(ch, 5)["src"][1].update(block=1), "step 5 src[1]: block"),
            (lambda ch: st(ch, 5)["src"][1].pop("find"), "step 5 src[1]: missing find")):
        assert said in _broken(change), (said, _broken(change))
    # The base contract still applies to a chapter with a task, and a chapter without one is still a valid chapter.
    assert "add up to 101" in _broken(lambda ch: st(ch, 2).update(pts=11))


def test_an_answer_planted_in_the_help_is_caught_and_ordinary_words_are_not():
    st = lambda ch, n: ch["lab"]["steps"][n - 1]  # noqa: E731
    for change, said in (
            (lambda ch: st(ch, 4)["help"].update(h1="The parent is WinWord.exe, look at it."), "step 4: help.h1 gives away the answer (the answer to 'Parent': 'winword.exe')"),
            (lambda ch: st(ch, 4).update(o="Done when you have typed 4180."), "step 4: o gives away the answer (the answer to 'PID': '4180')"),
            (lambda ch: st(ch, 5)["help"].update(why="A true positive here must go up."), "step 5: help.why gives away the answer (the verdict's name: 'true positive')"),
            (lambda ch: st(ch, 5)["help"].update(h3="Decide between TP and the rest."), "step 5: help.h3 gives away the answer (the verdict code: 'TP')"),
            (lambda ch: st(ch, 5)["src"][1].update(find="the t1059.001 tag"), "step 5: src[1].find gives away the answer (a right technique: 'T1059.001')"),
            (lambda ch: st(ch, 6)["help"].update(h3="Say you would isolate the host."), "step 6: help.h3 gives away the answer (a required phrase: 'isolate')"),
            (lambda ch: st(ch, 6)["help"].update(h1="Name fin-ws-0447."), "step 6: help.h1 gives away the answer (a required phrase: 'FIN-WS-0447')"),
            (lambda ch: st(ch, 6).update(model="Isolate FIN-WS-0447 at once and tell the shift lead what you saw.", o="Isolate fin-ws-0447 at once and tell the shift lead what you saw"), "a sentence of the model answer"),
            (lambda ch: st(ch, 2).update(opt=["a", "Close it as benign", "c"]) or st(ch, 2)["help"].update(h1="You should close it as benign."), "step 2: help.h1 gives away the answer (the correct option: 'Close it as benign')"),
            (lambda ch: ch["task"]["card"].update(do="Find PID 4180 and judge it."), "step 4: task.card.do gives away its answer"),
            (lambda ch: ch["task"]["msg"].update(text=MSG["text"] + " The host is FIN-WS-0447."), "step 6: task.msg.text gives away its answer"),
            (lambda ch: ch["task"].update(obj="Reply: " + BEST.upper()), "task.msg: task.obj contains the best reply"),
            (lambda ch: st(ch, 1)["help"].update(h3=BEST), "task.msg: step 1 help.h3 contains the best reply")):
        assert said in _broken(change), (said, _broken(change))
    # Not answers: part of a longer word, a short common word, a code in lower case, another step's value, and a
    # message that names a value the learner has already typed by the time it arrives.
    for change in (
            lambda ch: st(ch, 6)["help"].update(h3="Say whether the host was isolated, and what containment means here."),
            lambda ch: st(ch, 4)["help"].update(h1="Which Word process started it? Read the tp column, not http."),
            lambda ch: st(ch, 5)["help"].update(h1="Positive proof beats a hunch: is it true?"),
            lambda ch: st(ch, 3)["help"].update(h1="Earlier you found winword.exe; now look at what it started."),
            lambda ch: ch["task"]["msg"].update(at=5, text=MSG["text"] + " The process id was 4180."),
            lambda ch: st(ch, 6).update(t="Write the note. Say whether you isolate the host.") or st(ch, 6)["help"].update(h1="Did you say whether you isolate it?")):
        assert _broken(change) == "", _broken(change)


def test_the_message_key_is_split_out_and_the_glossary_is_checked():
    pub, keys = build_soc.split(TASKED)
    assert keys[soc.MSG] == {"kind": "msg", "pts": 10, "ans": 1, "why": MSG["why"], "reasons": MSG["reasons"]}
    assert pub["task"]["msg"] == {k: MSG[k] for k in ("at", "role", "text", "opt", "ref")}
    text = json.dumps(pub)
    for leaked in ("KEYWHY", "KEYREASON", '"ans"', '"reasons"', '"model"', '"must"', '"accept"'):
        assert leaked not in text, leaked
    assert pub["lab"]["steps"][0]["help"]["why"]  # the step's own "why this step exists" is the learner's
    good = [{"id": "ioc", "name": "IOC", "def": "A trace an attacker leaves.", "forms": ["IOC", "IOCs"]}]
    assert build_soc.glossary_errors(good) == [] and build_soc.glossary_errors({}) == ["must be a list of terms"]
    errs = " ".join(build_soc.glossary_errors(good + [{"id": "ioc", "name": "x", "def": "y", "forms": []}, {"id": "No", "name": "", "def": "d", "forms": ["a"]}]))
    assert "used once" in errs and "forms must list" in errs and "needs id, name and def" in errs


def test_task_ids_and_the_summary_before_and_after_submitting():
    chs = {"A": {"tier": "soc100", "week": 1}, "B": {"tier": "soc100", "week": 1}, "C": {"tier": "soc100", "week": 2}, "D": {"tier": "soc101", "week": 1}}
    assert soc.task_ids({"order": list(chs), "chapters": chs}) == {"A": "T1.1", "B": "T1.2", "C": "T2.1", "D": "T5.1"}
    real, soc.keys = soc.keys, lambda: {"V1-C99": build_soc.split(TASKED)[1]}
    try:
        rows = {str(n): soc.grade(KEYS[str(n)], a) for n, a in enumerate(GOOD, 1)}
        s = soc.lab_summary("V1-C99", rows)
        assert s.items() >= {"steps": 6, "done": 6, "max": 110, "complete": False, "submitted": False, "passed": False, "score": 0}.items()
        rows[soc.MSG] = {"score": 0.0, "passed": False, "detail": {"pick": 0}}
        assert soc.lab_summary("V1-C99", rows).items() >= {"complete": True, "passed": False, "score": 0}.items()  # nothing counts until submitted
        assert soc.lab_summary("V1-C99", rows, {"at": 1.0, "msg": True}).items() >= {"submitted": True, "passed": True, "score": 100.0, "max": 110}.items()
        # Sealed before tasks had a message: scored out of the 100 it was asked, and complete without a reply.
        del rows[soc.MSG]
        assert soc.lab_summary("V1-C99", rows, {"at": 1.0, "msg": False}).items() >= {"complete": True, "passed": True, "score": 100.0, "max": 100}.items()
        rows["2"] = soc.grade(KEYS["2"], 0) ; rows["3"] = soc.grade(KEYS["3"], [1])
        assert soc.lab_summary("V1-C99", rows, {"at": 1.0, "msg": True}).items() >= {"complete": False, "passed": False, "score": 70.0, "max": 110}.items()
    finally:
        soc.keys = real


def test_no_answer_is_in_the_learners_copy():
    text = json.dumps(PUB)
    for leaked in ('"ans"', '"why"', '"model"', '"must"', '"accept"', '"written"'):
        assert leaked not in text, leaked
    assert PUB["lab"]["steps"][3]["fields"] == [{"label": "Parent"}, {"label": "PID"}]


def test_every_authored_chapter_is_valid_and_built():
    names = sorted(p.stem for p in build_soc.SRC.glob("V*-C*.json"))
    chapters = {name: build_soc.load(name) for name in names}
    for name, ch in chapters.items():
        assert build_soc.validate(ch, name) == [], (name, build_soc.validate(ch, name))
    no_task = [name for name, ch in chapters.items() if "task" not in ch]
    if no_task:  # the task blocks are landing chapter by chapter; build_soc.TASK_REQUIRED turns this into a failure
        print(f"    note: {len(names) - len(no_task)} of {len(names)} chapters have a task block; skipped the task checks for: {' '.join(no_task)}")
    assert not (no_task and build_soc.TASK_REQUIRED)
    # The built files are the authored ones: a chapter edited without rebuilding fails here, not in front of a learner.
    built, keys = soc.content(), soc.keys()
    assert sorted(built["chapters"]) == names == sorted(keys)
    ids = soc.task_ids(built)
    for name, ch in chapters.items():
        pub, k = build_soc.split(ch)
        if "task" in pub:
            pub["task"]["id"] = ids[name]
            assert soc.MSG in k and soc.lab_summary(name, {})["max"] == 110
        assert built["chapters"][name] == pub and keys[name] == k, f"{name}: run python scripts/build_soc.py"


def test_every_evidence_block_has_one_tool_and_the_desk_reads_the_current_list():
    # docs/desk-parity/SPEC.md S24: a block that is in no toolbar tool cannot be found again once its step is closed.
    sys.path.insert(0, os.path.join(os.path.dirname(ROOT), "tools", "desk-parity"))
    import inventory
    sources, first, attack = inventory.emit_data(inventory.chapters())  # asserts: no block without a tool, no title in two
    assert len(sources) == len(inventory.chapters()) >= 23 and len(attack) >= 54  # a task with no evidence (V0-C08) keeps an empty entry
    lib = os.path.join(os.path.dirname(ROOT), "web", "src", "lib")
    for name, data in (("desk-sources", sources), ("desk-first-use", first), ("attack-ref", attack)):
        with open(os.path.join(lib, name + ".json"), encoding="utf-8") as f:
            assert json.load(f) == data, f"{name}.json is stale: run python tools/desk-parity/inventory.py --emit"


def test_an_automatic_fail_line_if_and_only_if_a_critical_step():
    # F4: the desk reads lab.autofail to say "this task has a step that fails it alone" (web/src/lib/desk.ts
    # hasCritical), so a line with no critical step is a warning that can never come true, and the reverse hides one.
    for name in sorted(p.stem for p in build_soc.SRC.glob("V*-C*.json")):
        lab = build_soc.load(name)["lab"]
        assert bool(lab.get("autofail")) == any(s.get("critical") for s in lab["steps"]), name


def hint_gives_answer(field: dict) -> bool:
    return soc._norm(field.get("hint")) in {soc._norm(v) for v in [field["ans"], *field.get("accept", [])]}


def test_no_format_hint_is_the_answer():
    # S16: a hint is shown inside the empty box, so it may say "hh:mm" and never "03:00" or one of its spellings.
    assert hint_gives_answer({"label": "t", "ans": "03:00", "accept": ["3am"], "hint": " 3AM "})
    assert not hint_gives_answer({"label": "t", "ans": "03:00", "hint": "hh:mm"}) and not hint_gives_answer({"label": "t", "ans": "03:00"})
    for name in sorted(p.stem for p in build_soc.SRC.glob("V*-C*.json")):
        for st in build_soc.load(name)["lab"]["steps"]:
            for f in st.get("fields") or []:
                assert not hint_gives_answer(f), f"{name} step {st['n']} '{f['label']}': the hint is the answer"


def test_pick_multi_and_fill():
    assert soc.grade(KEYS["2"], 1)["score"] == 10 and soc.grade(KEYS["2"], 0)["score"] == 0
    assert soc.grade(KEYS["3"], [0, 2])["passed"]
    assert soc.grade(KEYS["3"], [0])["score"] == 10
    assert soc.grade(KEYS["3"], [0, 1, 2, 3])["score"] == 0  # two right and two wrong: each wrong tick cancels a right one
    # Ticking everything is not always nothing (F5): three right and one wrong keep two thirds.
    assert soc.grade({"kind": "multi", "pts": 10, "ans": [0, 1, 2]}, [0, 1, 2, 3]) == {"score": 6.7, "passed": False, "detail": {"answer": [0, 1, 2, 3]}}
    g = soc.grade(KEYS["4"], ["  Word ", "999"])
    assert g["score"] == 10 and g["detail"]["right"] == [True, False]


def test_verdict_and_the_automatic_fail():
    right = {"verdict": "TP", "escalate": True, "techniques": ["T1059.001", "T1566.001"]}
    assert soc.grade(KEYS["5"], right) == {"score": 30.0, "passed": True, "detail": {
        "answer": right, "verdict_right": True, "escalate_right": True, "missed_critical": False}}
    closed = soc.grade(KEYS["5"], {"verdict": "BTP", "escalate": False, "techniques": ["T1059.001", "T1566.001"]})
    assert closed["score"] == 9 and closed["detail"]["missed_critical"]
    results = {n: soc.grade(k, a) for (n, k), a in zip(KEYS.items(), [None, 1, [0, 2], ["winword.exe", "4180"], {"verdict": "BTP", "escalate": False, "techniques": []}, "isolate FIN-WS-0447 now please ok"])}
    soc.keys = lambda: {"V1-C99": KEYS}
    s = soc.lab_summary("V1-C99", results)
    assert s["complete"] and s["autofail"] and not s["passed"]


def test_write_needs_length_and_every_group():
    assert soc.grade(KEYS["6"], "contain fin-ws-0447 and reset the password")["passed"]
    assert soc.grade(KEYS["6"], "isolate the host and reset the password")["score"] == 10
    assert soc.grade(KEYS["6"], "isolate FIN-WS-0447")["score"] == 0  # under min_words


def test_the_two_desk_rules_and_a_defanged_answer():
    build_soc.HOW_REQUIRED, build_soc.READ_ALLOWED = True, False
    try:
        errs = " | ".join(build_soc.validate(TASKED, "V1-C99"))
    finally:
        build_soc.HOW_REQUIRED, build_soc.READ_ALLOWED = False, True
    assert "read-and-tick is not a step" in errs and "how" in errs, errs
    key = {"kind": "write", "pts": 10, "min_words": 3, "must": [["203.0.113.58"], ["http://bad.example"]]}
    assert soc.grade(key, "Block 203.0.113[.]58 and hxxp://bad[.]example at the proxy")["passed"]
    fill = {"kind": "fill", "pts": 10, "fields": [{"label": "IP", "ans": "203.0.113[.]58"}]}
    assert soc.grade(fill, ["203.0.113.58"])["passed"]


def test_a_wrong_shaped_answer_is_refused_not_scored():
    for key, answer in ((KEYS["2"], "1"), (KEYS["3"], []), (KEYS["4"], ["one"]), (KEYS["5"], {"verdict": "MAYBE"}), (KEYS["6"], "  ")):
        try:
            soc.grade(key, answer)
        except soc.BadAnswer:
            continue
        raise AssertionError(f"{key['kind']} took {answer!r}")


def test_the_api_signs_in_keeps_order_keeps_the_first_answer_and_resets(monkeypatch):
    import tempfile

    os.environ["SOC_DB"] = os.path.join(tempfile.mkdtemp(), "t.db")
    from fastapi.testclient import TestClient

    from app import main

    soc.keys = lambda: {"V1-C99": KEYS}
    soc.content = lambda: {"order": ["V1-C99"], "chapters": {"V1-C99": PUB}}
    # This world is one sample task, with no capstone and no L1 triage exam, so its tier is that task alone. What the
    # SOC 101 certificate needs beside its tasks is tested in test_triage.py.
    monkeypatch.setattr("app.queues.public", lambda: {"order": [], "items": {}, "sets": {}})
    c = TestClient(main.app)

    assert c.get("/me/soc").status_code == 401
    assert c.post("/auth/signup", json={"email": "a@example.com", "name": "A", "password": "short"}).status_code == 422
    token = c.post("/auth/signup", json={"email": "A@example.com", "name": "A", "password": "Long-enough1!"}).json()["access_token"]
    assert c.post("/auth/signup", json={"email": "a@example.com", "name": "A", "password": "Long-enough1!"}).status_code == 409
    assert c.post("/auth/login", json={"email": "a@example.com", "password": "wrong one"}).status_code == 401
    assert c.post("/auth/login", json={"email": "a@example.com", "password": "Long-enough1!"}).status_code == 200
    c.headers["Authorization"] = f"Bearer {token}"
    assert c.get("/me").json().items() >= {"email": "a@example.com", "name": "A", "role": "user"}.items()

    got = c.get("/me/soc/V1-C99").json()
    assert got["results"] == {} and '"why"' not in json.dumps(got)
    assert c.post("/me/soc/V1-C99/step/2", json={"answer": 1}).status_code == 409  # step 1 first
    assert c.post("/me/soc/V1-C99/step/1", json={}).status_code == 200
    assert c.post("/me/soc/V1-C99/step/2", json={"answer": "b"}).status_code == 422
    first = c.post("/me/soc/V1-C99/step/2", json={"answer": 0}).json()
    assert first["result"]["score"] == 0 and first["result"]["reveal"] == {"ans": 1, "why": "w"}
    again = c.post("/me/soc/V1-C99/step/2", json={"answer": 1}).json()  # knowing the key now changes nothing
    assert again["result"]["score"] == 0 and again["result"]["detail"]["answer"] == 0
    assert c.get("/me/soc").json()["chapters"][0]["lab"]["done"] == 2
    assert c.get("/me/soc/NOPE").status_code == 404 and c.post("/me/soc/V1-C99/step/9", json={}).status_code == 404
    # Only a submitted task can be started again, and it cannot be submitted with steps unanswered.
    assert c.post("/me/soc/V1-C99/reset").json() == {"detail": "Submit the task before starting it again."}
    assert c.post("/me/soc/V1-C99/submit").json() == {"detail": "Answer step 3 first"}
    for n, a in list(enumerate(GOOD, 1))[2:]:
        assert c.post(f"/me/soc/V1-C99/step/{n}", json={"answer": a}).status_code == 200
    assert c.get("/me/soc").json()["chapters"][0]["lab"].items() >= {"done": 6, "score": 0, "passed": False, "submitted": False}.items()
    done = c.post("/me/soc/V1-C99/submit").json()
    assert done["submitted_at"] and done["lab"].items() >= {"score": 90.0, "max": 100, "passed": True, "submitted": True}.items()
    assert c.post("/me/soc/V1-C99/step/2", json={"answer": 1}).json() == {"detail": "This task is submitted. Start it again to answer."}
    assert c.post("/me/soc/V1-C99/reset").json() == {"lab": soc.lab_summary("V1-C99", {}), "tries": 1}
    assert c.get("/me/soc/V1-C99").json()["results"] == {}

    # Another learner sees none of it, and ten wrong passwords lock the sign-in.
    other = c.post("/auth/signup", json={"email": "b@example.com", "name": "B", "password": "Long-enough1!"}).json()["access_token"]
    assert c.get("/me/soc", headers={"Authorization": f"Bearer {other}"}).json()["chapters"][0]["tries"] == 0
    for _ in range(10):
        c.post("/auth/login", json={"email": "b@example.com", "password": "nope nope"})
    assert c.post("/auth/login", json={"email": "b@example.com", "password": "Long-enough1!"}).status_code == 429

    # The record, the certificate and its public check, then the settings: name, password, export, delete.
    c.headers["Authorization"] = f"Bearer {other}"
    for n, a in enumerate(GOOD, 1):
        assert c.post(f"/me/soc/V1-C99/step/{n}", json={"answer": a}).status_code == 200
    assert not c.get("/me/record").json()["chapters"][0]["lab"]["passed"] and not c.get("/me/certificates").json()["certificates"][0]["earned"]
    assert c.post("/me/soc/V1-C99/submit").status_code == 200
    rec = c.get("/me/record").json()
    assert rec["chapters"][0]["lab"]["passed"] and rec["chapters"][0]["finished_at"] and len(rec["chapters"][0]["steps"]) == len(GOOD)
    cert = c.get("/me/certificates").json()["certificates"][0]
    assert cert["earned"] and c.get(f"/verify/{cert['id']}").json()["name"] == "B"
    # Another learner's id does not verify. The number is bumped, not swapped for 1: in one pytest process this runs on
    # the database test_api.py has already used, where this learner is not user 2.
    assert c.get("/verify/" + re.sub(r"-(\d+)-", lambda m: f"-{int(m[1]) + 1}-", cert["id"], count=1)).json()["valid"] is False
    assert c.post("/me/profile", json={"name": " Bee "}).json()["name"] == "Bee"
    assert c.post("/me/password", json={"current": "nope", "new": "Another-long1!"}).status_code == 403
    changed = c.post("/me/password", json={"current": "Long-enough1!", "new": "Another-long1!"})
    assert changed.status_code == 200 and c.get("/me").status_code == 401  # the old token died with the old password
    c.headers["Authorization"] = f"Bearer {changed.json()['access_token']}"
    exp = c.get("/me/export").json()
    assert "V1-C99" in exp["answers"] and "pw" not in json.dumps(exp) and '"why"' not in json.dumps(exp)
    assert c.post("/me/delete", json={"email": "a@example.com", "password": "Another-long1!"}).status_code == 422
    assert c.post("/me/delete", json={"email": "b@example.com", "password": "Another-long1!"}).status_code == 200
    assert c.get("/me").status_code == 401 and c.get(f"/verify/{cert['id']}").json()["status"] == "unavailable"


def test_the_guides_practice_item_is_checked_and_never_holds_the_steps_answer():
    """how.try (docs/desk-parity/GUIDE_PATTERN.md): the step's kind of answer on other material, with its own key."""
    card = "Twelve words at least are needed on every card of a guide, so here they are."
    fill = {"kind": "fill", "q": "Copy the process name from this practice line, as it is written.",
            "fields": [{"label": "Process", "key": "excel.exe", "also": ["excel"]}],
            "yes": "Yes, that is the name the practice line gives.", "no": "Read the practice line again: the name ends in exe."}
    judge = {"kind": "verdict", "q": "Judge this practice alert, which is not the one in the step.", "data": ALERT,
             "key": {"verdict": "FP", "escalate": False}, "yes": "Yes, nothing in it happened as the rule assumed.",
             "no": "Look at whether the activity the rule describes took place at all."}

    def how(n, t, on="reading:Cold open"):
        cards = [{"k": "do", "x": card}, {"k": "where", "x": card, "on": on}, {"k": "example", "x": card}, {"k": "you", "x": card}]
        h = {"work": "At work, an analyst copies the facts down before judging the alert.", "cards": cards} | ({"try": t} if t else {})
        return lambda ch: ch["lab"]["steps"][n - 1].update(how=h)

    for ok in (how(4, fill), how(4, fill, "readfirst"), how(4, fill, "tool:queue"), how(5, judge), how(6, {**fill, "kind": "pick", "opt": ["a", "b"], "key": 0})):
        assert _broken(ok) == "", _broken(ok)
    for change, said in (
            (how(4, {**fill, "fields": [{"label": "Process", "key": "winword.exe"}]}), "step 4: how.try gives away the answer"),
            (how(4, {**fill, "no": "Not 4180, that is another line."}), "step 4: how.try gives away the answer"),
            (how(5, {**judge, "key": {"verdict": "TP", "escalate": True}}), "step 5: how.try gives away the answer"),
            (how(4, judge), "step 4 how.try: kind must be the step's own kind"),
            (how(5, {**judge, "data": None}), "an alert block in data"),
            (how(4, {**fill, "fields": []}), "step 4 how.try.fields"),
            (how(4, {**fill, "yes": "Yes."}), "step 4 how.try.yes: 6 to 45 words"),
            (how(4, None, "readfirst"), "step 4 how.cards[1].on"),
            (how(4, fill, "tool:nonsense"), "step 4 how.cards[1].on")):
        assert said in _broken(change), (said, _broken(change))
    # The practice key is public by design; the step's own key still never reaches the learner's copy.
    ch = tasked()
    how(4, fill)(ch), how(5, judge)(ch)
    pub = build_soc.split(ch)[0]
    text = json.dumps(pub)
    for leaked in ('"ans"', '"model"', '"must"', '"accept"', "winword.exe", "4180"):
        assert leaked not in text, leaked
    assert pub["lab"]["steps"][3]["how"]["try"]["fields"][0]["key"] == "excel.exe"
    assert isinstance(pub["lab"]["steps"][4]["how"]["try"]["data"]["alert"].get("fields", []), list)


# ── The typed search (docs/TASKS.md section 8) ───────────────────────────────────────────────────────────────────────

def searched(base: dict = CHAPTER) -> dict:
    """The sample chapter with step 2 turned from a pick into a typed search: same number, same points."""
    ch = json.loads(json.dumps(base))
    rows = [[f"02:{i:02d}", "FS-02" if i % 3 == 0 else "FS-03", "4625" if i % 2 else "4624"] for i in range(12)]
    ch["lab"]["steps"][1] = {"n": 2, "kind": "query", "t": "Find the failed logons on FS-02", "pts": 10,
                             "data": [{"type": "table", "title": "Events", "h": ["time", "host", "event_id"], "r": rows}],
                             "ans": [3, 9], "model": "host:FS-02 AND event_id:4625", "why": "KEYWHY only those two rows are failures on that host."}
    return ch


QPUB, QKEYS = build_soc.split(searched())


def test_a_query_step_is_valid_only_when_its_model_search_returns_its_rows():
    assert build_soc.validate(searched(), "V1-C99") == []

    def broken(change) -> str:
        bad = searched()
        change(bad["lab"]["steps"][1])
        return " | ".join(build_soc.validate(bad, "V1-C99"))

    for change, said in (
            (lambda st: st.update(ans=[3]), "the model search returns rows [3, 9], and ans is [3]"),
            (lambda st: st.update(model="hots:FS-02"), 'model (the model search) cannot be read: There is no field called "hots"'),
            (lambda st: st.pop("model"), "model (the model search) cannot be read"),
            (lambda st: st.update(ans=list(range(12)), model="time:*"), "not the whole table"),
            (lambda st: st.update(ans=[9, 3]), "0-based indexes in order"),
            (lambda st: st["data"][0].update(r=st["data"][0]["r"][:5]), "needs 12 to 60 rows, not 5"),
            (lambda st: st["data"][0].update(h=["Time", "host", "event id"]), "columns are field names"),
            (lambda st: st["data"][0].update(h=["time", "host", "Host"]), "columns are field names"),
            (lambda st: st.update(data=[]), "needs a table block in data"),
            (lambda st: st.pop("why"), "step 2: missing why")):
        assert said in broken(change), (said, broken(change))


def test_a_query_steps_key_never_reaches_the_learner_and_its_search_is_not_in_the_help():
    text = json.dumps(QPUB)
    for leaked in ('"ans"', '"why"', '"model"', "host:FS-02", "KEYWHY"):
        assert leaked not in text, leaked
    assert QKEYS["2"] == {"kind": "query", "pts": 10, "ans": [3, 9], "model": "host:FS-02 AND event_id:4625", "why": QKEYS["2"]["why"]}
    assert soc.reveal(QKEYS["2"]).keys() == {"ans", "why", "model"}

    def planted(text: str) -> str:
        bad = tasked(searched())
        bad["lab"]["steps"][1]["help"]["h3"] = text
        return " | ".join(build_soc.validate(bad, "V1-C99"))

    assert planted("Join two terms with AND, the way status:403 AND method:POST does on a proxy log.") == ""
    assert "step 2: help.h3 gives away the answer (a term of the model search: 'event_id:4625')" in planted("Type event_id:4625 and one more term.")
    assert "the model search" in planted("Type host:FS-02 AND event_id:4625 in the bar.")
    # A practice item for a query step is a pick, like a write step's.
    card = "Twelve words at least are needed on every card of a guide, so here they are."
    bad = tasked(searched())
    bad["lab"]["steps"][1]["how"] = {
        "work": "At work, an analyst types the search and reads the rows it returns.",
        "cards": [{"k": "do", "x": card}, {"k": "where", "x": card, "on": "data:0"}, {"k": "example", "x": card}, {"k": "you", "x": card}],
        "try": {"kind": "pick", "q": "Which of these searches returns only the denied requests?", "opt": ["status:403", "status>403"], "key": 0,
                "yes": "Yes, a colon asks for exactly that value.", "no": "A greater-than sign asks for larger numbers, not that one."}}
    assert build_soc.validate(bad, "V1-C99") == []


def test_a_typed_search_is_marked_on_the_rows_it_returns_and_an_unreadable_one_is_refused():
    real = soc.keys, soc.content
    soc.keys, soc.content = (lambda: {"V1-C99": QKEYS}), (lambda: {"order": ["V1-C99"], "chapters": {"V1-C99": QPUB}})
    try:
        key = QKEYS["2"]
        assert soc.grade(key, "host:FS-02 AND event_id:4625") == {"score": 10.0, "passed": True, "detail": {"answer": "host:FS-02 AND event_id:4625", "rows": [3, 9]}}
        # Marked on the rows, not on the wording: another search that returns the same two rows passes.
        assert soc.grade(key, 'event_id:4625   host:"fs-02"')["passed"] and soc.grade(key, "time:02:03 OR time:02:09")["passed"]
        wrong = soc.grade(key, "host:FS-02")
        assert wrong == {"score": 0.0, "passed": False, "detail": {"answer": "host:FS-02", "rows": [0, 3, 6, 9]}}
        for bad in ("hots:FS-02", "host:FS-02 AND", "", "x" * 400, 3, None, ["host:FS-02"]):
            try:
                soc.grade(key, bad)
            except soc.BadAnswer as x:
                assert "Traceback" not in str(x) and str(x)
                continue
            raise AssertionError(f"a search that cannot be read was marked: {bad!r}")
        assert soc.lab_summary("V1-C99", {})["max"] == 100  # the task is worth what it was
    finally:
        soc.keys, soc.content = real


def test_the_search_bar_runs_as_often_as_asked_and_an_answer_from_before_the_change_is_kept(monkeypatch):
    import tempfile

    os.environ.setdefault("SOC_DB", os.path.join(tempfile.mkdtemp(), "t.db"))  # run alone, it must not open the real database
    from fastapi.testclient import TestClient

    from app import main

    monkeypatch.setattr("app.queues.public", lambda: {"order": [], "items": {}, "sets": {}})
    soc.keys = lambda: {"V1-C99": KEYS}
    soc.content = lambda: {"order": ["V1-C99"], "chapters": {"V1-C99": PUB}}
    c = TestClient(main.app)
    c.headers["Authorization"] = "Bearer " + c.post("/auth/signup", json={"email": "q@example.com", "name": "Q", "password": "Long-enough1!"}).json()["access_token"]
    run = lambda n, q: c.post(f"/me/soc/V1-C99/step/{n}/run", json={"q": q})  # noqa: E731
    # Before the change: step 2 is a pick, answered wrongly. There is nothing to search on a pick.
    assert c.post("/me/soc/V1-C99/step/1", json={}).status_code == 200
    assert c.post("/me/soc/V1-C99/step/2", json={"answer": 0}).json()["result"]["score"] == 0
    assert run(2, "host:FS-02").status_code == 404
    old = c.get("/me/soc/V1-C99").json()["results"]["2"]
    # The step becomes a typed search. The stored row is not re-marked, the task is worth the same, and the next step is open.
    soc.keys = lambda: {"V1-C99": QKEYS}
    soc.content = lambda: {"order": ["V1-C99"], "chapters": {"V1-C99": QPUB}}
    got = c.get("/me/soc/V1-C99").json()
    kept = got["results"]["2"]
    assert {k: kept[k] for k in ("score", "passed", "detail", "at")} == {k: old[k] for k in ("score", "passed", "detail", "at")}
    assert kept["reveal"] == soc.reveal(QKEYS["2"]) and got["lab"]["max"] == 100 and got["lab"]["done"] == 2
    assert c.post("/me/soc/V1-C99/step/2", json={"answer": "host:FS-02 AND event_id:4625"}).json()["result"]["score"] == 0  # the first answer stands
    assert c.post("/me/soc/V1-C99/step/3", json={"answer": [0, 2]}).status_code == 200
    # Running a search records nothing and returns row numbers and a count, never the key.
    assert run(2, "host:fs-02 event_id:4625").json() == {"rows": [3, 9], "total": 12, "error": None}
    assert run(2, "hots:FS-02").json() == {"rows": [], "total": 12, "error": 'There is no field called "hots". This table has: time, host, event_id. '
                                           "To search for a value with a colon or an equals sign in it, put it in double quotes."}
    assert run(3, "host:FS-02").status_code == 404 and run(99, "x").status_code == 404 and c.post("/me/soc/NOPE/step/2/run", json={"q": "x"}).status_code == 404
    assert c.post("/me/soc/V1-C99/step/2/run", json={}).status_code == 422 and TestClient(main.app).post("/me/soc/V1-C99/step/2/run", json={"q": "x"}).status_code == 401

    # A new learner on the new step: an unreadable search is refused and not recorded, a wrong one scores nothing and
    # shows the rows, and the key arrives only with the recorded answer.
    c.headers["Authorization"] = "Bearer " + c.post("/auth/signup", json={"email": "q2@example.com", "name": "Q2", "password": "Long-enough1!"}).json()["access_token"]
    assert '"model"' not in json.dumps(c.get("/me/soc/V1-C99").json()) and "KEYWHY" not in json.dumps(c.get("/me/soc/V1-C99").json())
    assert c.post("/me/soc/V1-C99/step/1", json={}).status_code == 200
    refused = c.post("/me/soc/V1-C99/step/2", json={"answer": "(host:FS-02"})
    assert refused.status_code == 422 and refused.json() == {"detail": "A bracket is opened and never closed."}
    assert "2" not in c.get("/me/soc/V1-C99").json()["results"]
    first = c.post("/me/soc/V1-C99/step/2", json={"answer": "event_id:4625 AND host:FS-02"}).json()["result"]
    assert first["score"] == 10 and first["detail"]["rows"] == [3, 9] and first["reveal"]["model"] == "host:FS-02 AND event_id:4625"
    # The limit: a minute's worth of searches, then a plain refusal.
    codes = [run(2, "host:FS-02").status_code for _ in range(61)]
    assert codes[0] == 200 and codes[-1] == 429


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):  # the API test goes last: it replaces soc.keys and soc.content
            fn()
            print(f"ok  {name}")
