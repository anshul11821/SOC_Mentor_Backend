"""Two clients per learner (docs/orgs/ORG_PLAN.md section B, docs/range/QUEUE_SPEC.md section L).

Every learner has an enterprise client (slot "A") and an education client (slot "B"). The two are worked out from the
account number and never stored: no table, no column, no model call. The pool is whatever the built seed lists under
`slots`: {"A": {client label: that client's current set id}, "B": {...}}, written by scripts/build_queues.py from its
SLOTS. A label is the client card's "Tenant label".

Once a learner has attempted a slot's queue, the attempt is the record: they keep the client of the set their first
attempt used, whatever pick() says.

Stage 2 (ORG_PLAN.md C4 and E4; "Stage 2 as built" at its end): the weekly tasks are shown under the learner's own client's
names. One swap function renames the chapter and its key together, here on the server; no chapter file is edited and
nothing is stored. The term lists are _seed/soc/orgs/<chapter>.json, proved by scripts/build_soc.py (org_errors).

Imports nothing from app.queues at the top, so queues can import this. Every stage 1 function that reads the seed takes
it as `p` (queues.public()).
"""

from __future__ import annotations

import hashlib
import itertools
import json
import re
import sqlite3
from functools import lru_cache
from pathlib import Path

from app import soc  # stdlib only

SLOTS = ("A", "B")  # the enterprise client first, everywhere
KIND = "soc_queue"  # queues.KIND, written out because this module cannot import queues


def pool_of(p: dict) -> dict[str, list[str]]:
    """The clients that can be drawn, in the seed's order. Empty lists when the seed has no slots."""
    return {s: list(p.get("slots", {}).get(s, {})) for s in SLOTS}


def pick(uid: int, pool: dict[str, list[str]]) -> tuple[str, str]:
    """Pure. With n pairs, every n account numbers in a row (ids nk+1 to nk+n) hold each pair exactly once, in an
    order that differs from block to block. SHA-256 and a sort only: no server secret and no `random`, because a pick
    has to hold for years. Changing the salt, the pool or its order moves learners (tests/fixtures/org_picks.json)."""
    pairs = [(a, b) for a in pool["A"] for b in pool["B"]]
    block, pos = divmod(uid - 1, len(pairs))
    order = sorted(range(len(pairs)), key=lambda i: hashlib.sha256(f"soc-orgs-v1|{block}|{i}".encode()).hexdigest())
    return pairs[order[pos]]


def set_for(p: dict, slot: str, label: str, last: str | None = None) -> str:
    """The set a new attempt is served: the client's current one, or `last` (the learner's last attempted set) when
    the client has left the pool."""
    return p["slots"][slot].get(label) or last


def next_set(turns: list[str], used: list[str]) -> str:
    """The client's first set the learner has not been served, else the one served longest ago. `used` is in order."""
    return next((s for s in turns if s not in used), None) or min(turns, key=lambda s: len(used) - used[::-1].index(s))


assert [next_set(["B", "A"], u) for u in ([], ["A"], ["B"], ["B", "A"], ["A", "B"], ["B", "A", "B"])] == ["B", "B", "A", "B", "A", "A"]


def mine(con: sqlite3.Connection, uid: int, p: dict) -> dict[str, dict]:
    """slot -> {"tenant": the learner's client label, "set": the set a new attempt is served, "pinned": an attempt
    exists, "queue": the slot's item id, "week"}. {} when the seed has no pool. One query.
    An attempt stored before detail.sets existed was made on the item's own set (TQ1 or TQ2)."""
    pool = pool_of(p)
    if not all(pool.values()):
        return {}
    items = {q["slot"]: q for q in p["items"].values() if q.get("slot")}
    by_item = {q["id"]: q for q in items.values()}
    used: dict[str, list[tuple[int, str]]] = {}
    for key, detail in con.execute("SELECT key, detail FROM results WHERE user_id = ? AND kind = ?", (uid, KIND)):
        qid, _, n = key.rpartition("#")
        if q := by_item.get(qid):
            sid = (json.loads(detail or "{}").get("sets") or {}).get("1") or q["parts"][0]["sets"]
            used.setdefault(q["slot"], []).append((int(n), sid[0]))
    out = {}
    for slot, label in zip(SLOTS, pick(uid, pool)):
        sids = [sid for _, sid in sorted(used.get(slot, []))]
        if sids:
            label = p["sets"][sids[0]]["client"]["tenant"]
        now = set_for(p, slot, label, sids[-1] if sids else None)
        out[slot] = {"tenant": label, "set": next_set(p.get("turns", {}).get(now, [now]), sids), "pinned": bool(sids),
                     "queue": items[slot]["id"], "week": items[slot]["week"]}
    return out


def cards(con: sqlite3.Connection, uid: int, p: dict) -> list[dict]:
    """The learner's two clients, enterprise first, each with the card a learner may see (build_queues.card: no tier,
    no queue profile, no scenario material). Nothing of any other client, and no key. The client's records belong to
    one alert set, not to the client, so they are read inside that queue and are not sent here."""
    return [{"slot": s, "queue": m["queue"], "week": m["week"], "pinned": m["pinned"],
             "card": {f: v for f, v in p["sets"][m["set"]]["client"].items() if f != "records"}}
            for s, m in mine(con, uid, p).items()]


