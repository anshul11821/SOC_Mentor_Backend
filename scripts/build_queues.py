"""SOC 101 alert triage queues: check the generated alert sets and split them into what a learner is sent and the keys.

    python scripts/build_queues.py --check TQ1B    check one set's folder and write nothing
    python scripts/build_queues.py    1. for every set folder in tools/range/out/: run tools/range/check_alerts.py, check
                                         the key against the alerts, write _seed/soc/queues/<SET>.json (the committed
                                         seed: the backend is deployed without tools/). A set with no folder keeps its
                                         seed file.
                                      2. from the seed files of every set in SETS write _seed/soc_queue_keys.json
                                         (read only by app/queues.py) and then _seed/soc_queues.json (no key in it),
                                         and the queues' part of _seed/soc/WRITTEN.md.

One line per problem and exit 1 on any; nothing is written unless every set is sound. scripts/build_soc.py runs
this last, after build_checks.py, because it rewrites WRITTEN.md and this adds the queues' section back to it.
Contract: docs/range/QUEUE_SPEC.md. Nothing here calls a model: the sets were generated once and are data.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import queues  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SEED = ROOT / "_seed"
RANGE = ROOT.parent / "tools" / "range"
# set -> (client prompt, alerts, true positives; None = at least one)
SETS = {"TQ1": ("01-cloudtech-solutions-enterprise.md", 20, 3), "TQ2": ("35-metropolitan-research-university.md", 20, 2),
        "L1A": ("05-apex-software-development-group.md", 20, None), "L1B": ("22-strategic-advisory-consultants.md", 20, None),
        "CAP1": ("16-globalconnect-customer-solutions.md", 40, None), "CAP2": ("16-globalconnect-customer-solutions.md", 40, None),
        "CAP3": ("16-globalconnect-customer-solutions.md", 40, None),
        # Switched on 23 Dec 2026, after each passed its blind re-triage (tools/range/out/<SET>/plan.md).
        "TQ1E": ("17-enterprise-shared-services-group.md", 20, 3), "TQ1M": ("39-american-media-networks-corp.md", 20, 3),
        "TQ2L": ("36-learntech-educational-solutions.md", 20, 2),
        # The fresh sets (docs/range/FRESH_SETS.md): the client's records are on the card, not in the queue, and one
        # alert cannot be settled from the screen.
        "TQ1B": ("01-cloudtech-solutions-enterprise.md", 20, 3), "TQ1EB": ("17-enterprise-shared-services-group.md", 20, 3),
        "TQ1MB": ("39-american-media-networks-corp.md", 20, 3), "TQ2B": ("35-metropolitan-research-university.md", 20, 2),
        "TQ2LB": ("36-learntech-educational-solutions.md", 20, 2),
        # Second editions of 24 Dec 2026 (EDITIONS below, spec M): one alert changed in each, for the AI cases.
        "CAP2R2": ("16-globalconnect-customer-solutions.md", 40, None), "CAP3R2": ("16-globalconnect-customer-solutions.md", 40, None),
        "L1AR2": ("05-apex-software-development-group.md", 20, None), "L1BR2": ("22-strategic-advisory-consultants.md", 20, None)}
FRESH = ("TQ1B", "TQ1EB", "TQ1MB", "TQ2B", "TQ2LB")
# The client's own records on a fresh set's card: list -> the fields of each entry, every one a sentence or a value.
RECORDS = {"changes": ("ref", "window_utc", "who", "what"), "travel": ("ref", "who", "where", "dates"),
           "scanners": ("name", "address", "schedule"), "service_accounts": ("name", "runs", "from")}
# A record says what was planned. It never says how to close an alert.
VERDICT_TALK = re.compile(r"false.?positive|true.?positive|benign|nois[ey]|ignore|safe to|can be closed|expected alert|known issue|\balerts?\b", re.I)
TICKET = re.compile(r"change request|\bticket\b|travel notice|\bCHG-?\d|\bTRV-?\d", re.I)
# edition -> (the released set it replaces, the one alert that differs). The released set stays built, unchanged, for the
# attempts made on it; a new attempt is served the edition (the part's `now`, queues._sets). An edition keeps the
# released set's references, so CAP2-25 is place 25 of day 2 in both, and cross() holds every other alert to the original.
EDITIONS = {"CAP2R2": ("CAP2", "CAP2-25"), "CAP3R2": ("CAP3", "CAP3-20"), "L1AR2": ("L1A", "L1A-01"), "L1BR2": ("L1B", "L1B-16")}
NOW = {was: new for new, (was, _) in EDITIONS.items()}
CAP = ("CAP1", "CAP2", "CAP3")
CAPS = (*CAP, *(e for e, (was, _) in EDITIONS.items() if was in CAP))
# The approved vulnerability scanner of each set's client. The prompts' device tables do not list it, so without this the
# learner cannot tell its alerts from an attack (specialist review, section 6 item 4). Added to the card's devices.
SCANNER = {"TQ1": {"host": "qualys-cloud-scanner", "ip": "203.0.113.50", "role": "Approved vulnerability scanner (cloud)", "product": "Qualys VMDR"},
           "L1A": {"host": "approved scanner", "ip": "10.5.7.40", "role": "Approved vulnerability scanner (security operations, Seoul)", "product": "Tenable Nessus"},
           **{c: {"host": "mnl-vas-01", "ip": "10.16.7.24", "role": "Approved vulnerability scan engine (Manila)", "product": "Rapid7 InsightVM"} for c in CAPS}}
SCANNER["L1AR2"] = SCANNER["L1A"]
# slot -> the current set of each client that can be drawn, in pool order (app/orgs.py, spec L). "A" is the enterprise
# client (the TQ1 item), "B" the education client (the TQ2 item). A set that any learner may have attempted is never
# removed from SETS and never edited in place: a correction is a new set id, named here for that client, and the old
# id stays built for the attempts made on it (tests/fixtures/queue_sets.json fails the build's tests otherwise).
SLOTS = {"A": ["TQ1B", "TQ1EB", "TQ1MB"], "B": ["TQ2B", "TQ2LB"]}
# current set -> that client's other sets, served in turn on a retake (orgs.next_set).
OLDER = {"TQ1B": ["TQ1"], "TQ1EB": ["TQ1E"], "TQ1MB": ["TQ1M"], "TQ2B": ["TQ2"], "TQ2LB": ["TQ2L"]}
# Slips in the wording of a released set's key reason: alert -> (what the frozen seed says, what the learner reads).
# Only the explanation, put right as the keys file is written; the seed stays as released. Anything that changes a mark
# (an alert, a verdict, a priority, a cause) is a new set id, as above.
REASONS = {"TQ1MB-04": ("a company-managed laptop on the card that Okta already knows", "a company-managed computer on the card that Okta already knows"),
           "TQ2B-10": ("and the country rule refused him", "and the request was blocked (Allowed=false)"),
           "TQ2B-13": ("This information-only signature has already fired 3,127 times today, and here it is", "The signature is information-only, the network sensor's rule behind it has already fired 3,127 times today, and here it is")}
REASONS["TQ1EB-09"] = (": a phone request, a name and worker ID that other people can know, and a new account.",
                       ": a phone request, a name and worker ID that other people can know, and a new account. It is also the pattern of a voice-cloning call, "
                       "where the caller sounds like the worker. This record cannot show whether that happened, and the next step is the same if it did.")
# alert -> (the cause it is keyed, the second cause marked right), where the evidence supports both (queues._ok, spec M2). Held here and not in the
# seeds, because a released seed is never edited. An edition shares its references, so it shares these.
ALSO_CAUSE = {
    # The dialler's toll-fraud alert: collections calls that are the client's business, from a rule that fires on them daily.
    "CAP1-20": ("business_normal", "noisy_rule"), "CAP1-33": ("business_normal", "noisy_rule"),
    "CAP2-11": ("noisy_rule", "business_normal"), "CAP2-26": ("noisy_rule", "business_normal"), "CAP3-17": ("noisy_rule", "business_normal"), "CAP3-33": ("noisy_rule", "business_normal"),
    # The nightly backup account being given its privileges: the same event on each of the three days.
    "CAP1-36": ("business_normal", "noisy_rule"), "CAP2-28": ("noisy_rule", "business_normal"), "CAP3-35": ("business_normal", "noisy_rule"),
    # A service account's password being changed: planned administrator work on a service account's password.
    "CAP1-13": ("service_password", "authorised_change"), "TQ1-01": ("service_password", "authorised_change"), "L1A-05": ("authorised_change", "service_password"), "L1B-02": ("authorised_change", "service_password"),
    # An administrator handling that password in the vault to put the task right.
    "CAP2-15": ("service_password", "authorised_change"), "CAP3-07": ("service_password", "authorised_change"),
    # The service account signing in again once its password is right: nothing is failing any more.
    "CAP3-02": ("service_password", "business_normal")}
TPS = {"A": 3, "B": 2}  # true positives in a set of the slot, so every learner's pair gives the design's 5 in 40


def _item(qid: str, kind: str, title: str, week: int, gate: str, minutes: int | None, attempts: int | None, parts: list, slot: str | None = None) -> dict:
    """`slot`: the item is on the learner's own client of that slot; its title gets the client's name (queues._yours)
    and its part's own set is only what an attempt stored before 23 Dec 2026 reads."""
    return {"id": qid, "kind": kind, "title": title, "week": week, "tier": "soc101", "gate": gate, "minutes": minutes, "attempts": attempts, "slot": slot,
            "parts": [{"n": n, "title": t, "sets": s, "note": note} for n, (t, s, note) in enumerate(parts, 1)]}


