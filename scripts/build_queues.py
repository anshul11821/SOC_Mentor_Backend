"""SOC 101 alert triage queues: check the generated alert sets and split them into what a learner is sent and the keys.

    python scripts/build_queues.py --check TQ1B    check one or more sets' folders; the sets go to a scratch folder and
                                                   nowhere else (the exam's own-client versions, VERSIONS below, too:
                                                   tools/range/out/EXAM_BUILD.md)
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
import tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import orgs, queues  # noqa: E402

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
# The capstone and the L1 exam at the learner's own clients (docs/orgs/EXAM_ORGS_PLAN.md). False: every version can be
# checked (--check) and none is built or served. On since 24 Dec 2026, after the blind re-triage of all 14.
OWN_CLIENTS = True
PROMPTS = {"C": "01-cloudtech-solutions-enterprise.md", "E": "17-enterprise-shared-services-group.md", "M": "39-american-media-networks-corp.md",
           "U": "35-metropolitan-research-university.md", "L": "36-learntech-educational-solutions.md"}
# version -> (the released set whose calls it keeps, the native version it is made from, its client's prompt). A native
# version (CAP1C, L1AC, L1BU) is a folder like any other set's. The others are made from it: version().
VERSIONS = {f"{base}{x}": (NOW.get(base, base), f"{base}{of[0]}", PROMPTS[x]) for base, of in (*((c, "CEM") for c in CAP), ("L1A", "CEM"), ("L1B", "UL")) for x in of}
ALL = SETS | {v: (prompt, SETS[was][1], None) for v, (was, _, prompt) in VERSIONS.items()}  # kept() holds the true positives to the released set's
if OWN_CLIENTS:
    SETS = ALL
CAPS = (*CAP, *(e for e, (was, _) in EDITIONS.items() if was in CAP))
# The approved vulnerability scanner of each set's client. The prompts' device tables do not list it, so without this the
# learner cannot tell its alerts from an attack (specialist review, section 6 item 4). Added to the card's devices.
SCANNER = {"TQ1": {"host": "qualys-cloud-scanner", "ip": "203.0.113.50", "role": "Approved vulnerability scanner (cloud)", "product": "Qualys VMDR"},
           "L1A": {"host": "approved scanner", "ip": "10.5.7.40", "role": "Approved vulnerability scanner (security operations, Seoul)", "product": "Tenable Nessus"},
           **{c: {"host": "mnl-vas-01", "ip": "10.16.7.24", "role": "Approved vulnerability scan engine (Manila)", "product": "Rapid7 InsightVM"} for c in CAPS}}
SCANNER["L1AR2"] = SCANNER["L1A"]
# A version's scanner is the one in its client's practice records. Metropolitan's is in the prompt's own table as "Vulnerability
# management", which does not say that it is approved, as every other client's card does.
# Its role gives every time it scans at that client, in the practice records and in these sets, because the records alone list fewer.
_MONTHLY = "and the second Wednesday of the month from 15:00 UTC"
_SCAN = {"C": SCANNER["TQ1"] | {"role": f"Approved vulnerability scanner (cloud): Mondays 03:00 to 05:00 UTC, {_MONTHLY}"},
         "E": {"host": "Qualys scanner appliance", "ip": "10.17.7.24", "role": f"Approved vulnerability scanner (Bengaluru): Mondays 02:00 to 05:00 UTC, every night from 18:00 UTC, {_MONTHLY}", "product": "Qualys VMDR"},
         "M": {"host": "bud-scan-01", "ip": "10.39.7.25", "role": f"Approved vulnerability scan engine (Budapest): Mondays 02:00 to 04:00 UTC, every night from 18:00 UTC, {_MONTHLY}", "product": "Rapid7 InsightVM"},
         "L": {"host": "ist-nxe-01", "ip": "10.36.7.27", "role": "Approved vulnerability scan engine (Istanbul): Mondays and Tuesdays 01:30 to 03:00 UTC, and Thursdays from 01:00 UTC", "product": "Rapid7 InsightVM"},
         "U": {"host": "waw-vm-01", "ip": "10.35.7.26", "role": "Approved vulnerability scanner (Warsaw): Mondays 20:00 to 22:00 UTC, and Thursdays from 01:00 UTC", "product": "Greenbone OpenVAS"}}
SCANNER |= {v: _SCAN[v[-1]] for v in VERSIONS}
# The capstone scans servers from inside. CloudTech's practice scanner is on the internet and cannot, so its capstone has the appliance.
SCANNER |= {f"{c}C": {"host": "ber-scan-01", "ip": "10.1.7.24", "role": "Approved vulnerability scanner (Berlin): every night from 18:00 UTC", "product": "Qualys VMDR"} for c in CAP}
SCANNER |= {f"{c}E": _SCAN["E"] | {"host": "blr-scan-01"} for c in CAP}  # the name its scan alerts give
# On every version's card. A practice set can be the same client on the same day, with an intruder on a server that is clean here (TQ1EB-12, TQ1MB-18).
ALONE = " This set stands on its own: nothing that happened in a practice queue is part of it."
# The finance system the capstone turns on, where the client's prompt does not name it (Shared Services' card has SAP). Capstone cards only.
FINANCE = {"C": "Finance system (Microsoft Dynamics 365)", "M": "Finance system (Oracle NetSuite)"}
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
    # A click in the company's own phishing exercise: a staff mistake, and the exercise doing its work (CAP2-16, the same campaign, is keyed so).
    "CAP1-23": ("user_error", "business_normal"),
    # The service account signing in again once its password is right: nothing is failing any more.
    "CAP3-02": ("service_password", "business_normal")}
# The early steps of a chain that have a second priority (also()) in the clients' own versions, and there only: all three blind analysts, who
# see the whole set as a learner does, called them P1. The released sets keep the one priority they were marked with.
ALSO_EARLY = ("CAP1-10", "L1A-11")
TPS = {"A": 3, "B": 2}  # true positives in a set of the slot, so every learner's pair gives the design's 5 in 40


def _item(qid: str, kind: str, title: str, week: int, gate: str, minutes: int | None, attempts: int | None, parts: list, slot: str | None = None) -> dict:
    """`slot`: the item is on the learner's own client of that slot; its title gets the client's name (queues._yours)
    and its part's own set is only what an attempt stored before 23 Dec 2026 reads."""
    return {"id": qid, "kind": kind, "title": title, "week": week, "tier": "soc101", "gate": gate, "minutes": minutes, "attempts": attempts, "slot": slot,
            "parts": [{"n": n, "title": t, "sets": s, "note": note} for n, (t, s, note) in enumerate(parts, 1)]}


