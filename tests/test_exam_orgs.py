"""The capstone and the L1 exam at the learner's own clients (docs/orgs/EXAM_ORGS_PLAN.md; build_queues.VERSIONS, queues._yours).

Three parts: the server on test_orgs.py's sample pool, the build on a made-up set in a scratch folder, and the real
versions, which are skipped until they are built (build_queues.OWN_CLIENTS). Run: python -m pytest tests/test_exam_orgs.py -q
"""
import json
import re

import pytest

from test_api import c, settings  # noqa: I001  (sets the temp database before the app loads)

import build_queues as b
import test_orgs as world
from app import orgs, queues
from test_orgs import KEYS as OLD_KEYS, REAL_KEYS, REAL_PUB, clean, learner, right, rows, seed, store
from test_triage import HAND, send, start

PAIRS = [(x, y) for x in ("cloudtech", "ess", "amn") for y in ("metro", "learntech")]
WHO = {"cloudtech": ("C", "TQ1"), "ess": ("E", "TQ1E"), "amn": ("M", "TQ1M"), "metro": ("U", "TQ2"), "learntech": ("L", "TQ2L")}
OWN = {base: {t: base + WHO[t][0] for t in WHO if base + WHO[t][0] in b.VERSIONS} for base in (*b.CAP, "L1A", "L1B")}


def sample_version(base: str, sid: str, verdicts: str, client: str, hand: dict | None = None) -> dict:
    """A sample set with the references of `base`, as every client's version has, and text of its own."""
    s = json.loads(json.dumps(seed(base, verdicts, hand)).replace("WHY-", f"WHY-{sid}-").replace("EVID-", f"EVID-{sid}-").replace("TOLD-", f"TOLD-{sid}-").replace('"alert ', f'"{sid} alert '))
    return s | {"id": sid, "client": world.SEEDS[client]["client"]}


SHAPE = {"CAP1": "TBF", "CAP2": "BTB", "CAP3": "BBT", "L1A": "T" + "B" * 9, "L1B": "B" * 10}
SEEDS = world.SEEDS | {"CAP2R2": sample_version("CAP2", "CAP2R2", "BTB", "CAP2", HAND)} | {
    sid: sample_version(base, sid, SHAPE[base], WHO[t][1], HAND if base in b.CAP else None) for base, o in OWN.items() for t, sid in o.items()}
ITEMS = json.loads(json.dumps(world.ITEMS))
for _p in (p for q in ITEMS[2:] for p in q["parts"]):
    _p["own"] = [OWN[s] for s in _p["sets"]]
ITEMS[2]["parts"][1]["now"] = ["CAP2R2"]
PUB, KEYS = b.split(SEEDS, ITEMS, world.SLOTS)


@pytest.fixture(autouse=True)
def sample(monkeypatch):
    monkeypatch.setattr(queues, "public", lambda: PUB)
    monkeypatch.setattr(queues, "keys", lambda: KEYS)
    monkeypatch.setattr(settings, "unlock_all_tasks", True)


def full_note(sid: str, keys: dict) -> str:
    return " ".join(g[0] for g in keys[sid]["note"]["must"]) + " word" * 40