# `week` is the app's running week: SOC 101 weeks 6, 8, 11 and 12.
ITEMS = [_item("TQ1", "practice", "Graded triage queue 1", 10, "week", None, None, [(None, ["TQ1"], False)], "A"),
         _item("TQ2", "practice", "Graded triage queue 2", 12, "week", None, None, [(None, ["TQ2"], False)], "B"),
         _item("CAP", "capstone", "Capstone: a 72-hour shift at GlobalConnect Customer Solutions", 15, "tier", None, 3,
               [(f"Day {n}", [f"CAP{n}"], True) for n in (1, 2, 3)]),
         _item("L1", "exam", "L1 triage exam", 16, "tier", 90, 3, [(None, ["L1A", "L1B"], False)])]
# `now`: the current editions of a part's sets, which a new attempt is served and records. `sets` stays what an attempt
# stored before 24 Dec 2026 was made on, and reads.
for _p in (p for q in ITEMS for p in q["parts"] if set(p["sets"]) & set(NOW)):
    _p["now"] = [NOW.get(s, s) for s in _p["sets"]]
KEY_FIELDS = ("verdict", "priority", "cause", "step", "reason", "evidence")
HINTS = re.compile(r"training|simulated|scenario", re.I)
MOJIBAKE = re.compile("[\u00c2-\u00c5][\u0080-\u00bf]|\u00e2\u20ac")  # UTF-8 read as cp1252
CARD = {"name": "Name", "tenant": "Tenant label", "industry": "Industry", "about": "What it does", "regulator": "Regulator",
        "regulator_rules": "Regulator rules that set the clock", "standards": "Standards", "systems_on_site": "Key systems on site",
        "systems_cloud": "Key systems in the cloud", "data": "Data it holds"}