# `week` is the app's running week: SOC 101 weeks 6, 8, 11 and 12.
ITEMS = [_item("TQ1", "practice", "Graded triage queue 1", 10, "week", None, None, [(None, ["TQ1"], False)], "A"),
         _item("TQ2", "practice", "Graded triage queue 2", 12, "week", None, None, [(None, ["TQ2"], False)], "B"),
         _item("CAP", "capstone", "Capstone: a 72-hour shift" + ("" if OWN_CLIENTS else " at GlobalConnect Customer Solutions"), 15, "tier", None, 3,
               [(f"Day {n}", [f"CAP{n}"], True) for n in (1, 2, 3)]),
         _item("L1", "exam", "L1 triage exam", 16, "tier", 90, 3, [(None, ["L1A", "L1B"], False)])]
# `now`: the current editions of a part's sets, which a new attempt is served and records. `sets` stays what an attempt
# stored before 24 Dec 2026 was made on, and reads.
for _p in (p for q in ITEMS for p in q["parts"] if set(p["sets"]) & set(NOW)):
    _p["now"] = [NOW.get(s, s) for s in _p["sets"]]


def own(sets: list[str]) -> list[dict[str, str]]:
    """A part's `own`: for each of its sets {client tenant label: that client's version}, which queues._yours serves
    in place of `now` to a learner who has the client."""
    return [{prompt[3:-3]: v for v, (_, _, prompt) in VERSIONS.items() if v[:-1] == s} for s in sets]


if OWN_CLIENTS:
    for _p in (p for q in ITEMS if not q["slot"] for p in q["parts"]):
        _p["own"] = own(_p["sets"])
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


