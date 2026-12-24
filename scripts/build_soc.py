"""SOC programme content: validate the authored chapter files and split them into what the learner may see and the keys.

    python scripts/build_soc.py            validate every chapter, write _seed/soc_content.json + _seed/soc_keys.json
    python scripts/build_soc.py --check V1-C02 [...]   validate only the named chapters, write nothing

A chapter that has a term file in _seed/soc/orgs/ is shown to some learners under their own client's names (app/orgs.py).
org_errors() refuses the build when that file no longer covers the chapter, so a new host in a guide cannot reach a
renamed learner under the wrong name.

Source: _seed/soc/chapters/<id>.json, one per chapter, answers included (docs/CHAPTER_CONTRACT.md), and the task
block and step help of docs/TASKS.md. _seed/soc/glossary.json, when it exists, is checked and copied to
_seed/soc_glossary.json. The knowledge checks and exams are built last, by scripts/build_checks.py.
The content file never carries an answer: KEY_FIELDS, and the Inbox message's ans/why/reasons, are moved to the keys
file, which only app/soc.py reads. leaks() is the mechanical "no answer in the help" check.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import orgs, query, soc  # noqa: E402  (stdlib only: task ids and the message's step key are defined once, there)

SEED = Path(__file__).resolve().parent.parent / "_seed"
SRC = SEED / "soc" / "chapters"
KINDS = ("read", "pick", "multi", "fill", "verdict", "write", "query")
QUERY_ROWS = (12, 60)  # a table worth searching, and one the desk can still show whole
VERDICTS = ("TP", "BTP", "FP", "IND")
KEY_FIELDS = ("ans", "why", "model", "must", "critical", "wrong", "reveal_chart")
BLOCKS = {"alert": ("alert",), "table": ("h", "r"), "log": ("lines",), "text": ("md",)}
TIERS = {0: "soc100", 1: "soc101"}
LAB_POINTS = 100
CAST = ("Shift Lead", "L2 Analyst", "SOC Manager", "Detection Engineer", "Incident Responder", "Client IT Manager", "Client Service Desk")
VERDICT_WORDS = {"TP": "true positive", "BTP": "benign true positive", "FP": "false positive", "IND": "indeterminate"}
# Every chapter has a task block (since 8 Dec 2026), so one without is refused. False turns that back into a warning.
TASK_REQUIRED = True
# docs/TASKS.md section 7. Both are switches while the content lands chapter by chapter: turn HOW_REQUIRED on and
# READ_ALLOWED off once every step has a guide and no read-and-tick step is left.
HOW_REQUIRED = True
READ_ALLOWED = False
# docs/CHAPTER_CONTRACT.md "Diagram": a warning while the diagrams land; turn it on once every chapter has one.
DIAGRAM_REQUIRED = False
HOW_SHAPE = re.compile(r"do( where){1,3} example you( check)?")
# docs/desk-parity/GUIDE_PATTERN.md: the practice item of a step guide, and the places a `where` card can point at.
TRY_KINDS = {"pick": ("pick", "write", "query"), "multi": ("multi",), "fill": ("fill",), "verdict": ("verdict",)}  # practice kind -> the step kinds it serves
TOOLS = ("alerts", "queue", "endpoint", "network", "identity", "email", "siem", "intel", "rules", "client", "case")  # web/src/lib/desk-tools.ts SourceKey


def tech_id(option: str) -> str:
    return option.split()[0]


def validate(ch: dict, name: str) -> list[str]:
    """Every way a chapter file breaks the contract, as plain sentences. Empty = valid."""
    e: list[str] = []

    def need(o: dict, fields: tuple, where: str) -> bool:
        missing = [f for f in fields if o.get(f) in (None, "", [], {})]
        if missing:
            e.append(f"{where}: missing {', '.join(missing)}")
        return not missing

    if not need(ch, ("id", "volume", "n", "tier", "week", "title", "read", "lab", "source"), "chapter"):
        return e
    if ch["id"] != name:
        e.append(f"id {ch['id']!r} does not match the file name {name!r}")
    if not re.fullmatch(r"V\d-C\d\d[A-Z]?", ch["id"]):
        e.append("id must look like V1-C02 (one put between two others: V1-C06A)")
    # A lettered id is a chapter added between two others, counted or extra. An extra always has the letter, so an
    # ordinary chapter can never drop out of the totals by a stray key.
    if ch.get("extra", True) is not True or (soc.is_extra(ch) and not ch["id"][-1:].isalpha()):
        e.append("extra is true or left out, and only a chapter whose id ends in a letter may be extra")
    if TIERS.get(ch["volume"]) != ch["tier"]:
        e.append(f"tier must be {TIERS.get(ch['volume'])} for volume {ch['volume']}")
    if not isinstance(ch.get("written", []), list):
        e.append("written must be a list of strings")
    for i, sec in enumerate(ch["read"]):
        need(sec, ("h", "md"), f"read[{i}]")
    if "diagram" in ch:
        e += diagram_errors(ch["diagram"])

    lab = ch["lab"]
    if not need(lab, ("id", "title", "brief", "artifact", "steps"), "lab"):
        return e
    steps = lab["steps"]
    if [s.get("n") for s in steps] != list(range(1, len(steps) + 1)):
        e.append("lab.steps must be numbered 1, 2, 3 … in order")
    if len(steps) < 4:
        e.append("a lab needs at least 4 steps")
    total = 0
    for s in steps:
        w = f"step {s.get('n')}"
        kind = s.get("kind")
        if kind not in KINDS:
            e.append(f"{w}: kind must be one of {', '.join(KINDS)}")
            continue
        if kind == "read" and not READ_ALLOWED:
            e.append(f"{w}: read-and-tick is not a step; make it a checked step on the same material (docs/TASKS.md section 7)")
        if not s.get("t"):
            e.append(f"{w}: missing t (the instruction)")
        pts = s.get("pts")
        if not isinstance(pts, int) or pts < 0 or (kind == "read") != (pts == 0):
            e.append(f"{w}: pts must be a whole number, 0 for a read step and above 0 for every other")
            continue
        total += pts
        blocks = s.get("data", [])
        for b in blocks:
            if b.get("type") not in BLOCKS:
                e.append(f"{w}: data block type must be one of {', '.join(BLOCKS)}")
            else:
                need(b, BLOCKS[b["type"]], f"{w} {b['type']} block")
                if b["type"] == "table" and any(len(r) != len(b.get("h", [])) for r in b.get("r", [])):
                    e.append(f"{w}: a table row does not have one cell per column")
                if "chart" in b:
                    e += [f"{w}: {x}" for x in (chart_errors(b["chart"], evidence(s)) if b["type"] in ("table", "log") else ["chart: only on a table or log block"])]
        if "reveal_chart" in s:
            e += [f"{w}: reveal_{x}" for x in chart_errors(s["reveal_chart"])]
        if "wrong" in s:
            e += [f"{w}: {x}" for x in wrong_errors(s)]
        if kind in ("pick", "multi", "fill", "verdict", "query") and not s.get("why"):
            e.append(f"{w}: missing why (shown after the answer is checked)")
        if kind in ("pick", "multi"):
            opt = s.get("opt") or []
            if not 3 <= len(opt) <= 8 or len(set(opt)) != len(opt):
                e.append(f"{w}: opt needs 3 to 8 different options")
            ans = s.get("ans")
            picks = [ans] if kind == "pick" else ans
            if not isinstance(picks, list) or not picks or any(not isinstance(a, int) or not 0 <= a < len(opt) for a in picks):
                e.append(f"{w}: ans must be {'an option index' if kind == 'pick' else 'a list of option indexes'} (0-based)")
        elif kind == "fill":
            for i, f in enumerate(s.get("fields") or [{}]):
                need(f, ("label", "ans"), f"{w} field {i + 1}")
        elif kind == "verdict":
            a = s.get("ans") or {}
            opts = [tech_id(o) for o in s.get("tech_opt") or []]
            if a.get("verdict") not in VERDICTS or not isinstance(a.get("escalate"), bool):
                e.append(f"{w}: ans needs verdict ({'/'.join(VERDICTS)}) and escalate (true/false)")
            if len(opts) < 4 or not set(a.get("techniques") or []) <= set(opts):
                e.append(f"{w}: tech_opt needs 4 or more options and must contain every technique in ans")
            if not any(b.get("type") == "alert" for b in blocks):
                e.append(f"{w}: a verdict step needs an alert block in data")
            if not isinstance(s.get("critical", False), bool):
                e.append(f"{w}: critical must be true or false")
        elif kind == "write":
            must = s.get("must") or []
            if not isinstance(s.get("min_words"), int) or not must or any(not g or not isinstance(g, list) for g in must) or not s.get("model"):
                e.append(f"{w}: a write step needs min_words, must (a list of word groups) and model (the model answer)")
        elif kind == "query":
            e += [f"{w}: {x}" for x in query_errors(s)]
    # Charts before the answer on true positives only would be read as "true positive" before the evidence is.
    told = {(s.get("ans") or {}).get("verdict") for s in steps if s.get("kind") == "verdict" and any(isinstance(b, dict) and "chart" in b for b in s.get("data", []))}
    if len(told) == 1:
        e.append(f"chart: every verdict step with a chart before the answer is {told.pop()}, so the chart gives the verdict away: "
                 "chart one with another verdict too, or use reveal_chart")
    if total != LAB_POINTS:
        e.append(f"the lab's points add up to {total}, not {LAB_POINTS}")
    if "task" in ch:
        e += validate_task(ch)
        if not e:  # the leak check reads the answers, so it needs a chapter that is otherwise well formed
            e += leaks(ch)
    return e


def diagram_errors(d: object) -> list[str]:
    """docs/CHAPTER_CONTRACT.md "Diagram"."""
    if not isinstance(d, dict) or not isinstance(d.get("title"), str) or not d["title"].strip() or not isinstance(d.get("boxes"), list):
        return ["diagram: needs a title and boxes"]
    e: list[str] = []
    if not 3 <= len(d["boxes"]) <= 7:
        e.append(f"diagram: 3 to 7 boxes, not {len(d['boxes'])}")
    for i, b in enumerate(d["boxes"]):
        for f, most in (("name", 24), ("text", 70)):
            v = b.get(f) if isinstance(b, dict) else None
            if not isinstance(v, str) or not v.strip() or len(v) > most:
                e.append(f"diagram.boxes[{i}].{f}: 1 to {most} characters" + (f", it has {len(v)}" if isinstance(v, str) else ""))
    if "note" in d and (not isinstance(d["note"], str) or not d["note"].strip()):
        e.append("diagram.note: text, or leave it out")
    if "\u2014" in json.dumps(d, ensure_ascii=False):
        e.append("diagram: no em dashes")
    return e


# ── Charts: a second view of facts already in the step's evidence (docs/CHAPTER_CONTRACT.md "Charts") ────────────────

_TIME = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?")


def evidence(s: dict) -> str:
    """Everything a step's data blocks say, without their charts."""
    return json.dumps([{k: v for k, v in b.items() if k != "chart"} for b in s.get("data", []) if isinstance(b, dict)], ensure_ascii=False)


