"""Knowledge checks and tier exams: validate the authored files and split them into the papers and the keys.

    python scripts/build_checks.py    validate all 14 checks and both exams; write _seed/soc_checks.json (no answer in
                                      it) and _seed/soc_check_keys.json (read only by app/checks.py)

A new question goes at the END of its file: a marked attempt had the first `total` of them (app/checks.py review).

scripts/build_soc.py runs this as its last step, after the chapters, because a question cites a chapter's section.
Source: _seed/soc/checks/KC-01.json … KC-14.json and _seed/soc/exams/SOC100.json, SOC101.json. Rules and shapes:
docs/desk-parity/KC_EXAM.md. Run alone, it is also the check that every question has exactly the number of right
options it declares and that all sixteen papers build.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import soc  # noqa: E402  (stdlib only)

SEED = Path(__file__).resolve().parent.parent / "_seed"
# Lead defaults, 22 Dec 2026; the owner can change any of them here (an exam's minutes are in its own file).
RULES = {"check": {"pass_mark": 80, "attempts": None, "minutes": None}, "exam": {"pass_mark": 70, "attempts": 3}}
SIZE = {"check": (6, 9), "exam": (20, 60)}  # 9: week 9 had 8 questions when its third chapter came, and none may go
SHOW = {"log": ("lines",), "text": ("md",), "table": ("h", "r")}
WEEKS, EXAMS = 14, {"SOC100": "soc100", "SOC101": "soc101"}
CATCH_ALL = re.compile(r"\b(all|none|both) of the (above|below)\b|\ball of these\b", re.I)


def chapters_of(c: dict, content: dict) -> list[str]:
    """The chapters a paper may draw from: its week's (a check) or its tier's (an exam). Never an extra: no paper counts one."""
    chs = content["chapters"]
    order = [cid for cid in content["order"] if not soc.is_extra(chs[cid])]
    if c.get("kind") == "check":
        return [cid for cid in order if soc.prog_week(chs[cid]) == c.get("week")]
    return [cid for cid in order if chs[cid]["tier"] == c.get("tier")]


def validate(c: dict, name: str, content: dict) -> list[str]:
    """Every way a check or exam file breaks the contract, as plain sentences. Empty = valid."""
    e: list[str] = []
    kind = c.get("kind")
    if c.get("id") != name or kind not in RULES or not isinstance(c.get("title"), str) or not isinstance(c.get("questions"), list):
        return [f"needs id {name!r} (the file name), kind (check or exam), title and questions"]
    if kind == "check" and (not isinstance(c.get("week"), int) or not 1 <= c["week"] <= WEEKS or name != f"KC-{c['week']:02d}"):
        e.append(f"a check is KC-<week, two digits>, week 1 to {WEEKS}")
    if kind == "exam" and (EXAMS.get(name) != c.get("tier") or not isinstance(c.get("minutes"), int) or c["minutes"] <= 0):
        e.append(f"an exam is one of {', '.join(EXAMS)} with its tier and minutes (a whole number above 0)")
    allowed = chapters_of(c, content)
    lo, hi = SIZE[kind]
    qs = c["questions"]
    if not lo <= len(qs) <= hi:
        e.append(f"{len(qs)} questions; a {kind} has {lo} to {hi}")
    ids = [q.get("id") if isinstance(q, dict) else None for q in qs]
    cited = set()
    for i, q in enumerate(qs):
        w = f"question {i + 1} ({ids[i]!r})"
        if not isinstance(q, dict) or not isinstance(q.get("id"), str) or not re.fullmatch(r"q\d{1,3}", q["id"]) or ids.count(q["id"]) > 1:
            e.append(f"{w}: id must be q<number>, used once")
            continue
        for f, lo_w, hi_w in (("q", 3, 70), ("why", 8, 60)):
            if not isinstance(q.get(f), str) or not lo_w <= len(q[f].split()) <= hi_w:
                e.append(f"{w}.{f}: {lo_w} to {hi_w} words")
        opt, ans = q.get("opt"), q.get("ans")
        if not isinstance(opt, list) or not 3 <= len(opt) <= 6 or any(not isinstance(o, str) or not o.strip() for o in opt) or len(set(opt)) != len(opt):
            e.append(f"{w}.opt: 3 to 6 different options")
            continue
        if any(CATCH_ALL.search(o) for o in opt):
            e.append(f'{w}.opt: no "all of the above" or "none of the above"')
        if not isinstance(ans, list) or not ans or len(set(ans)) != len(ans) or any(isinstance(a, bool) or not isinstance(a, int) or not 0 <= a < len(opt) for a in ans):
            e.append(f"{w}.ans: a list of different option indexes (0-based)")
            continue
        # The declared number of right options: one for single, `pick` for multi. The paper tells the learner that number.
        if q.get("kind") == "single":
            if len(ans) != 1 or "pick" in q:
                e.append(f"{w}: a single-choice question has exactly one right option and no pick")
        elif q.get("kind") == "multi":
            pick = q.get("pick")
            if isinstance(pick, bool) or not isinstance(pick, int) or not 2 <= pick < len(opt) or len(ans) != pick:
                e.append(f"{w}: a multi-select declares pick (2 or more, fewer than the options) and has exactly that many right options; it has {len(ans)}")
        else:
            e.append(f"{w}.kind: single or multi")
        ref = q.get("ref")
        if not isinstance(ref, list) or len(ref) != 2 or ref[0] not in allowed:
            e.append(f"{w}.ref: [chapter, section heading], the chapter one of {', '.join(allowed) or '(none built)'}")
        elif ref[1] not in {s["h"] for s in content["chapters"][ref[0]]["read"]}:
            e.append(f"{w}.ref: {ref[1]!r} is not the exact heading of a section of {ref[0]}'s reading")
        else:
            cited.add(ref[0])
        s = q.get("show")
        if s is not None and (not isinstance(s, dict) or s.get("type") not in SHOW or any(s.get(f) in (None, "", [], {}) for f in SHOW[s["type"]])
                              or (s["type"] == "table" and any(len(r) != len(s["h"]) for r in s["r"]))):
            e.append(f"{w}.show: one block: log (lines), text (md) or table (h, r with one cell per column)")
        if "—" in json.dumps(q, ensure_ascii=False):
            e.append(f"{w}: no em dashes")
    if not e and set(allowed) - cited:
        e.append(f"no question on {', '.join(sorted(set(allowed) - cited))}: a check covers every chapter of its week, an exam every chapter of its tier")
    return e


def split(c: dict) -> tuple[dict, dict]:
    """(the paper a learner may be sent, the keys by question id)."""
    kind = c["kind"]
    pub = {"id": c["id"], "kind": kind, "title": c["title"], "week": c.get("week"), "tier": c.get("tier") or ("soc100" if c["week"] <= 4 else "soc101"),
           **RULES[kind], **({"minutes": c["minutes"]} if kind == "exam" else {}), "questions": []}
    keys = {}
    for q in c["questions"]:
        pub["questions"].append({"id": q["id"], "kind": q["kind"], "pick": q.get("pick", 1), "q": q["q"], "show": q.get("show"), "opt": q["opt"]})
        keys[q["id"]] = {"ans": sorted(q["ans"]), "why": q["why"], "ref": q["ref"]}
    return pub, keys


def main() -> int:
    content = soc.content()
    names = [f"KC-{w:02d}" for w in range(1, WEEKS + 1)] + list(EXAMS)
    items, keys, bad = {}, {}, 0
    for name in names:
        p = SEED / "soc" / ("exams" if name in EXAMS else "checks") / f"{name}.json"
        try:
            c = json.loads(p.read_text(encoding="utf-8"))
            errs = validate(c, name, content)
        except (OSError, json.JSONDecodeError) as x:
            errs = [f"cannot read ({x})"]
        for err in errs:
            print(f"{name}: {err}")
        bad += bool(errs)
        if not errs:
            items[name], keys[name] = split(c)
    if bad:
        print(f"{bad} of {len(names)} check file(s) failed")
        return 1
    # Belt and braces for the one thing a learner must never get: nothing of a key in the paper file.
    text = json.dumps(items)
    assert not any(f'"{f}"' in text for f in ("ans", "why", "ref")), "a key field is in the papers"
    (SEED / "soc_checks.json").write_text(json.dumps({"order": names, "items": items}, ensure_ascii=False), encoding="utf-8")
    (SEED / "soc_check_keys.json").write_text(json.dumps(keys, ensure_ascii=False), encoding="utf-8")
    n = {k: sum(len(i["questions"]) for i in items.values() if i["kind"] == k) for k in RULES}
    multi = sum(q["kind"] == "multi" for i in items.values() for q in i["questions"])
    print(f"{WEEKS} knowledge checks ({n['check']} questions), {len(EXAMS)} exams ({n['exam']} questions), {multi} multi-select")
    return 0


if __name__ == "__main__":
    sys.exit(main())