def _card(sid: str, prompt: Path) -> dict:
    """The client card of one set: card(), its approved scanner, and what a client's version adds."""
    c = card(prompt.read_text(encoding="utf-8"))
    if sid in SCANNER:
        c["devices"] = [*(d for d in c["devices"] if d["host"] != SCANNER[sid]["host"]), SCANNER[sid]]
    if sid in VERSIONS:
        c["about"] += ALONE
        if _name(sid) in CAP and sid[-1] in FINANCE:
            c["systems_cloud"] += f"; {FINANCE[sid[-1]]}"
    return c


def _when(alert: dict) -> float:
    return datetime.strptime(alert["timestamp"], "%Y-%m-%dT%H:%M:%S.%f%z").timestamp()


def also(k: dict) -> str | None:
    """The second priority marked right on a fresh set, on the one changed alert of an edition, and on ALSO_EARLY. The blind analysts split on exactly two things: the early step of a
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
    """What a set's references start with: its own id, or for an edition or a client's version the id of the set it stands for."""
    return EDITIONS[sid][0] if sid in EDITIONS else sid[:-1] if sid in VERSIONS else sid


def validate(seed: dict) -> list[str]:
    """Every way a seed breaks the contract (spec A2), as plain sentences. Empty = valid. Pure: no file, no process."""
    sid, alerts, key = seed["id"], seed["alerts"], seed["key"]
    _, want, want_tp = ALL[sid]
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
    if (_name(sid) in CAP) != isinstance(story, dict) or story and (not str(story.get("title") or "").strip() or list(story.get("events", {})) != tps or not all(str(t).strip() for t in story["events"].values())):
        e.append("a capstone day, and no other set, has a story: a title and one sentence for each true positive, in order")
    if "—" in json.dumps(story, ensure_ascii=False):
        e.append("the story holds an em dash")
    if _name(sid) in CAP:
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
    for sid in VERSIONS.keys() & seeds.keys():
        e += [f"{sid}: {x}" for x in kept(seeds[sid], seeds[VERSIONS[sid][0]], list({s["client"]["tenant"]: s["client"] for s in seeds.values()}.values()))]
        e += [f"{sid}: {x}" for x in clash(seeds[sid], [s for i, s in seeds.items() if i not in VERSIONS])[0]]
    e += shared(seeds)
    for ref, (cause, other) in ALSO_CAUSE.items():
        found = [s["key"][ref]["cause"] for s in seeds.values() if ref in s["key"]]
        if not found or set(found) != {cause} or other in ("hostile", cause) or other not in dict(queues.CAUSES):
            e.append(f"{ref}: ALSO_CAUSE must name the cause it is keyed and another harmless one from the list")
    return e


# ── The capstone and the exam at the learner's own clients (docs/orgs/EXAM_ORGS_PLAN.md) ──

OUTSIDE = re.compile(r"(?<![\d.])(?:192\.0\.2|198\.51\.100|203\.0\.113)\.\d{1,3}(?![\d.])")
FIXED = ("verdict", "priority", "cause", "step")
OLD = {"globalconnect-customer-solutions": ("globalconnect", r"\bGCCS\b"), "apex-software-development-group": (r"\bapex\b",),
       "strategic-advisory-consultants": ("strategic advisory", "strategic-advisory")}  # the clients of the released capstone and exam
BODY = {"alert", "reason", "evidence", "story"}
BODY_ALERT = {"rule", "agent", "decoder", "location"}  # what a replacement alert must hold
WAZUH = BODY_ALERT | {"timestamp", "manager", "id", "full_log", "data", "previous_output", "predecoder", "syscheck"}  # all that a learner's alert may hold


def _plain(o):
    """Wazuh writes every number and true or false in `data` as text; the log keeps them."""
    return {k: _plain(v) for k, v in o.items()} if isinstance(o, dict) else [_plain(v) for v in o] if isinstance(o, list) else o if isinstance(o, str) else json.dumps(o)


def kept(seed: dict, released: dict, cards: list[dict]) -> list[str]:
    """What a client's version owes on top of validate(): the released set's references, order, ids, times and calls, and
    no other client's name, domain, host or internal network anywhere a learner may read. `cards`: every client's card."""
    e, key, was = [], seed["key"], {x["ref"]: x["alert"] for x in released["alerts"]}
    if [x["ref"] for x in seed["alerts"]] != list(was):
        return [f"the references are not those of {released['id']}, in its order"]
    for x in seed["alerts"]:
        ref, a = x["ref"], x["alert"]
        e += [f"{ref}: {f!r} is not a field of a Wazuh alert" for f in sorted(set(a) - WAZUH)]
        e += [f"{ref}: {f} is {a.get(f)!r}; {released['id']} has {was[ref][f]!r}" for f in ("id", "timestamp") if a.get(f) != was[ref][f]]
        e += [f"{ref}: {f} is {key[ref].get(f)!r}; {released['id']} has {released['key'][ref][f]!r}" for f in FIXED if key[ref].get(f) != released["key"][ref][f]]
        if a.get("decoder", {}).get("name") == "json":
            try:
                same = _plain(json.loads(a["full_log"])) == _plain(a["data"])
            except (KeyError, TypeError, ValueError):
                same = False
            e += [] if same else [f"{ref}: full_log and data do not hold the same record"]
    me = seed["client"]
    others = [c for c in cards if c["tenant"] != me["tenant"]]
    native = {k: [f"(?<!proc){p}" for p in v["native_patterns"]] for k, v in (orgs._file("clients") or {"clients": {}})["clients"].items()}
    # (?<!proc): "essg" is in every processGuid
    stem = lambda c: c["domains"]["public"].split(".")[0]  # noqa: E731
    names = [p for c in others for p in (*(rf"\b{re.escape(x)}\b" for x in (c["name"], c["tenant"])), rf"{re.escape(stem(c))}\.example", *native.get(c["tenant"], ()), *OLD.get(c["tenant"], ()))]
    sites = {s["code"] for c in others for s in c["sites"]} - {s["code"] for s in me["sites"]}
    net = me["sites"][0]["network"].split(".")[1]
    rx = [re.compile("|".join(names), re.I), re.compile(rf"(?<![A-Za-z0-9])(?:{'|'.join(sorted(sites))})-[a-z]+-?\d+", re.I), re.compile(rf"(?<![\d.])10\.(?!{net}\.)\d+\.\d+\.\d+(?![\d.])")]
    parts = [(x["ref"], [x["alert"], key[x["ref"]]]) for x in seed["alerts"]] + [(f, seed.get(f)) for f in ("handover", "story")]
    e += [f"{w}: names another client: {m!r}" for w, o in parts for t in [json.dumps(o, ensure_ascii=False)] for m in sorted({m.group(0) for p in rx if p.pattern for m in p.finditer(t)})]
    return e


def _outside(seed: dict) -> tuple[set[str], set[str]]:
    """(the outside addresses only hostile alerts hold, all of them)."""
    tp, rest = set(), set()
    for x in seed["alerts"]:
        (tp if seed["key"][x["ref"]]["verdict"] == "TP" else rest).update(OUTSIDE.findall(json.dumps(x["alert"])))
    return tp - rest, tp | rest


def clash(seed: dict, practice: list[dict]) -> tuple[list[str], list[str]]:
    """(problems, things to look at): the outside addresses a version shares with its client's own practice sets. One that is hostile
    in either helps or misleads that client's learners only. One in the client's records is to be the same thing in both."""
    bad, look, (tp, every) = [], [], _outside(seed)
    for s in practice:
        if s["client"]["tenant"] == seed["client"]["tenant"]:
            ptp, pall = _outside(s)
            bad += [f"{ip} is in the client's practice set {s['id']}, and hostile in one of the two: use another address" for ip in sorted(tp & pall | every & ptp)]
            look += [f"{ip} is in the client's records in {s['id']}: is it the same thing here?" for ip in sorted(every & set(OUTSIDE.findall(json.dumps(s["client"].get("records")))))]
    return bad, look


def shared(seeds: dict[str, dict]) -> list[str]:
    """Outside addresses that mean two things to one learner, who meets one enterprise and one education client: an address
    hostile in one client's practice sets or version, and in use at the other client. Two released practice sets may."""
    side = {slot: [(s["id"], *_outside(s)) for s in seeds.values() if s["client"]["tenant"] in {ALL[n][0][3:-3] for n in ids}] for slot, ids in SLOTS.items()}
    return [f"{ip} is in {a} and in {y}, and hostile in one of the two: one learner can meet both" for a, atp, every in side["A"] for y, ytp, all_y in side["B"]
            if a in VERSIONS or y in VERSIONS for ip in sorted(atp & all_y | ytp & every)]