def _in_evidence(v: object, text: str) -> bool:
    """A time or a value as the evidence writes it, never as part of a longer one: 12 is not in 120, 3.12 or 0:12:30,
    and 05:12 is in 05:12:44. A number is found with or without its thousands commas."""
    v = f"{v:g}" if isinstance(v, float) else str(v)
    plain = lambda x: re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", x)  # noqa: E731
    rx = rf"(?<![\w.:]){re.escape(v)}(?![\w]|\.\d)" if not _TIME.fullmatch(v) else rf"(?<![\d:.]){re.escape(v)}(?!\d)"
    return bool(re.search(rx, text, re.I) or re.search(rx.replace(re.escape(v), re.escape(plain(v))), plain(text), re.I))


def chart_errors(c: object, seen: str | None = None) -> list[str]:
    """`seen` is the step's evidence for a public chart: every time, value and number the chart prints must stand in it.
    None for a reveal_chart, which is sent only after the answer and so may work something out."""
    if not isinstance(c, dict) or c.get("kind") not in ("timeline", "bars") or not isinstance(c.get("unit"), str) or not c["unit"].strip():
        return ["chart: needs kind (timeline or bars) and unit"]
    e: list[str] = []
    said: list[str] = []  # the times and values it draws
    text = lambda o, f: isinstance(o, dict) and isinstance(o.get(f), str) and bool(o[f].strip())  # noqa: E731
    is_time = lambda v: isinstance(v, str) and bool(_TIME.fullmatch(v))  # noqa: E731
    if c["kind"] == "bars":
        bars = c.get("bars")
        if not isinstance(bars, list) or len(bars) < 2 or any(not text(b, "label") or isinstance(b.get("value"), bool)
                                                              or not isinstance(b.get("value"), (int, float)) or b["value"] < 0 for b in bars):
            return ["chart.bars: two or more, each with a label and a value (a number, 0 or more)"]
        said = [b["value"] for b in bars]
        named = bars
    else:
        lo, hi = c.get("from"), c.get("to")
        if not is_time(lo) or not is_time(hi) or not lo < hi:
            return ["chart: from and to are times on one day (HH:MM or HH:MM:SS), from before to"]
        rows, marks = c.get("rows", []), c.get("marks", {"label": "-", "items": []})
        items = marks.get("items") if isinstance(marks, dict) else None
        if not isinstance(rows, list) or not isinstance(items, list) or not (rows or items):
            return ["chart: a timeline needs rows, or marks with a label and items"]
        if not text(marks, "label"):
            e.append("chart.marks: missing label")
        for i, r in enumerate(rows):
            if not text(r, "label") or not is_time(r.get("from")) or not is_time(r.get("to")) or not lo <= r["from"] <= r["to"] <= hi:
                e.append(f"chart.rows[{i}]: a label, and from and to as times inside the chart's own")
            else:
                said += [r["from"], r["to"]]
        for i, m in enumerate(items):
            if not text(m, "label") or not is_time(m.get("at")) or not lo <= m["at"] <= hi:
                e.append(f"chart.marks.items[{i}]: a label, and at as a time inside the chart's own")
            else:
                said.append(m["at"])
        if any(isinstance(m, dict) and m.get("hollow") for m in items) and not (text(marks, "hollowMeans") or text(c, "hollowMeans")):
            e.append("chart: a hollow mark needs hollowMeans, the words that say what it stands for")
        named = [x for x in rows + items if isinstance(x, dict)]
    if "\u2014" in json.dumps(c, ensure_ascii=False):
        e.append("chart: no em dashes")
    if seen is not None:
        # ponytail: a number inside a label or a note is held to the same rule, so a count nobody was given is refused
        # wherever it is printed. A number written as a word is not seen.
        said += [t.strip(".,:;()'\"") for x in named for f in ("label", "note") for t in str(x.get(f) or "").split() if re.search(r"\d", t)]
        e += [f"chart: {v} is not in this step's evidence (a chart that works something out goes in reveal_chart)"
              for v in dict.fromkeys(said) if not _in_evidence(v, seen)]
    return e