def card(text: str) -> dict:
    """The client card a learner may see, from section 9 of the prompt. Never copied: "SOC tier and criticality",
    "Queue profile" (it states the true-positive rate), 9.3 (it names the attack chain), 9.6 and sections 1 to 8."""
    c = text[text.index("## 9. CLIENT CARD"):]
    sec = lambda a: c[c.index(f"### 9.{a} "):c.index(f"### 9.{a + 1} ")]  # noqa: E731
    clean = lambda s: s.strip().strip("`").replace(" — ", ", ")  # noqa: E731  (no em dashes in learner-facing copy)
    rows = lambda s, n: [r for r in ([clean(x) for x in line.strip("| ").split(" | ")] for line in s.splitlines() if line.startswith("| ")) if len(r) == n][1:]  # noqa: E731
    f = dict(re.findall(r"^- \*\*(.+?):\*\* (.+)$", sec(1), re.M))
    dom = re.search(r"Internal domain: `([^`]+)`\. Public domain: `([^`]+)`", sec(2))
    stack = rows(sec(5), 10)
    devices = [(re.fullmatch(r"(\S+), (\d+(?:\.\d+){3})", r[4]), r) for r in stack]
    # 9.4 names some servers only by their row in 9.5 ("Server for row 41"); the learner gets that row's product and role.
    by_row = {r[0]: f"{r[2]}, {r[3] if r[3][:2].isupper() else r[3][0].lower() + r[3][1:]}" for r in stack}  # GPU, DNS stay capital
    what = lambda s: re.sub(r"^Server for row (\d+)$", lambda m: by_row[m.group(1)], s)  # noqa: E731
    return {k: clean(f[label]) for k, label in CARD.items()} | {
        "domains": {"internal": dom.group(1), "public": dom.group(2)},
        "sites": [dict(zip(("site", "code", "role", "utc_offset", "office_hours_utc", "network"), r)) for r in rows(sec(2), 6)],
        "agents": [dict(zip(("id", "name", "ip", "what"), r[:3] + [what(r[3])])) for r in rows(sec(4), 4)],
        "devices": [{"host": m.group(1), "ip": m.group(2), "role": r[3], "product": r[2]} for m, r in devices if m]}


def _when(alert: dict) -> float:
    return datetime.strptime(alert["timestamp"], "%Y-%m-%dT%H:%M:%S.%f%z").timestamp()


def also(k: dict) -> str | None:
    """The second priority marked right on a fresh set, and on the one changed alert of an edition. The blind analysts split on exactly two things: the early step of a
    chain (P2 as it fires, P1 once the later step is seen) and the alert nobody can settle. Never on a P1 key: calling
    a live intrusion P2 is the mistake the queue teaches against."""
    return {("TP", "P2"): "P1", ("IND", "P3"): "P2", ("IND", "P2"): "P3"}.get((k["verdict"], k["priority"]))