def walk(a: str, y: str, keys: dict, pub: dict, own: dict) -> None:
    """One learner of the pair sits the exam and the capstone with a full key."""
    h, _, uid = learner(a, y, orgs.pool_of(pub))
    others = [s for o in own.values() for t, s in o.items() if t not in (a, y)]
    name = pub["sets"][own["CAP1"][a]]["client"]["name"]
    first = c.post("/me/queues/L1/start", headers=h)
    p = first.json()["paper"]
    assert [s["id"] for s in p["sets"]] == [own["L1A"][a], own["L1B"][y]] and [s["client"]["tenant"] for s in p["sets"]] == [a, y]
    clean([first, *(c.get(u, headers=h) for u in ("/me/queues", "/me/queues/L1", "/me/soc"))], keys, others, pub)
    rev = send(h, p, right(p, keys), "L1").json()["review"]
    assert (rev["score"], rev["right"], rev["passed"], rev["missed"]) == (100, rev["total"], True, []), (a, y)
    first = c.post("/me/queues/CAP/start", headers=h)
    p = first.json()["paper"]
    assert first.json()["queue"]["title"].endswith(f" at {name}")
    for day in b.CAP:
        got = c.get("/me/queues/CAP", headers=h)
        p = got.json()["paper"]
        assert [s["id"] for s in p["sets"]] == [own[day][a]] and p["sets"][0]["client"]["tenant"] == a
        clean([got], keys, others, pub)
        assert not [w for w in ("GlobalConnect", "Apex Software", "Strategic Advisory") if w in got.text], (a, y, day)
        r = send(h, p, right(p, keys), "CAP", note=full_note(own[day][a], keys))
        assert r.status_code == 200, r.text
    rev = r.json()["review"]
    assert (rev["score"], rev["passed"], rev["held"], [x["note"]["note_points"] for x in rev["parts"]]) == (100, True, None, [500] * 3), (a, y)
    assert [s["day"] for s in rev["story"]] == [1, 2, 3]
    # All three days were written into the attempt when it started, so the client cannot change in the middle of the shift.
    assert {k: json.loads(d)["sets"] for k, _, _, d, _ in rows(uid)} == {
        "CAP#1": {str(n): [own[day][a]] for n, day in enumerate(b.CAP, 1)}, "L1#1": {"1": [own["L1A"][a], own["L1B"][y]]}}


# ── The server ───────────────────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("a,y", PAIRS)
def test_every_pair_sits_the_exam_and_the_capstone_at_its_own_two_clients(a, y):
    walk(a, y, KEYS, PUB, OWN)


def test_an_old_attempt_keeps_its_old_sets_and_the_next_one_is_at_the_learners_client():
    h, _, uid = learner("amn", "metro")
    # A finished exam from before attempts wrote their sets, and a capstone started on the second editions.
    answers = {ref: [k["k_verdict"], k["k_priority"], k["k_cause"]] for s in ("L1A", "L1B") for ref, k in OLD_KEYS[s]["alerts"].items()}
    m = queues.mark(ITEMS[3]["parts"][0], ["L1A", "L1B"], answers) | {"at": 1.0}
    store(uid, "L1#1", {"rules": 3, "parts": {"1": m}, "at": 1.0} | {f: m[f] for f in ("points", "max", "right", "total", "hostile", "cause", "missed")}, 100, 1)
    store(uid, "CAP#1", {"rules": 3, "sets": {"1": ["CAP1"], "2": ["CAP2R2"], "3": ["CAP3"]}, "draft": {"answers": {"CAP1-01": ["TP", None, None]}, "note": ""}})
    before = rows(uid)
    rev = c.get("/me/queues/L1/attempts/1", headers=h).json()["review"]
    assert [s["id"] for s in rev["parts"][0]["sets"]] == ["L1A", "L1B"] and (rev["score"], rev["passed"], rev["rekeyed"]) == (100, True, False)
    got = c.get("/me/queues/CAP", headers=h).json()
    assert got["paper"]["sets"][0]["id"] == "CAP1" and got["queue"]["title"] == "Capstone"  # not named after a client it is not at
    assert rows(uid) == before  # reading writes nothing
    for day in ("CAP1", "CAP2R2", "CAP3"):
        p = start(h, "CAP")
        assert p["sets"][0]["id"] == day
        r = send(h, p, right(p, KEYS), "CAP", note=full_note(day, KEYS))
    assert r.json()["review"]["score"] == 100
    assert [s["id"] for s in start(h, "CAP")["sets"]] == ["CAP1M"] and [s["id"] for s in start(h, "L1")["sets"]] == ["L1AM", "L1BU"]
    q = {x["id"]: x for x in c.get("/me/queues", headers=h).json()["queues"]}
    assert q["CAP"]["attempts_left"] == q["L1"]["attempts_left"] == 1 and q["CAP"]["title"] == f"Capstone at {world.NAMES['TQ1M']}"
    # The certificate and the CV read the plain title.
    from app import programme
    from test_api import raw
    con = raw()
    assert {x["title"] for x in programme.assessments(con, uid)} == {"Capstone", "L1 triage exam"}
    con.close()