def wrong_errors(s: dict) -> list[str]:
    """docs/CHAPTER_CONTRACT.md "Steps": the phrases that say the opposite of the method. The model answer may hold none."""
    ws = s["wrong"]
    if s.get("kind") != "write" or not isinstance(ws, list) or not ws or any(
            not isinstance(g, dict) or not isinstance(g.get("any"), list) or not g["any"] or any(not isinstance(p, str) or not p.strip() for p in g["any"])
            or not isinstance(g.get("say"), str) or not g["say"].strip() for g in ws):
        return ["wrong: only on a write step, a list of {any: [phrases], say: one sentence}"]
    e = ["wrong: no em dashes"] if "\u2014" in json.dumps(ws, ensure_ascii=False) else []
    return e + [f"wrong: the model answer is marked down by its own list ({x!r})" for x in soc.contradicts(str(s.get("model") or ""), ws)]


def query_errors(s: dict) -> list[str]:
    """docs/TASKS.md section 8: a typed-search step. The key is proved here: the model search is run over the step's
    own table and must return exactly `ans`."""
    t = next((b for b in s.get("data", []) if b.get("type") == "table"), None)
    if not t or not t.get("h") or not t.get("r"):
        return ["a query step needs a table block in data (the first one is the table searched)"]
    e, h, ans = [], t["h"], s.get("ans")
    if any(not isinstance(x, str) or not re.fullmatch(r"[A-Za-z_][\w.]*", x) for x in h) or len({str(x).lower() for x in h}) != len(h):
        e.append("the searched table's columns are field names: letters, digits, _ and . with no spaces, each one different")
    if not QUERY_ROWS[0] <= len(t["r"]) <= QUERY_ROWS[1]:
        e.append(f"the searched table needs {QUERY_ROWS[0]} to {QUERY_ROWS[1]} rows, not {len(t['r'])}")
    if not isinstance(ans, list) or ans != sorted(set(ans)) or any(isinstance(a, bool) or not isinstance(a, int) for a in ans) \
            or not 0 < len(ans) < len(t["r"]) or not 0 <= ans[0] <= ans[-1] < len(t["r"]):
        e.append("ans must be the expected rows as 0-based indexes in order: at least one and not the whole table")
    if e or any(len(r) != len(h) for r in t["r"]):
        return e
    try:
        got = query.search(s.get("model"), query.table_rows(t))
    except query.QueryError as x:
        return [f"model (the model search) cannot be read: {x}"]
    return [] if got == ans else [f"the model search returns rows {got}, and ans is {ans}"]


def _words(v: object) -> int:
    return len(str(v).split())