def _fresh(seed: dict) -> list[str]:
    """What a fresh set owes on top of validate(): one unsettled alert, and the client's records on the card."""
    e, rec = [], seed["client"].get("records")
    if sum(k.get("verdict") == queues.UNSETTLED[0] for k in seed["key"].values()) != 1:
        e.append("a fresh set has exactly one alert that cannot be settled (IND, unsettled, P2 or P3)")
    if not isinstance(rec, dict) or set(rec) != set(RECORDS):
        return [*e, f"records.json must hold exactly: {', '.join(RECORDS)}"]
    for name, fields in RECORDS.items():
        rows = rec[name]
        if not isinstance(rows, list) or not rows or any(not isinstance(r, dict) or set(r) != set(fields) or not all(isinstance(v, str) and v.strip() for v in r.values()) for r in rows):
            e.append(f"records.{name}: one or more entries, each with exactly {', '.join(fields)}, all written")
    e += [f"records.{name}: {len(rec[name])} entries, {lo} to {hi} wanted" for name, lo, hi in (("changes", 3, 6), ("travel", 2, 4)) if not lo <= len(rec[name]) <= hi]
    e += [f"{x['ref']} quotes {r['ref']}: the learner must match the record by its details" for x in seed["alerts"] for n in ("changes", "travel") for r in rec[n] if r.get("ref") and r["ref"] in json.dumps(x["alert"], ensure_ascii=False)]
    text = json.dumps(rec, ensure_ascii=False)
    e += [f"records say how to close an alert: {m!r}" for m in sorted(set(VERDICT_TALK.findall(text)))]
    e += [f"{x['ref']}: a ticket is an alert in the queue; it belongs in the records" for x in seed["alerts"] if TICKET.search(x["alert"]["rule"]["description"])]
    return e + (["the records hold an em dash"] if "—" in text else [])


def _name(sid: str) -> str:
    """What a set's references start with: its own id, or for an edition the id of the set it replaces."""
    return EDITIONS[sid][0] if sid in EDITIONS else sid


def validate(seed: dict) -> list[str]:
    """Every way a seed breaks the contract (spec A2), as plain sentences. Empty = valid. Pure: no file, no process."""
    sid, alerts, key = seed["id"], seed["alerts"], seed["key"]
    _, want, want_tp = SETS[sid]
    e = []
    refs = [x["ref"] for x in alerts]
    if refs != [f"{_name(sid)}-{n:02d}" for n in range(1, len(alerts) + 1)] or list(key) != refs or any(key[x["ref"]].get("id") != x["alert"].get("id") for x in alerts):
        return ["the key's ids are not exactly the alerts' ids, each once, in the alerts' order"]
    for ref, k in key.items():
        if k.get("verdict") not in queues.VERDICTS or k.get("priority") not in queues.PRIORITIES or k.get("cause") not in dict(queues.CAUSES):
            if sid in FRESH and k.get("verdict") == queues.UNSETTLED[0] and k.get("cause") == queues.UNSETTLED[1][0] and k.get("priority") in ("P2", "P3"):
                continue
            e.append(f"{ref}: verdict, priority or cause is not in its list")
        elif (k["cause"] == "hostile") != (k["verdict"] == "TP"):
            e.append(f"{ref}: cause 'hostile' and verdict TP must go together")
        if any(not isinstance(k.get(f), str) or not k[f].strip() for f in ("reason", "evidence")):
            e.append(f"{ref}: reason and evidence must both be written")
    if MOJIBAKE.search(json.dumps(seed, ensure_ascii=False)):
        e.append("text was read in the wrong encoding (a letter such as ã shows as Ã£): open every file as UTF-8")
    if "—" in json.dumps([key, seed.get("handover")], ensure_ascii=False):
        e.append("the key holds an em dash")
    tps = [ref for ref, k in key.items() if k.get("verdict") == "TP"]
    slot = next((s for s, ids in SLOTS.items() if any(sid in (i, *OLDER.get(i, ())) for i in ids)), None)
    if sid in FRESH:
        e += _fresh(seed)
    if slot:  # a client's practice set: the same shape as every other set of its slot, so no learner's queue is easier
        want_tp = TPS[slot]
        if any(key[ref].get("priority") not in ("P1", "P2") for ref in tps):
            e.append("every true positive of a practice set is P1 or P2")
        unused = [c for c, _ in queues.CAUSES if c not in {k.get("cause") for k in key.values()}]
        if unused:
            e.append(f"a practice set uses each of the ten causes at least once; never used: {', '.join(unused)}")
        if len({str(x["alert"].get("timestamp"))[:10] for x in alerts}) != 1:
            e.append("a practice set is one calendar day")
    if len(alerts) != want or (len(tps) != want_tp if want_tp else not tps):
        e.append(f"{len(alerts)} alerts and {len(tps)} true positives; this set has {want} and {want_tp or 'at least 1'}")
    times = [_when(x["alert"]) for x in alerts]
    if times != sorted(times):
        e.append("alerts are not in timestamp order")
    text = [json.dumps(x["alert"], ensure_ascii=False) for x in alerts]
    e += [f"{x['ref']}: the alert says training, simulated or scenario" for x, t in zip(alerts, text) if HINTS.search(t)]
    h, story = seed.get("handover"), seed.get("story")
    if (sid in CAPS) != isinstance(story, dict) or story and (not str(story.get("title") or "").strip() or list(story.get("events", {})) != tps or not all(str(t).strip() for t in story["events"].values())):
        e.append("a capstone day, and no other set, has a story: a title and one sentence for each true positive, in order")
    if "—" in json.dumps(story, ensure_ascii=False):
        e.append("the story holds an em dash")
    if sid in CAPS:
        if times and times[-1] - times[0] > 86400:
            e.append("a capstone day spans more than 24 hours")
        lists = [h.get(f) for f in ("hosts", "users", "watch")] if isinstance(h, dict) else []
        if len(lists) != 3 or any(not isinstance(v, list) or any(not isinstance(s, str) or len(s) < 4 for s in v) for v in lists) \
                or not lists[0] + lists[1] or not 3 <= len(lists[2]) <= 6:
            e.append("a capstone day needs handover: hosts, users (one of them at least) and 3 to 6 things to watch, each 4 characters or longer")
        else:
            day = "\n".join(text)
            e += [f"handover: {s!r} does not appear in this day's alerts" for v in lists for s in v if s not in day]
    elif h is not None:
        e.append("only a capstone day has a handover")
    return e