def test_an_untouched_capstone_from_before_moves_to_the_learners_client():
    h, _, uid = learner("amn", "metro")
    old = {"1": ["CAP1"], "2": ["CAP2R2"], "3": ["CAP3"]}
    store(uid, "CAP#1", {"rules": 3, "sets": old, "draft": {"answers": {"CAP1-01": [None, None, None]}, "note": ""}})
    q = next(x for x in c.get("/me/queues", headers=h).json()["queues"] if x["id"] == "CAP")
    assert q["title"] == f"Capstone at {world.NAMES['TQ1M']}" and q["live"]["part"] == 1
    for day in b.CAP:
        p = start(h, "CAP")
        assert (p["attempt"], p["sets"][0]["id"]) == (1, day + "M")
        r = send(h, p, right(p, KEYS), "CAP", note=full_note(day + "M", KEYS))
    assert r.json()["review"]["score"] == 100
    assert json.loads(rows(uid)[0][3])["sets"] == {str(n): [day + "M"] for n, day in enumerate(b.CAP, 1)}


def test_split_refuses_an_own_list_that_is_short_of_a_client_or_names_the_wrong_one():
    for change in (lambda o: o.pop("amn"), lambda o: o.update(amn=o["ess"])):
        bad = json.loads(json.dumps(ITEMS))
        change(bad[2]["parts"][0]["own"][0])
        with pytest.raises(AssertionError, match="own"):
            b.split(SEEDS, bad, world.SLOTS)


def test_every_client_that_can_be_drawn_has_a_version_of_every_set():
    pool = {slot: [b.SETS[s][0][3:-3] for s in ids] for slot, ids in b.SLOTS.items()}
    for base, slot in (*((d, "A") for d in b.CAP), ("L1A", "A"), ("L1B", "B")):
        assert sorted(b.own([base])[0]) == sorted(pool[slot]), base
    assert len(b.VERSIONS) == 14 and {was for was, _, _ in b.VERSIONS.values()} == {"CAP1", "CAP2R2", "CAP3R2", "L1AR2", "L1BR2"}


# ── The build, on a made-up set of three alerts ──────────────────────────────────────────────────────────────────────

ESS = "enterprise-shared-services-group"
TIMES = ("2027-01-18T02:00:00.000+0000", "2027-01-18T03:00:00.000+0000", "2027-01-18T04:00:00.000+0000")
IDS = ("1800237600.1", "1800241200.2", "1800244800.3")


def logon(n: int, host: str, user: str) -> dict:
    return {"timestamp": TIMES[n], "rule": {"level": 3, "description": "Windows Logon Success", "id": "60106", "mitre": {"id": ["T1078"]}, "firedtimes": 1, "mail": False,
                                            "groups": ["windows", "windows_security", "authentication_success"]},
            "agent": {"id": "014", "name": host, "ip": "10.1.30.31", "labels": {"tenant": "cloudtech-solutions-enterprise"}}, "manager": {"name": "wazuh-range-01"}, "id": IDS[n],
            "decoder": {"name": "windows_eventchannel"}, "location": "EventChannel",
            "data": {"win": {"system": {"computer": f"{host}.corp.cloudtech.example"}, "eventdata": {"targetUserName": user, "workstationName": host.upper(), "ipAddress": "203.0.113.90"}}}}