def validate_task(ch: dict) -> list[str]:
    """docs/TASKS.md section 2: the task block and the help on every lab step."""
    e: list[str] = []
    steps = ch["lab"]["steps"]

    def text(o: object, fields: tuple, where: str) -> bool:
        """Every field a non-empty string with no em dash."""
        if not isinstance(o, dict):
            e.append(f"{where}: must be an object with {', '.join(fields)}")
            return False
        bad = [f for f in fields if not isinstance(o.get(f), str) or not o[f].strip()]
        if bad:
            e.append(f"{where}: missing {', '.join(bad)} (text)")
        e.extend(f"{where}.{f}: no em dashes (use a comma, a colon or a full stop)" for f in fields if f not in bad and "\u2014" in o[f])
        return not bad

    t = ch["task"]
    if not text(t, ("title", "obj", "owner", "skill"), "task"):
        return e
    if len(t["title"]) > 70 or re.match(r"lab\b", t["title"], re.I):
        e.append('task.title: at most 70 characters, saying what the learner does, with no "Lab 1.6:" prefix')
    if t["owner"] not in CAST:
        e.append(f"task.owner: must be one of the cast ({', '.join(CAST)})")
    hrs = t.get("hrs")
    if isinstance(hrs, bool) or not isinstance(hrs, (int, float)) or hrs <= 0 or hrs * 4 != int(hrs * 4):
        e.append("task.hrs: a number above 0 in steps of 0.25")
    text(t.get("card"), ("do", "read", "deliver"), "task.card")
    subs = t.get("subs")
    if not isinstance(subs, list) or not 1 <= len(subs) <= 3:
        e.append("task.subs: 1 to 3 deliverables")
    else:
        for i, sub in enumerate(subs):
            if text(sub, ("code", "name", "fmt"), f"task.subs[{i}]") and not re.fullmatch(r"[A-Z0-9-]{3,9}", sub["code"]):
                e.append(f"task.subs[{i}].code: 3 to 9 capitals, digits or hyphens")
    krs = t.get("krs")
    if not isinstance(krs, list) or not 2 <= len(krs) <= 4:
        e.append("task.krs: 2 to 4 key results")
    else:
        covered: list = []
        for i, kr in enumerate(krs):
            text(kr, ("t",), f"task.krs[{i}]")
            got = kr.get("steps") if isinstance(kr, dict) else None
            if not isinstance(got, list) or not got:
                e.append(f"task.krs[{i}].steps: a list of lab step numbers")
            else:
                covered += got
        numbers = [s["n"] for s in steps]
        if any(not isinstance(n, int) for n in covered):
            e.append("task.krs: steps are lab step numbers (whole numbers)")
        elif sorted(covered) != numbers:
            e.append(f"task.krs: every lab step number must appear in exactly one key result; missing {[n for n in numbers if n not in covered]}, "
                     f"more than once {sorted({n for n in covered if covered.count(n) > 1})}, not a step {sorted(set(covered) - set(numbers))}")
    m = t.get("msg")
    if text(m, ("role", "text", "why", "ref"), "task.msg"):
        if not isinstance(m.get("at"), int) or isinstance(m["at"], bool) or not 2 <= m["at"] <= len(steps):
            e.append(f"task.msg.at: a lab step number from 2 to {len(steps)} (the last step)")
        if m["role"] not in CAST:
            e.append(f"task.msg.role: must be one of the cast ({', '.join(CAST)})")
        if not 40 <= _words(m["text"]) <= 110:
            e.append(f"task.msg.text: 40 to 110 words, it has {_words(m['text'])}")
        for f in ("opt", "reasons"):
            v = m.get(f)
            if not isinstance(v, list) or len(v) != 3 or any(not isinstance(x, str) or not x.strip() for x in v) or len(set(v)) != 3:
                e.append(f"task.msg.{f}: three different texts" + (", one consequence per reply" if f == "reasons" else ""))
            elif any("\u2014" in x for x in v):
                e.append(f"task.msg.{f}: no em dashes")
        if m.get("ans") not in (0, 1, 2) or isinstance(m.get("ans"), bool):
            e.append("task.msg.ans: the index of the best reply, 0, 1 or 2")

    heads = {sec.get("h") for sec in ch["read"]}
    for s in steps:
        w = f"step {s['n']}"
        text(s, ("o",), w)
        text(s.get("help"), ("why", "h1", "h3"), f"{w} help")
        src = s.get("src")
        if not isinstance(src, list) or not 1 <= len(src) <= 3:
            e.append(f"{w}: src needs 1 to 3 sources")
            continue
        for i, x in enumerate(src):
            at = f"{w} src[{i}]"
            if not isinstance(x, dict) or x.get("k") not in ("read", "data"):
                e.append(f'{at}: k must be "read" or "data"')
                continue
            text(x, ("find",), at)
            if x["k"] == "read" and x.get("sec") not in heads:
                e.append(f"{at}: sec {x.get('sec')!r} is not the exact heading of a section in this chapter's read[]")
            n_blocks = len(s.get("data", []))
            if x["k"] == "data" and (not isinstance(x.get("block"), int) or isinstance(x["block"], bool) or not 0 <= x["block"] < n_blocks):
                e.append(f"{at}: block must be the index of one of this step's {n_blocks} data block(s)"
                         + ('; a step with no data uses "read" sources only' if not n_blocks else ""))
        e += validate_how(s, heads)
    return e