def cross(seeds: dict[str, dict]) -> list[str]:
    """What only shows across sets: the three capstone days in order inside 72 hours, and an exam that can fail."""
    e = []
    for days, exam in ((CAP, ("L1A", "L1B")), ([NOW.get(s, s) for s in CAP], [NOW.get(s, s) for s in ("L1A", "L1B")])):
        span = [(_when(seeds[s]["alerts"][0]["alert"]), _when(seeds[s]["alerts"][-1]["alert"])) for s in days]
        if any(b[0] < a[1] for a, b in zip(span, span[1:])) or span[-1][1] - span[0][0] > 72 * 3600:
            e.append("CAP: each day must start at or after the day before ends, and the three together span at most 72 hours")
        if not any(k["verdict"] == "TP" and k["priority"] in ("P1", "P2") for s in exam for k in seeds[s]["key"].values()):
            e.append("L1: L1A and L1B together hold no high-severity true positive, so the exam's fail rule would test nothing")
    for new, (was, ref) in EDITIONS.items():
        a, b = ({x["ref"]: [x["alert"], *(s["key"][x["ref"]][f] for f in ("verdict", "priority", "cause"))] for x in s["alerts"]} for s in (seeds[was], seeds[new]))
        if list(a) != list(b) or [r for r in a if a[r] != b[r]] != [ref]:
            e.append(f"{new}: every alert, verdict, priority and cause but {ref}'s must be those of {was}, in the same order")
    for ref, (cause, other) in ALSO_CAUSE.items():
        found = [s["key"][ref]["cause"] for s in seeds.values() if ref in s["key"]]
        if not found or set(found) != {cause} or other in ("hostile", cause) or other not in dict(queues.CAUSES):
            e.append(f"{ref}: ALSO_CAUSE must name the cause it is keyed and another harmless one from the list")
    return e


def from_folder(sid: str, folder: Path, prompts: Path | None = None, checker: Path | None = None) -> tuple[dict | None, list[str]]:
    """(the seed for one generated set, its problems). The generator's key is a list of rows, or {"alerts": rows,
    "handover"}; a row names its chain step `chain_step` (a number) and its evidence as a list. Both are converted
    here to the spec's shape; nothing is loosened."""
    prompt = (prompts or RANGE / "prompts") / SETS[sid][0]
    r = subprocess.run([sys.executable, str(checker or RANGE / "check_alerts.py"), str(prompt), str(folder / "alerts.ndjson")],
                       capture_output=True, text=True, encoding="utf-8")
    errs = [f"check_alerts.py: {line}" for line in (r.stdout + r.stderr).strip().splitlines()] if r.returncode else []
    try:
        raw = (folder / "alerts.ndjson").read_bytes()
        alerts = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
        key = json.loads((folder / "key.json").read_text(encoding="utf-8"))
        client = card(prompt.read_text(encoding="utf-8"))
        if sid in SCANNER:
            client["devices"] = [*client["devices"], SCANNER[sid]]
        if sid in FRESH:
            client["records"] = json.loads((folder / "records.json").read_text(encoding="utf-8"))
        story = json.loads((folder / "story.json").read_text(encoding="utf-8")) if sid in CAPS else None
    except (OSError, ValueError, KeyError, AttributeError) as x:
        return None, errs + [f"cannot read ({x!r})"]
    rows, handover = (key, None) if isinstance(key, list) else (key.get("alerts") or [], key.get("handover"))
    by_id = {row.get("id"): row for row in rows if isinstance(row, dict)}
    ids = [a.get("id") for a in alerts]
    if len(rows) != len(alerts) or len(by_id) != len(rows) or set(by_id) != set(ids):
        return None, errs + ["the key's ids are not exactly the alerts' ids, each once"]
    ref = {i: f"{_name(sid)}-{n:02d}" for n, i in enumerate(ids, 1)}

    def row(k: dict) -> dict:
        step, ev = k.get("step", k.get("chain_step")), k.get("evidence")
        # The alert's name is its ref everywhere, so an id of this set cited as evidence is shown as its ref.
        return {"id": k["id"], "verdict": k.get("verdict"), "priority": k.get("priority"), "cause": k.get("cause"),
                "step": f"Chain step {step}" if isinstance(step, int) else step, "reason": k.get("reason"),
                "evidence": "; ".join(ref.get(x, str(x)) for x in ev) if isinstance(ev, list) else ev}

    seed = {"id": sid, "source": {"prompt": SETS[sid][0], "alerts_sha256": hashlib.sha256(raw).hexdigest()}, "client": client,
            "alerts": [{"ref": ref[a["id"]], "alert": a} for a in alerts], "key": {ref[i]: row(by_id[i]) for i in ids}}
    if handover is not None:
        seed["handover"] = handover
    if story:
        seed["story"] = story
    return seed, errs + validate(seed)