def brief(con: sqlite3.Connection, uid: int, p: dict) -> dict:
    """What GET /me carries: {"clients": [{slot, name, tenant, industry, queue, week, pinned}], "drawn"}. `drawn` is
    true when the pool holds more than one pair, so a screen may say that other learners have other clients."""
    pool = pool_of(p)
    return {"clients": [{"slot": x["slot"]} | {f: x["card"][f] for f in ("name", "tenant", "industry")} | {f: x[f] for f in ("queue", "week", "pinned")}
                        for x in cards(con, uid, p)],
            "drawn": len(pool["A"]) * len(pool["B"]) > 1}


# ── Stage 2: a task under the learner's own client's names ──────────────────────────────────────────────────────────

ORGS = Path(__file__).resolve().parents[1] / "_seed" / "soc" / "orgs"
_WORD = "A-Za-z0-9"


def term_rx(terms) -> re.Pattern:
    """Any of the terms as a whole term, in any case, the longest first: the one rule for what a term matches."""
    return re.compile(rf"(?<![{_WORD}])(?:{'|'.join(re.escape(k) for k in sorted(terms, key=len, reverse=True))})(?![{_WORD}])", re.I)


def swapper(pairs: dict[str, str]):
    """str -> str. One pass, longest term first, whole terms only (no letter or digit on either side), any case. The
    replacement takes the case of what it matched: written exactly as listed, it is replaced exactly as listed; else
    all lower case gives lower case and all upper case gives upper case. So the key's `ess-app-07` becomes
    `ber-app-07` and a renamed learner can meet it. The exact-match rule is what lets an acronym (ESSG) be read back
    to a mixed-case name. scripts/orgs_check.py proves this same rule on every term file."""
    low, rx = {k.lower(): (k, v) for k, v in pairs.items()}, term_rx(pairs)

    def one(m: re.Match) -> str:
        g = m.group(0)
        k, v = low[g.lower()]
        return v if g == k else v.lower() if g.islower() else v.upper() if g.isupper() else v

    return lambda s: rx.sub(one, s)


def walk(o, f):
    """A copy of `o` with `f` applied to every string value. Dict keys are field names and are left alone."""
    if isinstance(o, str):
        return f(o)
    if isinstance(o, dict):
        return {k: walk(v, f) for k, v in o.items()}
    if isinstance(o, list):
        return [walk(v, f) for v in o]
    return o


@lru_cache(maxsize=128)  # more than the term files there are: maps() reads them all in order, and a smaller cache misses every one
def _load(path: Path, mtime: float) -> dict:
    return json.loads(path.read_text(encoding="utf8"))


def _file(name: str) -> dict | None:
    p = ORGS / f"{name}.json"
    try:  # one look at the disk, not two: a page asks for these files hundreds of times
        return _load(p, p.stat().st_mtime)
    except FileNotFoundError:
        return None


def maps() -> dict[str, dict]:
    """chapter -> its term file {"role", "native", "terms": {form as the chapter writes it: {client label: that
    client's form}}, "was"}, for the chapters that are renamed. Every other chapter names no client.
    A label is a client's tenant label. A task worked across both of the learner's clients has the role "AB": its
    label is the two joined by "|", enterprise first, and each of its terms lists the clients of one slot only."""
    return {p.stem: _file(p.stem) for p in sorted(ORGS.glob("V*.json"))}


def variants(m: dict, slots: dict[str, list[str]]) -> list[str]:
    """Every label a term file has to serve other than the chapter's own."""
    return [x for x in map("|".join, itertools.product(*(slots[s] for s in m["role"]))) if x != m["native"]]


def pairs(cid: str, label: str | None) -> dict[str, str] | None:
    """The chapter's forms -> this client's forms. None when there is nothing to swap: the chapter has no term file,
    the client is the chapter's own, or the file has no complete list for this client."""
    m = _file(cid) if re.fullmatch(r"V\d-C\d\d[A-Z]?", cid) else None
    if not m or not label or label == m["native"]:
        return None
    want, own, out = label.split("|"), m["native"].split("|"), {}
    for t, v in m["terms"].items():
        if hit := next((v[x] for x in want if x in v), None):
            out[t] = hit
        elif not set(want) & set(own):  # with one client of an "AB" label its own, the terms of that slot stay
            return None
    return out or None


def title_key(title: str) -> str:
    """Eight hex digits that stand for a block title (FNV-1a, 32 bits, over UTF-8). The web files evidence blocks
    under a tool by the chapter's own title (web/src/lib/desk-sources.json); a renamed block carries this under `t0`
    in place of that title, so the tool is found and no canonical name is sent. web/src/lib/desk-tools.ts has the twin."""
    h = 0x811C9DC5
    for b in title.encode("utf8"):
        h = ((h ^ b) * 0x01000193) & 0xFFFFFFFF
    return f"{h:08x}"