def validate_how(s: dict, heads: set) -> list[str]:
    """docs/TASKS.md section 7: the step's guide ("Show me how")."""
    w, h = f"step {s['n']} how", s.get("how")
    if h is None:
        return [f"{w}: missing (docs/TASKS.md section 7)"] if HOW_REQUIRED else []
    if not isinstance(h, dict) or not isinstance(h.get("cards"), list) or any(not isinstance(c, dict) for c in h["cards"]):
        return [f"{w}: must be an object with work and cards"]
    e: list[str] = []
    work = h.get("work")
    if not isinstance(work, str) or not work.startswith("At work, ") or not 8 <= _words(work) <= 40:
        e.append(f'{w}.work: one sentence of 8 to 40 words starting "At work, "')
    if not HOW_SHAPE.fullmatch(" ".join(str(c.get("k")) for c in h["cards"])):
        e.append(f"{w}.cards: in this order: do, where (one to three), example, you, then check if it is needed")
    job = h.get("job")
    if job is not None and (not isinstance(job, str) or not 6 <= _words(job) <= 30 or "\n" in job or "\u2014" in job or job.count("`") % 2):
        e.append(f"{w}.job: one sentence of 6 to 30 words, on one line (the first card's \"Your job in this step\")")
    n_blocks = len(s.get("data", []))
    for i, c in enumerate(h["cards"]):
        at, x, on = f"{w}.cards[{i}]", c.get("x"), c.get("on")
        lines = x.split("\n") if isinstance(x, str) else []
        if len(lines) < 2 and (not isinstance(x, str) or not 12 <= _words(x) <= 70):
            e.append(f"{at}.x: 12 to 70 words")
        # GUIDE_PATTERN.md: a card written as points has one per line; a name between backticks is drawn as a chip.
        if len(lines) > 1 and (not 2 <= len(lines) <= 4 or not 12 <= _words(x) <= 90 or any(not 4 <= _words(ln) <= 36 or ln != ln.strip() for ln in lines)):
            e.append(f"{at}.x: as points, two to four lines of 4 to 36 words each and 12 to 90 words in all, with no blank line or space at an end")
        if isinstance(x, str) and "`" in x and (c.get("k") == "check" or any(ln.count("`") % 2 for ln in lines)
                                                or (len(lines) > 1 and any(not 1 <= _words(chip) <= 6 for chip in x.split("`")[1::2]))):
            e.append(f"{at}.x: a chip is a name of 1 to 6 words between two backticks on one line; none on a check card")
        if "\u2014" in f"{x}{work}":
            e.append(f"{at}: no em dashes")
        if c.get("k") == "where":
            m = re.fullmatch(r"data:(\d+)", str(on))
            rich = "try" in h and (on == "readfirst" or (str(on).startswith("tool:") and str(on)[5:] in TOOLS))
            if not (m and int(m.group(1)) < n_blocks) and not (str(on).startswith("reading:") and str(on)[8:] in heads) and not rich:
                e.append(f'{at}.on: "data:<index of one of this step\'s {n_blocks} data block(s)>" or "reading:<exact heading of a reading section>"'
                         ', and in a guide with try also "readfirst" or "tool:<source tool>"')
        elif on is not None:
            e.append(f"{at}.on: only a where card points at a place")
    if "try" in h:
        e += validate_try(s, h["try"], f"{w}.try")
    return e


def validate_try(s: dict, t: object, w: str) -> list[str]:
    """The practice item: the step's kind of answer on other material, with its own key (GUIDE_PATTERN.md)."""
    if not isinstance(t, dict) or s["kind"] not in TRY_KINDS.get(t.get("kind"), ()):
        return [f"{w}: kind must be the step's own kind (pick, multi, fill or verdict); a write or query step takes a pick"]
    e: list[str] = []
    for f, lo, hi in (("q", 6, 60), ("yes", 6, 45), ("no", 6, 45)):
        if not isinstance(t.get(f), str) or not lo <= _words(t[f]) <= hi:
            e.append(f"{w}.{f}: {lo} to {hi} words")
    if "\u2014" in json.dumps(t, ensure_ascii=False):
        e.append(f"{w}: no em dashes")
    if any(isinstance(t.get(f), str) and t[f].count("`") % 2 for f in ("q", "yes", "no")):
        e.append(f"{w}: a chip in q, yes or no is a name between two backticks")
    d = t.get("data")
    if d is not None and (not isinstance(d, dict) or d.get("type") not in BLOCKS or any(d.get(f) in (None, "", [], {}) for f in BLOCKS[d["type"]])):
        e.append(f"{w}.data: one data block (alert, table, log or text), as in a step's data")
    kind, opt, key = t["kind"], t.get("opt") or [], t.get("key")
    if kind in ("pick", "multi"):
        picks = [key] if kind == "pick" else key
        if not 2 <= len(opt) <= 5 or len(set(opt)) != len(opt):
            e.append(f"{w}.opt: 2 to 5 different options")
        if not isinstance(picks, list) or not picks or any(isinstance(a, bool) or not isinstance(a, int) or not 0 <= a < len(opt) for a in picks):
            e.append(f"{w}.key: {'an option index' if kind == 'pick' else 'a list of option indexes'} (0-based)")
    elif kind == "fill":
        fs = t.get("fields")
        if not isinstance(fs, list) or not 1 <= len(fs) <= 2 or any(not isinstance(f, dict) or not f.get("label") or not isinstance(f.get("key"), str) or not f["key"].strip() for f in fs):
            e.append(f"{w}.fields: one or two boxes, each with label and key (text); other spellings in also")
    elif not isinstance(key, dict) or key.get("verdict") not in VERDICTS or not isinstance(key.get("escalate"), bool) or (d or {}).get("type") != "alert":
        e.append(f"{w}: a verdict practice needs key.verdict ({'/'.join(VERDICTS)}), key.escalate (true/false) and an alert block in data")
    return e


def _try_text(t: dict) -> str:
    """Everything a practice item shows or holds, as one text: none of it may be the step's own answer."""
    return json.dumps(t, ensure_ascii=False).replace("\\n", "\n").replace('\\"', '"')


def _alert_pairs(blk: dict) -> None:
    # Pairs, not an object: the web client rewrites every object key to camelCase, and these are log field names.
    if blk.get("type") == "alert" and isinstance(blk["alert"].get("fields"), dict):
        blk["alert"]["fields"] = [[k, str(v)] for k, v in blk["alert"]["fields"].items()]


# ── No answer in the help ────────────────────────────────────────────────────────────────────────────────────────────
# ponytail: a mechanical check for an answer stated outright; it cannot see a paraphrase ("the Office parent" for
# winword.exe). What counts as stated is tuned so ordinary words do not fire: see _found. A reviewer reads the rest.

def _norm(v: object) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip().lower()