def dns(product: str, field: str, block: int, host: str, **more) -> dict:
    rec = {"integration": product, field: {"query": "files.lakeshore.example", "client": host}}
    return {"rule": {"level": 3, "description": f"{product}: DNS query.", "id": str(block + 1), "firedtimes": 1, "mail": False, "groups": [product, "network"]},
            "agent": {"name": "blr-apicol-01"}, "full_log": json.dumps(rec), "decoder": {"name": "json"}, "data": rec, "location": f"/var/log/integrations/{product}.json"} | more


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """tools/range/out, _seed and the term files, all in the test's own folder. The prompts and the checker are the real ones."""
    if not (b.RANGE / "prompts").is_dir():
        pytest.skip("tools/range is not here (a deployed backend has no tools/)")
    checker, prompts = b.RANGE / "check_alerts.py", b.RANGE / "prompts"
    alerts = [logon(0, "ber-fs-01", "maria.santos"),
              dns("infoblox-nios-ddi", "infoblox_nios_ddi", 104960, "10.1.30.31", timestamp=TIMES[1], id=IDS[1], manager={"name": "wazuh-range-01"},
                  agent={"id": "005", "name": "ber-apicol-01", "ip": "10.1.0.11", "labels": {"tenant": "cloudtech-solutions-enterprise"}}),
              logon(2, "ber-fs-01", "svc_backup")]
    calls = [("TP", "P1", "hostile", 1), ("BTP", "P4", "business_normal", None), ("FP", "P4", "noisy_rule", None)]
    key = [{"id": i, "verdict": v, "priority": p, "cause": cs, "chain_step": st, "reason": f"Seen on BER-FS-01 at CloudTech, {n}.", "evidence": "ipAddress=203.0.113.90"}
           for n, (i, (v, p, cs, st)) in enumerate(zip(IDS, calls))]
    out = tmp_path / "range" / "out" / "CAP1C"
    out.mkdir(parents=True)
    (out / "alerts.ndjson").write_text("".join(json.dumps(a) + "\n" for a in alerts), encoding="utf-8")
    (out / "key.json").write_text(json.dumps({"alerts": key, "handover": {"hosts": ["ber-fs-01"], "users": ["maria.santos"], "watch": ["203.0.113.90", "ber-fs-01", "svc_backup"]}}), encoding="utf-8")
    (out / "story.json").write_text(json.dumps({"title": "Day one at CloudTech", "events": {"CAP1-01": "The attacker signs in to ber-fs-01."}}), encoding="utf-8")
    (tmp_path / "orgs").mkdir()
    (tmp_path / "orgs" / "clients.json").write_text((orgs.ORGS / "clients.json").read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "range" / "prompts").mkdir()
    for f in prompts.glob("*.md"):
        (tmp_path / "range" / "prompts" / f.name).write_bytes(f.read_bytes())
    (tmp_path / "range" / "check_alerts.py").write_bytes(checker.read_bytes())
    monkeypatch.setattr(b, "RANGE", tmp_path / "range")
    monkeypatch.setattr(orgs, "ORGS", tmp_path / "orgs")
    monkeypatch.setattr(b, "ALL", b.ALL | {v: (b.ALL[v][0], 3, None) for v in ("CAP1C", "CAP1E")})
    return tmp_path


NATIVE: dict = {}


def put(folder, terms: dict, bodies: dict | None) -> tuple[dict | None, str]:
    """(CAP1E made from the made-up CAP1C, its problems in one string)."""
    (folder / "orgs" / "CAP.json").write_text(json.dumps({"native": "cloudtech-solutions-enterprise", "terms": {k: {ESS: v} for k, v in terms.items()}}), encoding="utf-8")
    orgs._load.cache_clear()
    to = folder / "range" / "out" / "CAP1E"
    to.mkdir(exist_ok=True)
    (to / "bodies.json").write_text(json.dumps(bodies or {}), encoding="utf-8")
    native = NATIVE.get(folder)
    if not native:
        native, errs = b.read("CAP1C", {})
        assert errs == []
        NATIVE[folder] = native
    got, errs = b.read("CAP1E", {"CAP1C": native})
    if got:
        cards = [b.card(p.read_text(encoding="utf-8")) for p in sorted((b.RANGE / "prompts").glob("*.md"))]
        errs = errs + b.kept(got, native | {"id": "CAP1"}, cards)
    return got, " | ".join(errs)


TERMS = {"ber-fs-01": "blr-fs-01", "ber-apicol-01": "blr-apicol-01", "10.1.30.31": "10.17.30.31", "corp.cloudtech.example": "corp.enterprise.example", "CloudTech": "Shared Services"}