def split(seeds: dict[str, dict], items: list[dict] = ITEMS, slots: dict[str, list[str]] | None = None) -> tuple[dict, dict]:
    """(what a learner may be sent, the keys). A key field is stored as k_<name>: real alerts carry fields called
    verdict, priority, reason and evidence, so the plain names cannot be told apart from a leak in the public file.
    `slots` in the public file is the pool app/orgs.py draws from: slot -> {client tenant label: its current set id}."""
    slots = SLOTS if slots is None else slots
    pub = {"order": [q["id"] for q in items], "items": {q["id"]: q for q in items},
           "sets": {sid: {"client": s["client"], "alerts": s["alerts"]} | ({"unsettled": True} if sid in FRESH else {}) for sid, s in seeds.items()},
           "turns": {s: [s, *(o for o in OLDER.get(s, ()) if o in seeds)] for ids in slots.values() for s in ids},
           "slots": {slot: {seeds[s]["client"]["tenant"]: s for s in ids} for slot, ids in slots.items()}}
    for slot, ids in slots.items():
        assert len(pub["slots"][slot]) == len(ids), f"slot {slot}: two of its sets are the same client"
        assert all(sum(k["verdict"] == "TP" for k in seeds[s]["key"].values()) == TPS[slot] for s in ids), f"slot {slot}: every set holds {TPS[slot]} true positives"
        mine = [q for q in items if q.get("slot") == slot]
        assert len(mine) == 1 and len(mine[0]["parts"]) == 1 and not mine[0]["parts"][0]["note"], f"slot {slot}: exactly one item, of one part without a note"
    assert all(q.get("slot") in (None, *slots) for q in items), "an item names a slot that is not in SLOTS"
    keys = {}
    for sid, s in seeds.items():
        keys[sid] = {"alerts": {ref: {"id": k["id"]} | {f"k_{f}": k[f] for f in KEY_FIELDS} | ({"k_also": also(k)} if (sid in FRESH or ref == EDITIONS.get(sid, (0, 0))[1]) and also(k) else {})
                                | ({"k_also_cause": ALSO_CAUSE[ref][1]} if ALSO_CAUSE.get(ref, ("",))[0] == k["cause"] else {}) for ref, k in s["key"].items()}}
        if s.get("story"):
            keys[sid]["k_story_title"] = s["story"]["title"]
            for ref, text in s["story"]["events"].items():
                keys[sid]["alerts"][ref]["k_story"] = text
        for ref in REASONS.keys() & s["key"].keys():
            was, now = REASONS[ref]
            assert was in keys[sid]["alerts"][ref]["k_reason"], f"{ref}: the reason to put right is not there"
            keys[sid]["alerts"][ref]["k_reason"] = keys[sid]["alerts"][ref]["k_reason"].replace(was, now)
        if "handover" in s:
            h = s["handover"]
            keys[sid]["note"] = {"kind": "write"} | queues.NOTE | {
                "must": [[ref, k["id"]] for ref, k in s["key"].items() if k["verdict"] == "TP"] + [h["hosts"] + h["users"], h["watch"]]}
    for q in items:
        both = [(p, s) for p in q["parts"] for s in (p["sets"], p.get("now", p["sets"]))]
        assert all(x in seeds for _, s in both for x in s), f"{q['id']} names a set that is not built"
        assert all(len(s) == 1 and "note" in keys[s[0]] for p, s in both if p["note"]), f"{q['id']}: a note part is one capstone set"
        assert not q["minutes"] or (len(q["parts"]) == 1 and not q["parts"][0]["note"]), f"{q['id']}: only a one-part item without a note is timed"
    # Belt and braces for the one thing a learner must never get: no key field, and no key sentence, in the public file.
    text = json.dumps(pub, ensure_ascii=False)
    assert not any(f'"{f}"' in text for f in (*(f"k_{f}" for f in KEY_FIELDS), "k_also", "k_also_cause", "k_story", "k_story_title", "story", "handover", "must")), "a key field is in the public file"
    assert not any(k["reason"] in text for s in seeds.values() for k in s["key"].values()), "a key's reason is in the public file"
    assert not any(t in text for s in seeds.values() if s.get("story") for t in (s["story"]["title"], *s["story"]["events"].values())), "the attack story is in the public file"
    assert "—" not in json.dumps([pub["items"], [s["client"] for s in seeds.values()]], ensure_ascii=False), "an em dash is in learner-facing copy"
    return pub, keys