_COPIES: dict[tuple[str, str], tuple] = {}


def _copy(cid: str, label: str | None) -> tuple[dict | None, dict]:
    """(the chapter, its key) under one client's names: the canonical objects themselves when nothing is swapped.
    A copy is kept until the content, the key or the term list it was made from changes."""
    ch, ks = soc.content()["chapters"].get(cid), soc.keys().get(cid, {})
    ps = pairs(cid, label) if ch else None
    if not ps:
        return ch, ks
    hit = _COPIES.get((cid, label))
    if not hit or hit[0] is not ch or hit[1] is not ks or hit[2] != ps:
        f = swapper(ps)
        out = walk(ch, f)
        for s, s0 in zip(out["lab"]["steps"], ch["lab"]["steps"]):
            for b, b0 in zip(s.get("data") or [], s0.get("data") or []):
                if b.get("title") != b0.get("title"):
                    b["t0"] = title_key(b0["title"])
        hit = _COPIES[(cid, label)] = (ch, ks, ps, out, walk(ks, f))
    return hit[3], hit[4]


def skins(con: sqlite3.Connection, uid: int) -> dict[str, str]:
    """chapter -> this learner's client label, for each task that is shown at their own client: renamed to it, or the
    chapter's own client when that is theirs. Every other chapter is absent and names no client. programme.rows puts
    this under r["_org"]."""
    from app import queues  # here, not at the top: queues imports this module

    yours, out = mine(con, uid, queues.public()), {}
    for cid, m in maps().items():
        label = "|".join((yours.get(s) or {}).get("tenant", "") for s in m["role"])
        if label == m["native"] or pairs(cid, label):
            out[cid] = label
    return out


def mend(cid: str, label: str, stored: dict) -> dict:
    """A learner's stored work on one task under the names the task has now. What was answered before the task followed
    their client was stored in the names it had then: `was` in the term file (an older client -> the chapter's own),
    then the chapter's terms. Reading it twice changes nothing: the build proves that no form of the chapter's own
    client is in the renamed text, and an old form inside a new one (JUMP-02 in WAW-JUMP-02) is left alone, because the
    names of today are matched first."""
    m, now = _file(cid) or {}, pairs(cid, label) or {}
    was = m.get("was") and {t: t for t in (*m["terms"], *now.values())} | m["was"]
    for ps in (was, now):
        if ps:
            stored = walk(stored, swapper(ps))
    return stored


def chapter(cid: str, r: dict) -> dict | None:
    """The chapter as this learner has it: the canonical object itself unless the task is renamed for them. A renamed
    data block whose title changed also carries `t0` (title_key)."""
    return _copy(cid, r.get("_org", {}).get(cid))[0]


def keys(cid: str, r: dict) -> dict:
    """The chapter's key as this learner is marked against it, renamed with the chapter."""
    return _copy(cid, r.get("_org", {}).get(cid))[1]


def yours(cid: str, r: dict) -> str | None:
    """"A", "B" or "AB" when this learner is shown the task at their own client of that slot (or both); None for a task
    that names no client."""
    return _file(cid)["role"] if cid in r.get("_org", {}) else None


def shown_as(cid: str, r: dict) -> str | None:
    """The client's name a renamed task is shown under to this learner; None when they see the chapter's own names."""
    label = r.get("_org", {}).get(cid)
    known = (_file("clients") or {}).get("clients", {})
    return " and ".join(known[x]["name"] for x in label.split("|")) if pairs(cid, label) else None


def demo() -> None:
    """ponytail: one self-check. 60 ids on a 3 by 2 pool: every pair exactly 10 times, once in every block of 6."""
    pool = {"A": ["a1", "a2", "a3"], "B": ["b1", "b2"]}
    got = [pick(uid, pool) for uid in range(1, 61)]
    assert all(got.count(pair) == 10 for pair in set(got)) and len(set(got)) == 6
    assert all(len(set(got[i:i + 6])) == 6 for i in range(0, 60, 6))
    assert got == [pick(uid, pool) for uid in range(1, 61)]
    assert len({tuple(got[i:i + 6]) for i in range(0, 60, 6)}) > 1  # the order differs from block to block
    # The swap: whole terms only, the case it found, read back exactly, and a block title's key as the web computes it.
    fwd, back = swapper({"ESS-APP-07": "BUD-APP-07", "ESSG": "American Media"}), swapper({"BUD-APP-07": "ESS-APP-07", "American Media": "ESSG"})
    s = "ESS-APP-07, ess-app-07, Ess-App-07, process ESSGX, ESSG and essg."
    assert fwd(s) == "BUD-APP-07, bud-app-07, BUD-APP-07, process ESSGX, American Media and american media."
    assert back(fwd("ESS-APP-07 at ESSG, key ess-app-07")) == "ESS-APP-07 at ESSG, key ess-app-07"
    assert title_key("vpn.log, LT-VPN-01") == "eedae3fa"
    print("orgs.demo: ok")


if __name__ == "__main__":
    demo()