def _found(needle: str, text: str) -> bool:
    """Is this answer stated in this text? Always as a whole word or phrase ("isolate" is not found in "isolated").
    - an acronym or code in capitals (TP, EDR, L2): as written, case and all, from 2 characters;
    - a value (it has a digit or one of . _ : / \\ @ % -, like 4180, 14:22, k.sh, FIN-WS-0447): any case, from 3;
    - plain words: any case, from 6 characters, so "high", "block" or "after" never fire."""
    raw = re.sub(r"\s+", " ", str(needle)).strip().rstrip(".")
    if not raw:
        return False
    if re.fullmatch(r"[A-Z][A-Z0-9]{1,7}", raw):
        return bool(re.search(rf"(?<!\w){re.escape(raw)}(?!\w)", text))
    if len(raw) < (3 if re.search(r"[\d._:/\\@%-]", raw) else 6):
        return False
    return bool(re.search(rf"(?<!\w){re.escape(raw.lower())}(?!\w)", _norm(text)))


def _answers(s: dict) -> list[tuple[str, str]]:
    """(what it is, the text) for everything that would give this step away."""
    kind, out = s["kind"], []
    if kind in ("pick", "multi"):
        out = [("the correct option", s["opt"][a]) for a in ([s["ans"]] if kind == "pick" else s["ans"])]
    elif kind == "fill":
        out = [(f"the answer to '{f['label']}'", str(v)) for f in s["fields"] for v in [f["ans"], *f.get("accept", [])]]
    elif kind == "verdict":
        a = s["ans"]
        out = [("the verdict code", a["verdict"]), ("the verdict's name", VERDICT_WORDS[a["verdict"]])]
        out += [("a right technique", t) for t in a.get("techniques", [])]
    elif kind == "write":
        # A phrase the instruction itself uses is no secret: the step asked for it.
        out = [("a required phrase", p) for group in s["must"] for p in group if not _found(p, s.get("t", ""))]
        # ponytail: the model answer is matched a sentence at a time (8 words or more), word for word.
        out += [("a sentence of the model answer", x) for x in re.split(r"(?<=[.!?])\s+|\n+", s["model"]) if _words(x) >= 8]
    elif kind == "query":
        # The model search whole, and each field term of it as written ("event_id:4625"). A value alone is no secret:
        # the question names the host or the user it asks about.
        terms = re.findall(r'[\w.]+\s*(?:>=|<=|>|<|:)\s*(?:"[^"]*"|[^\s()"]+)', s["model"])
        out = [("the model search", s["model"])] + [("a term of the model search", x) for t in terms for x in {t, re.sub(r"^([\w.]+\s*):", r"\1=", t)}]  # field=value is read as field:value
    return out


def leaks(ch: dict) -> list[str]:
    """Every place a learner-visible help or task text states an answer, naming the step and the field. The step's own
    help (o, help.*, src[].find) is checked against that step; the task's text against every step (the message's text
    only against the steps not yet answered when it arrives); and the best reply against all of it.
    The diagram is checked against every step for an option, a technique, a search or a value (a host, a time); not for
    a word the reading itself teaches ("true positive", "contain", "spraying"), so a reviewer still reads each diagram
    beside its lab. A chart is checked against its own step for what the step's evidence does not already say."""
    e: list[str] = []
    t = ch.get("task") or {}
    m = t.get("msg") or {}
    always = [(f"task.{f}", t.get(f)) for f in ("title", "obj", "skill")]
    always += [(f"task.card.{f}", (t.get("card") or {}).get(f)) for f in ("do", "read", "deliver")]
    always += [(f"task.subs[{i}].name", x.get("name")) for i, x in enumerate(t.get("subs") or [])]
    always += [(f"task.krs[{i}].t", x.get("t")) for i, x in enumerate(t.get("krs") or [])]
    msg = [("task.msg.text", m.get("text")), ("task.msg.ref", m.get("ref"))] + [(f"task.msg.opt[{i}]", x) for i, x in enumerate(m.get("opt") or [])]
    drawn = [(f"diagram.{'.'.join(map(str, at))}", v) for at, v in _at(ch.get("diagram"))]
    helps: list[tuple[str, object]] = drawn[:]
    for s in ch["lab"]["steps"]:
        h = s.get("help") or {}
        own = [("o", s.get("o"))] + [(f"help.{f}", h.get(f)) for f in ("why", "h1", "h3")]
        own += [(f"src[{i}].find", x.get("find")) for i, x in enumerate(s.get("src") or [])]
        how = s.get("how") or {}
        own += [("how.work", how.get("work")), ("how.job", how.get("job"))] + [(f"how.cards[{i}].x", c.get("x")) for i, c in enumerate(how.get("cards") or [])]
        if isinstance(how.get("try"), dict):  # the practice item's question, data, options, key and reasons
            own.append(("how.try", _try_text(how["try"])))
        helps += [(f"step {s['n']} {f}", v) for f, v in own]
        charts = [(f"data[{i}].chart.{'.'.join(map(str, at))}", v) for i, b in enumerate(s.get("data") or []) for at, v in _at(b.get("chart"))]
        for what, needle in _answers(s):
            shown = [] if _found(needle, evidence(s)) else charts
            taught = what in ("the verdict code", "the verdict's name", "a required phrase") or (s["kind"] == "fill" and not re.search(r"[\d._:/\\@%-]", needle))
            if not taught:
                shown = shown + drawn
            for f, v in shown:
                if _found(needle, v):
                    e.append(f"step {s['n']}: {f} gives away its answer ({what}: {needle!r})")
            for f, v in own:
                if isinstance(v, str) and _found(needle, v):
                    e.append(f"step {s['n']}: {f} gives away the answer ({what}: {needle!r})")
            for f, v in always + (msg if s["n"] >= m.get("at", 0) else []):
                if isinstance(v, str) and _found(needle, v):
                    e.append(f"step {s['n']}: {f} gives away its answer ({what}: {needle!r})")
    if isinstance(m.get("ans"), int) and len(m.get("opt") or []) > m["ans"]:
        best = _norm(m["opt"][m["ans"]])
        for f, v in always + msg[:2] + helps:
            if isinstance(v, str) and best in _norm(v):
                e.append(f"task.msg: {f} contains the best reply")
    return e