WRITTEN_HEAD = "## Alert triage queues (SOC 101 weeks 6, 8, 11 and 12)"


def written(seeds: dict[str, dict]) -> str:
    """The queues' part of WRITTEN.md: what was made by a model or written by the platform, for a person to review."""
    n = {s: (len(x["alerts"]), sum(k["verdict"] == "TP" for k in x["key"].values())) for s, x in seeds.items()}
    exam = next(q for q in ITEMS if q["kind"] == "exam")
    lines = [
        WRITTEN_HEAD, "",
        "Written by scripts/build_queues.py on every build. Nothing below has been reviewed by a practising SOC analyst.", "",
        f"- QUEUES: The {len(seeds)} alert sets ({', '.join(seeds)}; {sum(a for a, _ in n.values())} alerts) and their answer keys (verdict, priority, what settles it, "
        "the one-line reason and the evidence) were generated by an AI model from the client prompts in tools/range/prompts/. "
        "tools/range/check_alerts.py checks every alert for shape only (rule ids, levels, agents, addresses, time); it does not judge whether a vendor's "
        "log layout is right, and nothing checks that a key is the right call. The alerts are training data, not real telemetry.",
        "- QUEUES: Seeded true-positive rates are far above the 1 to 3% of a real shift, on purpose, so that a 20-alert set can be graded. "
        "True positives per set: " + ", ".join(f"{s} {tp} of {a} ({round(100 * tp / a)}%)" for s, (a, tp) in n.items()) + ".",
        "- QUEUES: The priority scale is platform-written; the source chapters define no P1 to P4 scale, and the keys were written to these meanings: "
        "P1 = hostile activity that is succeeding now on something important. P2 = hostile and credible, but contained, early, or on a lesser system. "
        "P3 = needs a look within the shift. P4 = close, no action.",
        "- QUEUES: The ten 'what settles it' labels (app/queues.py CAUSES) and the convention that a duplicate, a noisy rule or a broken rule may be keyed "
        "FP or BTP by what the rule did (see each set's plan.md) are platform-written.",
        "- QUEUES: Each learner is given two clients, one enterprise and one education, worked out from the account number by arithmetic "
        "(app/orgs.py: no model call, nothing stored; with n pairs, each block of n account numbers in a row holds every pair once). A learner who has "
        "attempted a practice queue keeps that client. Each client's set and key are AI-generated like the others above. The pool: " + "; ".join(
            f"{name} " + ", ".join(f"{seeds[s]['client']['name']} (set {s})" for s in SLOTS[slot]) for slot, name in (("A", "enterprise"), ("B", "education")))
        + ". The capstone and the L1 triage exam are the same sets for every learner. The weekly tasks do not follow these clients.",
        "- QUEUES: The item titles (Graded triage queue 1 and 2, each followed by the learner's client's name; Capstone: a 72-hour shift; L1 triage exam), the two week titles "
        "(15 'Apply: the capstone shift', 16 'Apply: the L1 triage exam') and every rule sentence a learner reads are platform-written: "
        + " ".join(f"'{s}'" for s in (*queues.PASS_RULE.values(), *queues.HELD.values(), queues.TIMED_OUT)),
        f"- QUEUES: The pass rules are the owner's decisions of 22 Dec 2026 after the specialist review (docs/range/QUEUE_SPEC.md section J): practice "
        f"{queues.PASS['practice']}% of verdicts, unlimited attempts; the L1 triage exam {queues.PASS['hostile']}% of the alerts right on hostile or not, "
        f"{queues.PASS['cause']}% right on what settles it and no missed high-severity true positive, {exam['minutes']} minutes, {exam['attempts']} sittings; "
        f"the capstone {queues.PASS['capstone']}% of the points and no missed high-severity true positive on any day, 3 attempts. An attempt started "
        "before that change is finished under the first rules. The 60/20/20 split of an alert's 100 points (shown on the exam, deciding nothing there) "
        "and the handover note's weight (500 of a day's 4,500 points) are the lead's defaults. The practice queues gate nothing; a passed capstone and "
        "a passed L1 triage exam are needed for the SOC 101 certificate.",
        "- QUEUES: The client card shown beside a queue is copied from section 9 of the client prompt (9.1 without tier and queue profile, 9.2, 9.4 and "
        "the on-site devices of 9.5); a spaced em dash in a field is rewritten as a comma. An alert id cited as evidence in a key is shown as the alert's reference.",
        "- QUEUES: The handover note is checked for facts named (each escalated alert by reference or id, an affected host or user, one thing to watch), "
        "at least 40 words; it does not judge the writing. The generated capstone keys had no handover facts, so these were added by hand to "
        "tools/range/out/CAP<n>/key.json, taken only from that day's true-positive alerts:"]
    at = len(lines) - 1  # the handover line is last, because its list follows it
    lines[at:at] = [
        "- QUEUES: Four sets have a second edition with one alert changed, for the AI cases (docs/range/QUEUE_SPEC.md section M). The changed alert, its key and "
        "its reason were written by an AI model: " + ", ".join(f"{ref} in {e} (from {was})" for e, (was, ref) in EDITIONS.items()) + ".",
        "- QUEUES: Two causes are marked right on these alerts, where the evidence supports both. A practitioner should agree each pair: "
        + ", ".join(f"{ref} (keyed {a}, also {b})" for ref, (a, b) in ALSO_CAUSE.items()) + ".",
        "- QUEUES: The capstone's attack story, shown when its answers open, is one AI-written sentence for each true positive and a title for each day (`story` in each capstone seed)."]
    lines += [f"  - {s}: hosts {x['handover']['hosts'] or 'none'}; users {x['handover']['users']}; watch {x['handover']['watch']}"
              for s, x in seeds.items() if "handover" in x]
    return "\n".join(lines) + "\n"