def test_a_version_is_the_native_set_under_the_clients_names_with_its_own_bodies(folder):
    body = {"CAP1-02": {"alert": dns("bluecat-ddi", "bluecat_ddi", 101140, "10.17.30.31"), "reason": "An ordinary lookup.", "evidence": "query=files.lakeshore.example"}}
    got, errs = put(folder, TERMS, body)
    assert errs == ""
    native = b.read("CAP1C", {})[0]
    one, two, _ = (x["alert"] for x in got["alerts"])
    assert [x["ref"] for x in got["alerts"]] == ["CAP1-01", "CAP1-02", "CAP1-03"] and got["client"]["tenant"] == ESS
    assert one["agent"] == {"id": "014", "name": "blr-fs-01", "ip": "10.17.30.31", "labels": {"tenant": ESS}}
    assert one["data"]["win"]["system"]["computer"] == "blr-fs-01.corp.enterprise.example" and one["data"]["win"]["eventdata"]["workstationName"] == "BLR-FS-01"
    # The body's own words, the released id, time and manager, and the agent from the card.
    assert (two["rule"]["id"], two["id"], two["timestamp"], two["manager"], two["agent"]["id"], two["agent"]["ip"]) == ("101141", IDS[1], TIMES[1], {"name": "wazuh-range-01"}, "005", "10.17.0.11")
    assert [{f: k[f] for f in ("id", *b.FIXED)} for k in got["key"].values()] == [{f: k[f] for f in ("id", *b.FIXED)} for k in native["key"].values()]
    assert got["key"]["CAP1-01"]["reason"] == "Seen on BLR-FS-01 at Shared Services, 0." and got["key"]["CAP1-02"]["reason"] == "An ordinary lookup."
    assert got["handover"]["hosts"] == ["blr-fs-01"] and got["story"] == {"title": "Day one at Shared Services", "events": {"CAP1-01": "The attacker signs in to blr-fs-01."}}
    assert got["client"]["devices"][-1]["ip"] == "10.17.7.24"  # this client's own scanner


def test_a_version_that_is_not_right_is_refused_with_the_alert_named(folder):
    body = {"CAP1-02": {"alert": dns("bluecat-ddi", "bluecat_ddi", 101140, "10.17.30.31"), "reason": "An ordinary lookup.", "evidence": "query=files.lakeshore.example"}}
    say = lambda terms=TERMS, bodies=body: put(folder, terms, bodies)[1]  # noqa: E731
    drop = lambda t: {k: v for k, v in TERMS.items() if k != t}  # noqa: E731
    assert "line 2: custom rule 104961 is not in this client's stack" in say(bodies=None)  # the product is not this client's
    assert "agent 'ber-fs-01' is not on the card" in say(drop("ber-fs-01")) and "CAP1-01: names another client: 'ber-fs-01'" in say(drop("ber-fs-01"))
    assert "names another client: 'CloudTech'" in say(drop("CloudTech"))
    wrong = json.loads(json.dumps(body).replace("10.17.30.31", "10.1.30.31"))
    assert "line 2: 10.1.30.31 is outside the client's network" in say(bodies=wrong) and "CAP1-02: names another client: '10.1.30.31'" in say(bodies=wrong)
    assert "does not read back" in say(TERMS | {"svc_backup": "maria.santos"})
    # A body never carries a call, an id or a time, and brings its own explanation.
    for change, want in ((lambda x: x.update(verdict="TP"), "never changes"), (lambda x: x["alert"].update(id="1.2"), "no id, timestamp or manager"),
                         (lambda x: x.pop("evidence"), "its own reason and evidence"), (lambda x: x.update(story="A lie."), "no line in the story"),
                         (lambda x: x["alert"]["data"].update(integration="other"), "do not hold the same record")):
        bad = json.loads(json.dumps(body))
        change(bad["CAP1-02"])
        assert want in say(bodies=bad), want
    assert "not a reference" in say(bodies={"CAP1-09": {"reason": "x"}})
    assert "names another client" in say({})
    # The calls are the released set's: any one changed is found.
    got = put(folder, TERMS, body)[0]
    released = b.read("CAP1C", {})[0] | {"id": "CAP1"}
    for f, v in (("verdict", "BTP"), ("priority", "P2"), ("cause", "scanner"), ("step", None)):
        bad = json.loads(json.dumps(got))
        bad["key"]["CAP1-01"][f] = v
        assert f"CAP1-01: {f} is" in " ".join(b.kept(bad, released, []))
    bad = json.loads(json.dumps(got))
    bad["alerts"][0]["alert"]["timestamp"] = TIMES[1]
    assert "CAP1-01: timestamp is" in " ".join(b.kept(bad, released, []))
    # A hostile address the client's learners have met in practice.
    met = {"id": "TQ1E", "client": {"tenant": ESS}, "alerts": [{"ref": "x", "alert": {"src": "203.0.113.90"}}], "key": {"x": {"verdict": "BTP"}}}
    assert "203.0.113.90 is in the client's practice set TQ1E" in b.clash(got | {"key": got["key"] | {"CAP1-03": got["key"]["CAP1-01"]}}, [met])[0][0]
    assert b.clash(got, [met | {"client": {"tenant": "somebody-else"}}]) == ([], [])
    # The same address at the education client the learner may be paired with, and a field no Wazuh alert has.
    other = {"id": "TQ2", "client": {"tenant": "metropolitan-research-university"}, "alerts": met["alerts"], "key": {"x": {"verdict": "TP"}}}
    assert "203.0.113.90 is in CAP1E and in TQ2" in b.shared({"CAP1E": got, "TQ2": other})[0]
    bad = json.loads(json.dumps(got))
    bad["alerts"][0]["alert"]["no_mitre"] = True
    assert "CAP1-01: 'no_mitre' is not a field" in " ".join(b.kept(bad, released, []))