def version(sid: str, native: dict, folder: Path, prompts: Path | None = None, checker: Path | None = None) -> tuple[dict | None, list[str]]:
    """(the seed of one client's version, its problems): the native version under this client's names (the term file
    _seed/soc/orgs/CAP.json, L1A.json or L1B.json, by orgs.swapper), then the bodies in <folder>/bodies.json, then the agents' ids,
    addresses and tenant label from the client's card."""
    prompt = (prompts or RANGE / "prompts") / ALL[sid][0]
    file, label = "CAP" if _name(sid) in CAP else _name(sid), ALL[sid][0][3:-3]
    try:
        client = _card(sid, prompt)
        bodies = json.loads((folder / "bodies.json").read_text(encoding="utf-8")) if (folder / "bodies.json").exists() else {}
        terms = (orgs._file(file) or {})["terms"]
    except (OSError, ValueError, KeyError) as x:
        return None, [f"cannot read ({x!r}); it needs {prompt.name}, orgs/{file}.json with `terms`, and valid JSON"]
    e = [f"orgs/{file}.json: {t!r} has no form for {label}" for t, v in terms.items() if not isinstance(v.get(label), str) or not v[label].strip()]
    hand, bodies = bodies.get("handover"), {k: v for k, v in bodies.items() if k != "handover"}
    for ref, b in bodies.items():
        if ref not in native["key"]:
            e.append(f"bodies.json: {ref} is not a reference of this set")
        elif not isinstance(b, dict) or not b or set(b) - BODY:
            e.append(f"bodies.json {ref}: may hold only {', '.join(sorted(BODY))} (the call is the released set's and never changes)")
        elif "alert" in b and (not isinstance(b["alert"], dict) or not BODY_ALERT <= set(b["alert"]) or {"id", "timestamp", "manager"} & set(b["alert"]) or not isinstance(b["alert"]["agent"], dict)):
            e.append(f"bodies.json {ref}: the alert needs {', '.join(sorted(BODY_ALERT))}, and no id, timestamp or manager")
        elif "alert" in b and not {"reason", "evidence"} <= set(b):
            e.append(f"bodies.json {ref}: a replaced alert needs its own reason and evidence")
        elif "story" in b and ref not in (native.get("story") or {}).get("events", {}):
            e.append(f"bodies.json {ref}: this alert has no line in the story")
    if e:
        return None, e
    # What is replaced is taken out first, so that the swap need not fit text that nobody will read.
    src = json.loads(json.dumps({f: native[f] for f in ("alerts", "key", "handover", "story") if f in native}))
    for x in src["alerts"]:
        if "alert" in bodies.get(x["ref"], {}):
            x["alert"] = {f: x["alert"][f] for f in ("id", "timestamp", "manager")}
    for ref, b in bodies.items():
        src["key"][ref] |= {f: "" for f in ("reason", "evidence") if f in b}
        if "story" in b:
            src["story"]["events"][ref] = ""
    if hand is not None:
        src["handover"] = None
    pairs = {t: v[label] for t, v in terms.items()}
    out = orgs.walk(src, orgs.swapper(pairs)) if pairs else src
    if pairs:
        back = orgs.walk(out, orgs.swapper({v: k for k, v in pairs.items()}))
        flat = lambda o: [(x["ref"], [x["alert"], o["key"][x["ref"]]]) for x in o["alerts"]] + [(f, o.get(f)) for f in ("handover", "story")]  # noqa: E731
        e += [f"{w}: the swap does not read back (two terms share a form, or a new form is already in the native text)" for (w, a), (_, b) in zip(flat(src), flat(back)) if a != b]
        inside = re.compile(rf"\\[nrtu](?:{'|'.join(re.escape(t) for t, v in pairs.items() if t.lower() != v.lower()) or '(?!)'})(?![A-Za-z0-9])", re.I)
        e += [f"{w}: {m.group(0)!r}: a term straight after an escape such as \\n is not swapped; put a space before it in the native text"
              for x in out["alerts"] for w in [x["ref"]] for m in inside.finditer(str(x["alert"].get("full_log", "")) + str(x["alert"].get("previous_output", "")))]
    agents = {a["name"]: a for a in client["agents"]}
    for x in out["alerts"]:
        b, a = bodies.get(x["ref"], {}), x["alert"]
        if "alert" in b:
            a = x["alert"] = {"timestamp": a["timestamp"], "rule": b["alert"]["rule"], "agent": b["alert"]["agent"], "manager": a["manager"], "id": a["id"]} | b["alert"]
        if on := agents.get(a["agent"].get("name")):
            a["agent"] = {f: on[f] for f in ("id", "name", "ip")} | {"labels": {"tenant": client["tenant"]}}
        else:
            e.append(f"{x['ref']}: agent {a['agent'].get('name')!r} is not on the card of {label}")
        out["key"][x["ref"]] |= {f: b[f] for f in ("reason", "evidence") if f in b}
        if "story" in b:
            out["story"]["events"][x["ref"]] = b["story"]
    if hand is not None:
        out["handover"] = hand
    raw = "".join(json.dumps(x["alert"], ensure_ascii=False) + "\n" for x in out["alerts"]).encode()
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "alerts.ndjson").write_bytes(raw)
        e += _checked(prompt, Path(tmp) / "alerts.ndjson", checker)
    seed = {"id": sid, "source": {"prompt": ALL[sid][0], "native": native["id"], "alerts_sha256": hashlib.sha256(raw).hexdigest()}, "client": client} | out
    return seed, e + validate(seed)