def main() -> int:
    if sys.argv[1:2] == ["--check"]:  # one set's folder, nothing written
        _, errs = from_folder(sys.argv[2], RANGE / "out" / sys.argv[2])
        print("\n".join(errs) or f"{sys.argv[2]}: sound")
        return int(bool(errs))
    seeds, bad = {}, 0
    for sid in SETS:
        folder, seed_file = RANGE / "out" / sid, SEED / "soc" / "queues" / f"{sid}.json"
        if folder.is_dir():
            seed, errs = from_folder(sid, folder)
        elif seed_file.exists():
            seed = json.loads(seed_file.read_text(encoding="utf-8"))
            errs = validate(seed)
        else:
            seed, errs = None, [f"no folder {folder} and no seed file"]
        for err in errs:
            print(f"{sid}: {err}")
        bad += bool(errs)
        if seed and not errs:
            seeds[sid] = seed
    if not bad:
        errs = cross(seeds)
        print("\n".join(errs), end="\n" if errs else "")
        bad = len(errs)
    if bad:
        print(f"{bad} problem(s) in the alert sets: nothing written")
        return 1
    pub, keys = split(seeds)
    (SEED / "soc" / "queues").mkdir(exist_ok=True)
    for sid, seed in seeds.items():
        (SEED / "soc" / "queues" / f"{sid}.json").write_text(json.dumps(seed, ensure_ascii=False), encoding="utf-8")
    # The keys first: the API reads each file by its own mtime (app/soc.py _read), so it must never see a set in the
    # public file whose key is not there yet.
    (SEED / "soc_queue_keys.json").write_text(json.dumps(keys, ensure_ascii=False), encoding="utf-8")
    (SEED / "soc_queues.json").write_text(json.dumps(pub, ensure_ascii=False), encoding="utf-8")
    # build_soc.py rewrites WRITTEN.md from the chapters; this puts the queues' section back at its end.
    log = SEED / "soc" / "WRITTEN.md"
    head = log.read_text(encoding="utf-8").split(WRITTEN_HEAD)[0].rstrip() if log.exists() else ""
    log.write_text(head + "\n\n" + written(seeds), encoding="utf-8")
    ks = [k for s in seeds.values() for k in s["key"].values()]
    print(f"{len(seeds)} alert sets ({len(ks)} alerts, {sum(k['verdict'] == 'TP' for k in ks)} true positives, "
          f"{sum(k['verdict'] == 'TP' and k['priority'] in ('P1', 'P2') for k in ks)} of them high-severity), {len(ITEMS)} queue items: "
          + ", ".join(f"{q['id']} {sum(len(seeds[s]['alerts']) for p in q['parts'] for s in p['sets'])}" for q in ITEMS)
          + "; clients that can be drawn: " + ", ".join(f"{slot} {len(ids)} ({' '.join(ids)})" for slot, ids in SLOTS.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