def _at(o: object, at: tuple = ()):
    """(path, text) of every string inside a chart or a diagram."""
    if isinstance(o, str):
        yield at, o
    elif isinstance(o, (dict, list)):
        for k, v in (o.items() if isinstance(o, dict) else enumerate(o)):
            yield from _at(v, (*at, k))


def split(ch: dict) -> tuple[dict, dict]:
    """(what the learner is sent, the keys by step number)."""
    pub = json.loads(json.dumps(ch))
    pub.pop("written", None)
    keys = {}
    for s in pub["lab"]["steps"]:
        for blk in [*s.get("data", []), ((s.get("how") or {}).get("try") or {}).get("data") or {}]:
            _alert_pairs(blk)
        k = {"kind": s["kind"], "pts": s["pts"]}
        for f in KEY_FIELDS:
            if f in s:
                k[f] = s[f] if f == "critical" else s.pop(f)  # critical stays on the step too: the desk warns on that step
        if s["kind"] == "fill":
            k["fields"] = [{"ans": f.pop("ans"), "accept": f.pop("accept", [])} for f in s["fields"]]
        if s["kind"] == "write":
            k["min_words"] = s["min_words"]
        keys[str(s["n"])] = k
    m = (pub.get("task") or {}).get("msg")
    if m:
        keys[soc.MSG] = {"kind": "msg", "pts": soc.MSG_POINTS} | {f: m.pop(f) for f in ("ans", "why", "reasons")}
    return pub, keys


def own_answers(key: dict) -> list[tuple[str, object]]:
    """(what it is, the answer as a learner would send it) for every answer one step's key itself calls right: a fill
    field's answer, each of its accepted forms, and both in lower and in upper case; a written step's model answer; a
    search step's model search; the key's own choice for the rest."""
    kind = key["kind"]
    if kind == "fill":
        best = [f["ans"] for f in key["fields"]]
        return [("the key's answers", best)] + [(f"field {i + 1} as {v!r}", best[:i] + [v] + best[i + 1:])
                                                for i, f in enumerate(key["fields"]) for v in [*f["accept"], f["ans"].lower(), f["ans"].upper()]]
    if kind in ("write", "query"):
        return [("the model answer", key["model"])]
    return [("the key's answer", key["ans"])] if kind in ("pick", "multi", "verdict") else []


def org_left(m: dict, cfg: dict, label: str = "") -> list[str]:
    """The patterns (any case) that find what is left of a chapter's own client in a copy renamed for another: its
    terms under the swap's own rule, each also in its spaced and glued form (a key accepts "ess app 07" and "essapp07"
    for ESS-APP-07, and a form with no term of its own would stay in the key, where no renamed learner can meet it),
    the client's name and host shapes, and the chapter's extra patterns. Not a plain substring scan: "ess" sits
    inside "process"."""
    kept = set(label.split("|"))  # an "AB" chapter shown at one of its own two clients keeps that one's names
    gone = [x for x in m["native"].split("|") if x not in kept]
    forms = {t.replace("-", sep) for t, v in m["terms"].items() if len(gone) == len(m["role"]) or kept & set(v) for sep in ("-", " ", "")}
    return [orgs.term_rx(forms).pattern, *[p for x in gone for p in cfg["clients"][x]["native_patterns"]], *m.get("also_native", [])]


def org_errors(name: str, ch: dict, m: dict | None = None, clients: dict | None = None) -> list[str]:
    """Stage 2 of docs/orgs/ORG_PLAN.md (C4 points 6, 7 and 9): every way this chapter's term file (_seed/soc/orgs/)
    fails to rename the chapter for another client of its slot, with the swap the server itself runs (orgs.swapper).
    Empty = for each of those clients the renamed chapter reads back to this one exactly (so nothing was merged, and
    no form of the new name was already in the chapter), none of the chapter's own client's names is left, no help
    text gives an answer away under the new names, and the renamed key marks every one of its own answers right.
    [] for a chapter that has no term file: it is the same for everyone."""
    m = m or orgs.maps().get(name)
    if not m:
        return []
    cfg = clients or orgs._file("clients") or {"slots": {}, "clients": {}}
    role, own = m.get("role") or "", (m.get("native") or "").split("|")
    known = role in ("A", "B", "AB") and len(own) == len(role) and all(x in cfg["slots"].get(s, []) and x in cfg["clients"] for x, s in zip(own, role))
    others = orgs.variants(m, cfg["slots"]) if known else []
    if not others or not m.get("terms"):
        return [f"orgs/{name}.json: needs a role, a native client of that slot (orgs/clients.json) and terms"]
    e: list[str] = []
    src = {k: v for k, v in ch.items() if k != "written"}  # the build log is never sent to a learner
    for o in others:
        w = f"orgs/{name}.json for {o}"
        need = [cfg["slots"][s] for s in role]  # each term serves one slot: every client of it but the chapter's own
        if any(not any(all(isinstance(v.get(c), str) and v[c].strip() for c in slot if c not in own) for slot in need) for v in m["terms"].values()):
            e.append(f"{w}: a term has no form for this client")
            continue
        want = o.split("|")
        ps = {t: next(v[x] for x in want if x in v) for t, v in m["terms"].items() if set(want) & set(v)}
        out = orgs.walk(src, orgs.swapper(ps))
        if orgs.walk(out, orgs.swapper({v: k for k, v in ps.items()})) != src:
            e.append(f"{w}: the renamed chapter does not read back to the chapter as written (two terms share a form, or one of the new forms is already in the chapter)")
        pats = org_left(m, cfg, o)
        e += [f"{w}: {x.group(0)!r} still names the chapter's own client, in {s[max(0, x.start() - 30):x.end() + 30]!r}"
              for s in soc._strings(out) for pat in pats for x in re.finditer(pat, s, re.I)]
        e += [f"{w}: {x}" for x in leaks(out) + (diagram_errors(out["diagram"]) if "diagram" in out else [])]  # a longer name must still fit its box
        pub, ks = split(out)
        for n, key in ks.items():
            step = next((s for s in pub["lab"]["steps"] if str(s["n"]) == n), None)
            for what, a in own_answers(key):
                try:
                    # ponytail: a model answer is marked by the keyword check alone (no step is passed): with the step,
                    # the copy check would refuse it as lifted from the model answer, which it is.
                    ok = soc.grade(key, a, None if key["kind"] == "write" else step)["passed"]
                except soc.BadAnswer as x:
                    ok = False
                    what += f" ({x})"
                if not ok:
                    e.append(f"{w}: step {n}: the renamed key does not mark {what} right")
    return e