def _checked(prompt: Path, alerts: Path, checker: Path | None) -> list[str]:
    """What check_alerts.py says of one file of alerts."""
    r = subprocess.run([sys.executable, str(checker or RANGE / "check_alerts.py"), str(prompt), str(alerts)], capture_output=True, text=True, encoding="utf-8")
    return [f"check_alerts.py: {line}" for line in (r.stdout + r.stderr).strip().splitlines()] if r.returncode else []


def read(sid: str, seeds: dict[str, dict]) -> tuple[dict | None, list[str]]:
    """(one set, its problems): from its folder in tools/range/out/, or its seed file where there is no folder. A version that is
    made from a native one needs that one in `seeds` first."""
    folder, seed_file, native = RANGE / "out" / sid, SEED / "soc" / "queues" / f"{sid}.json", VERSIONS.get(sid, (0, sid))[1]
    if native != sid and (RANGE / "out" / native).is_dir():
        return version(sid, seeds[native], folder) if native in seeds else (None, [f"its native version {native} is not sound"])
    if folder.is_dir():
        return from_folder(sid, folder)
    if seed_file.exists():
        seed = json.loads(seed_file.read_text(encoding="utf-8"))
        return seed, validate(seed)
    return None, [f"no folder {folder} and no seed file"]


def check(ids: list[str], to: Path) -> int:
    """--check: each set and the native version it is made from, written to `to` and nowhere else, and every problem by alert."""
    if unknown := [s for s in ids if s not in ALL]:
        print(f"unknown set: {', '.join(unknown)}. Known: {', '.join(ALL)}")
        return 1
    released = lambda s: json.loads((SEED / "soc" / "queues" / f"{s}.json").read_text(encoding="utf-8"))  # noqa: E731
    seeds, bad = {}, 0
    to.mkdir(parents=True, exist_ok=True)
    for sid in dict.fromkeys(x for s in ids for x in (VERSIONS.get(s, (0, s))[1], s)):
        seed, errs = read(sid, seeds)
        look = []
        if seed and sid in VERSIONS:
            cards = [card(p.read_text(encoding="utf-8")) for p in sorted((RANGE / "prompts").glob("*.md"))]
            more, look = clash(seed, [released(s) for s in SETS if s.startswith("TQ")])
            errs += kept(seed, released(VERSIONS[sid][0]), cards) + more
            for x in seed["alerts"]:
                text = json.dumps(x["alert"], ensure_ascii=False).replace("\\", "").lower()
                look += [f"{x['ref']}: evidence {v!r} is not in the alert" for v in str(seed["key"][x["ref"]]["evidence"]).split("; ")
                         if "=" in v and v.split("=", 1)[1].replace("\\", "").lower() not in text]
        errs = [re.sub(r"^check_alerts\.py: line (\d+):", lambda m: f"{_name(sid)}-{int(m.group(1)):02d}:", x) for x in errs]
        print("\n".join(f"{sid}: {x}" for x in [*errs, *(f"look: {x}" for x in look)]), end="\n" if errs or look else "")
        if seed:
            (to / f"{sid}.json").write_text(json.dumps(seed, ensure_ascii=False, indent=1), encoding="utf-8")
            (to / f"{sid}.ndjson").write_text("".join(json.dumps(x["alert"], ensure_ascii=False) + "\n" for x in seed["alerts"]), encoding="utf-8")
            seeds[sid] = seed  # sound or not, so that a version can be checked while its native is being written
        print(f"{sid}: {f'{len(errs)} problem(s)' if errs else 'sound'}" + (f", written to {to / sid}.json" if seed else ""))
        bad += len(errs)
    return int(bool(bad))