def test_the_check_writes_to_its_own_folder_and_nowhere_else(folder, monkeypatch, capsys):
    before = {p: p.stat().st_mtime_ns for p in b.SEED.rglob("*.json")}
    assert b.check(["CAP1C"], folder / "to") == 1  # three made-up alerts are not the released forty
    assert "CAP1C: the references are not those of CAP1" in capsys.readouterr().out
    assert sorted(p.name for p in (folder / "to").iterdir()) == ["CAP1C.json", "CAP1C.ndjson"]
    assert b.check(["NOPE"], folder / "to") == 1
    assert {p: p.stat().st_mtime_ns for p in b.SEED.rglob("*.json")} == before


def test_the_second_priority_of_the_changed_alert_goes_with_every_version(monkeypatch):
    one = json.loads(json.dumps(SEEDS["CAP2E"]))
    one["key"]["CAP2-02"]["priority"] = "P2"
    monkeypatch.setitem(b.EDITIONS, "CAP2R2", ("CAP2", "CAP2-02"))
    keys = b.split(SEEDS | {"CAP2E": one}, ITEMS, world.SLOTS)[1]
    assert keys["CAP2E"]["alerts"]["CAP2-02"]["k_also"] == "P1" and "k_also" not in json.dumps(keys["CAP1E"])


# ── The real versions ────────────────────────────────────────────────────────────────────────────────────────────────

REAL = {v: b.SEED / "soc" / "queues" / f"{v}.json" for v in b.VERSIONS}
built = pytest.mark.skipif(not b.OWN_CLIENTS or not all(p.exists() for p in REAL.values()), reason="the exam is not built at the learners' own clients yet (build_queues.OWN_CLIENTS)")


@built
def test_the_real_versions_keep_every_call_and_name_no_other_client():
    seeds = {s: json.loads((b.SEED / "soc" / "queues" / f"{s}.json").read_text(encoding="utf-8")) for s in b.SETS}
    assert {v: b.validate(seeds[v]) for v in b.VERSIONS} == {v: [] for v in b.VERSIONS} and b.cross(seeds) == []
    assert [q["parts"][0]["own"] for q in REAL_PUB["items"].values() if not q["slot"]] == [b.own(["CAP1"]), b.own(["L1A", "L1B"])]