def glossary_errors(g: object) -> list[str]:
    """docs/TASKS.md section 3."""
    if not isinstance(g, list) or not g:
        return ["must be a list of terms"]
    e, ids = [], [t.get("id") if isinstance(t, dict) else None for t in g]
    for i, t in enumerate(g):
        w = f"term {i + 1} ({ids[i]!r})"
        if not isinstance(t, dict) or any(not isinstance(t.get(f), str) or not t[f].strip() for f in ("id", "name", "def")):
            e.append(f"{w}: needs id, name and def (text)")
        elif not re.fullmatch(r"[a-z0-9-]+", t["id"]) or ids.count(t["id"]) > 1:
            e.append(f"{w}: id must be lower-case letters, digits or hyphens, and used once")
        if isinstance(t, dict) and (not isinstance(t.get("forms"), list) or not t["forms"] or any(not isinstance(f, str) or not f.strip() for f in t["forms"])):
            e.append(f"{w}: forms must list at least one way the term is written")
    return e


def load(name: str) -> dict:
    return json.loads((SRC / f"{name}.json").read_text(encoding="utf-8"))


def main(argv: list[str]) -> int:
    only = argv[argv.index("--check") + 1 :] if "--check" in argv else None
    if only == []:
        print("--check needs a chapter id, such as V1-C06")
        return 2
    names = only or sorted(p.stem for p in SRC.glob("V*-C*.json"))
    bad = 0
    content, keys, written, no_task, no_diagram = {}, {}, [], [], []
    for name in names:
        try:
            ch = load(name)
        except (OSError, json.JSONDecodeError) as x:
            print(f"{name}: cannot read ({x})")
            bad += 1
            continue
        errs = validate(ch, name)
        errs = errs or org_errors(name, ch)  # a chapter shown under other clients' names: its term file must still cover it
        if "task" not in ch:
            no_task.append(name)
            if TASK_REQUIRED:
                errs.append("no task block (docs/TASKS.md section 2)")
        if "diagram" not in ch:
            no_diagram.append(name)
            if DIAGRAM_REQUIRED:
                errs.append("no diagram (docs/CHAPTER_CONTRACT.md)")
        for err in errs:
            print(f"{name}: {err}")
        bad += bool(errs)
        if not errs:
            content[name], keys[name] = split(ch)
            written += [f"- {name}: {w}" for w in ch.get("written", [])]
            if ch.get("task"):  # every task block is ours: the source chapters have labs, not tasks
                written.append(f"- {name}: The task brief ({ch['task']['title']}), its key results and deliverables, the Inbox message from the "
                               f"{ch['task']['msg']['role']} with its three replies, and every step's done-when line, hints, sources and guide"
                               + (", and the checked first step that replaced read-and-tick" if ch["task"].get("converted") else "") + ".")
    # Stage 2 of docs/orgs/ORG_PLAN.md: the client identities and the term list of each renamed chapter are ours.
    for stem, m in ({} if only else {"clients": orgs._file("clients") or {}} | orgs.maps()).items():
        written += [f"- orgs/{stem}: {w}" for w in m.get("written", [])]
        if stem != "clients" and stem not in names:
            print(f"orgs/{stem}.json: there is no chapter {stem}")
            bad += 1
    gloss, g = SEED / "soc" / "glossary.json", None
    if gloss.exists() and not only:
        try:
            g = json.loads(gloss.read_text(encoding="utf-8"))
            errs = glossary_errors(g)
        except json.JSONDecodeError as x:
            errs = [f"cannot read ({x})"]
        for err in errs:
            print(f"glossary.json: {err}")
        bad += bool(errs)
    if no_task and not TASK_REQUIRED:
        print(f"warning: {len(no_task)} chapter(s) have no task block yet (docs/TASKS.md): {' '.join(no_task)}")
    if no_diagram and not DIAGRAM_REQUIRED:
        print(f"warning: {len(no_diagram)} chapter(s) have no diagram yet (docs/CHAPTER_CONTRACT.md): {' '.join(no_diagram)}")
    if bad:
        print(f"{bad} of {len(names) + (g is not None)} file(s) failed")
        return 1
    if only:
        print(f"{len(names)} chapter(s) valid")
        return 0
    order = sorted(content, key=lambda c: (content[c]["volume"], content[c]["n"]))
    for cid, tid in soc.task_ids({"order": order, "chapters": content}).items():
        if "task" in content[cid]:
            content[cid]["task"]["id"] = tid
    if g is not None:
        (SEED / "soc_glossary.json").write_text(json.dumps(g, ensure_ascii=False), encoding="utf-8")
    (SEED / "soc_content.json").write_text(json.dumps({"order": order, "chapters": content}, ensure_ascii=False), encoding="utf-8")
    (SEED / "soc_keys.json").write_text(json.dumps(keys, ensure_ascii=False), encoding="utf-8")
    (SEED / "soc" / "WRITTEN.md").write_text(
        "# SOC content the platform wrote (not in the source chapters), for review\n\n" + "\n".join(written) + "\n", encoding="utf-8"
    )
    print(f"{len(order)} chapters ({len(order) - len(no_task)} with a task), {sum(len(k) - (soc.MSG in k) for k in keys.values())} lab steps, "
          f"{len(written)} platform-written items logged" + (f", {len(g)} glossary terms" if g is not None else ""))
    import build_checks  # the knowledge checks and exams cite chapter sections, so they are built after the chapters
    import build_queues  # the triage queues' section of WRITTEN.md is put back after the rewrite above
    import orgs_check  # the term files once more, by the script that proved them: also a term that no longer appears, and a client's form inside another's

    return build_checks.main() or build_queues.main() or orgs_check.main()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