def from_folder(sid: str, folder: Path, prompts: Path | None = None, checker: Path | None = None) -> tuple[dict | None, list[str]]:
    """(the seed for one generated set, its problems). The generator's key is a list of rows, or {"alerts": rows,
    "handover"}; a row names its chain step `chain_step` (a number) and its evidence as a list. Both are converted
    here to the spec's shape; nothing is loosened."""
    prompt = (prompts or RANGE / "prompts") / ALL[sid][0]
    errs = _checked(prompt, folder / "alerts.ndjson", checker)
    try:
        raw = (folder / "alerts.ndjson").read_bytes()
        alerts = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
        key = json.loads((folder / "key.json").read_text(encoding="utf-8"))
        client = _card(sid, prompt)
        if sid in FRESH:
            client["records"] = json.loads((folder / "records.json").read_text(encoding="utf-8"))
        story = json.loads((folder / "story.json").read_text(encoding="utf-8")) if _name(sid) in CAP else None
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

    seed = {"id": sid, "source": {"prompt": ALL[sid][0], "alerts_sha256": hashlib.sha256(raw).hexdigest()}, "client": client,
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
    for p in (p for q in items for p in q["parts"] if "own" in p):
        assert len(p["own"]) == len(p["sets"]) and all(seeds[i]["client"]["tenant"] == t for o in p["own"] for t, i in o.items()), "`own` does not name each client's version"
        assert all(set(o) in [set(s) for s in pub["slots"].values()] for o in p["own"]), "`own` must hold every client of one slot"
    keys = {}
    for sid, s in seeds.items():
        changed = EDITIONS.get(VERSIONS.get(sid, (sid,))[0], (0, 0))[1]  # the alert of an edition, and of its versions, that has a second priority
        keys[sid] = {"alerts": {ref: {"id": k["id"]} | {f"k_{f}": k[f] for f in KEY_FIELDS} | ({"k_also": also(k)} if (sid in FRESH or ref == changed or sid in VERSIONS and ref in ALSO_EARLY) and also(k) else {})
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
        both = [(p, s) for p in q["parts"] for s in (p["sets"], p.get("now", p["sets"]), *([i] for o in p.get("own", ()) for i in o.values()))]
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
        + (". The capstone and the L1 triage exam are the learner's own clients too, one version of each set for each client, with the same calls, times "
           "and marks: " + "; ".join(f"{v} (from {VERSIONS[v][1]}, the calls of {VERSIONS[v][0]})" for v in VERSIONS) + ". The versions' alerts, reasons and evidence were written by an AI model."
           if OWN_CLIENTS else ". The capstone and the L1 triage exam are the same sets for every learner."),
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
    if sys.argv[1:2] == ["--check"]:  # these sets only, and nothing written but the scratch folder
        ids, _, to = " ".join(sys.argv[2:]).partition("--to ")
        return check(ids.split(), Path(to.strip()) if to else Path(tempfile.gettempdir()) / "soc-queue-check")
    seeds, bad = {}, 0
    for sid in SETS:
        seed, errs = read(sid, seeds)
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