@built
def test_the_second_priority_is_on_these_alerts_and_no_others():
    early = {"CAP1-10", "L1A-11", "CAP2-25", "CAP3-20", "L1B-16"}  # ALSO_EARLY, and the changed alert of three editions
    got = {v: {r: k["k_also"] for r, k in REAL_KEYS[v]["alerts"].items() if "k_also" in k} for v in b.VERSIONS}
    assert got == {v: {r: "P1" for r in REAL_KEYS[v]["alerts"] if r in early} for v in b.VERSIONS}
    assert not [r for s in ("CAP1", "L1A", "L1AR2") for r, k in REAL_KEYS[s]["alerts"].items() if "k_also" in k]


PEOPLE = re.compile(r"\b([a-z]+\.?[a-z]+)@|\bCORP\\\\+([a-z]+\.?[a-z]+)|\"(?:targetUserName|srcuser|user)\": \"([a-z]+\.?[a-z]+)\"")


def users(seed: dict) -> dict[str, set]:
    """workstation on the client's card -> the people an alert shows on it, by its name or its address."""
    out = {}
    for x in seed["alerts"]:
        t = json.dumps(x["alert"], ensure_ascii=False)
        for a in seed["client"]["agents"]:
            if re.search(r"-(ws|mac)-", a["name"]) and re.search(rf"\b{a['name']}\b|(?<![\d.]){re.escape(a['ip'])}(?!\d)", t, re.I):
                out.setdefault(a["name"], set()).update(p for m in PEOPLE.findall(t) for p in m if p)
    return out


@built
@pytest.mark.parametrize("sid", b.VERSIONS)
def test_a_real_version_does_not_contradict_its_clients_practice(sid):
    """A workstation has the user it has in practice, and the card gives the scan hours of the practice records as well as this set's."""
    seed = json.loads(REAL[sid].read_text(encoding="utf-8"))
    now = next(s for ids in b.SLOTS.values() for s in ids if b.SETS[s][0] == b.VERSIONS[sid][2])
    practice = [json.loads((b.SEED / "soc" / "queues" / f"{s}.json").read_text(encoding="utf-8")) for s in (now, *b.OLDER[now])]
    # The capstone and the exam's first half are one client: a workstation has one user across them too.
    same = [json.loads(REAL[s].read_text(encoding="utf-8")) for s in b.VERSIONS if s != sid and s[-1] == sid[-1]]
    mine = users(seed)
    for other in (*practice, *same):
        for host, who in users(other).items():
            assert not who or not mine.get(host) or who & mine[host], (host, who, mine[host], other["id"])
    scanner = next(d for d in seed["client"]["devices"] if d["host"] == b.SCANNER[sid]["host"])
    for r in practice[0]["client"]["records"]["scanners"]:
        if r["address"] == scanner["ip"]:
            assert re.search(r"\d\d:\d\d to \d\d:\d\d", r["schedule"])[0] in scanner["role"]
    assert "UTC" in scanner["role"] and seed["client"]["about"].endswith(b.ALONE)


@built
@pytest.mark.skipif(not (b.RANGE / "out" / "CAP1C").is_dir(), reason="tools/range/out is not here (a deployed backend has no tools/)")
@pytest.mark.parametrize("sid", b.VERSIONS)
def test_a_real_version_is_what_its_folder_builds(sid):
    """check_alerts.py against the client's own prompt, and the swap reading back, are both in read()."""
    native = b.VERSIONS[sid][1]
    seeds = {native: b.read(native, {})[0]}
    seed_now, errs = b.read(sid, seeds)
    assert errs == [] and seed_now == json.loads(REAL[sid].read_text(encoding="utf-8"))


@built
def test_every_real_pair_scores_100_with_a_full_key_at_its_own_two_clients(monkeypatch):
    monkeypatch.setattr(queues, "public", lambda: REAL_PUB)
    monkeypatch.setattr(queues, "keys", lambda: REAL_KEYS)
    own = {base: b.own([base])[0] for base in (*b.CAP, "L1A", "L1B")}
    pool = orgs.pool_of(REAL_PUB)
    for a in pool["A"]:
        for y in pool["B"]:
            walk(a, y, REAL_KEYS, REAL_PUB, own)
