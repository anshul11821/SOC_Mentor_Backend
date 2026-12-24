#!/usr/bin/env python3
"""Run every Sigma rule under rules/sigma/ against tests/true_positive/<rule>.jsonl and
tests/benign/<rule>.jsonl. Exit 1 if a true-positive event is missed, a benign event fires,
a rule is malformed, or a runnable rule has no datasets.

EVALUATOR LIMIT (single-event matching only). Supported: field equality (case-insensitive for
strings, * and ? wildcards), lists as OR, null values, modifiers contains / startswith / endswith /
re / all / lt / lte / gt / gte, dotted field paths into nested events, and a condition made of
and / or / not / parentheses / "1 of selection_*" / "all of selection_*" / "1 of them" / "all of them".
NOT supported: aggregation (count ... by ...), timeframe, correlation, keyword (bare string)
selections, and any other modifier (base64, cidr, windash, ...). A rule with `x_not_run` or a
condition containing '|' is skipped with a printed note; an unsupported modifier raises, never
silently mismatches. Requires only PyYAML.
"""
import fnmatch
import json
import pathlib
import re
import sys
import uuid

import yaml

ROOT = pathlib.Path(__file__).resolve().parent
REQUIRED = ["title", "id", "status", "description", "author", "date", "tags", "logsource",
            "detection", "falsepositives", "level"]


class Unsupported(Exception):
    pass


def get(ev, key):
    if key in ev:
        return ev[key]
    cur = ev
    for part in key.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def match_one(actual, mods, exp):
    if exp is None:
        return actual in (None, "")
    if actual is None:
        return False
    if len(mods) > 1:
        raise Unsupported(f"modifier chain {mods}")
    mod = mods[0] if mods else None
    if mod in ("lt", "lte", "gt", "gte"):
        try:
            a, e = float(actual), float(exp)
        except (TypeError, ValueError):
            return False
        return {"lt": a < e, "lte": a <= e, "gt": a > e, "gte": a >= e}[mod]
    if mod == "re":
        return re.search(str(exp), str(actual)) is not None
    a, e = str(actual).lower(), str(exp).lower()
    if mod == "contains":
        return e in a
    if mod == "startswith":
        return a.startswith(e)
    if mod == "endswith":
        return a.endswith(e)
    if mod is None:
        if "*" in e or "?" in e:
            return re.fullmatch(fnmatch.translate(e), a) is not None or fnmatch.fnmatchcase(a, e)
        return a == e
    raise Unsupported(f"modifier {mod}")


def match_field(ev, spec, expected):
    name, *mods = spec.split("|")
    want_all = "all" in mods
    mods = [m for m in mods if m != "all"]
    actual = get(ev, name)
    exps = expected if isinstance(expected, list) else [expected]
    res = [match_one(actual, mods, e) for e in exps]
    return all(res) if want_all else any(res)


def match_selection(ev, sel):
    if isinstance(sel, dict):
        return all(match_field(ev, k, v) for k, v in sel.items())
    if isinstance(sel, list) and all(isinstance(x, dict) for x in sel):
        return any(match_selection(ev, x) for x in sel)
    raise Unsupported("keyword selection")


def eval_condition(cond, results):
    toks = re.findall(r"\(|\)|[^\s()]+", cond)
    pos = 0

    def peek():
        return toks[pos] if pos < len(toks) else None

    def take():
        nonlocal pos
        pos += 1
        return toks[pos - 1]

    def p_or():
        v = p_and()
        while peek() == "or":
            take()
            r = p_and()
            v = v or r
        return v

    def p_and():
        v = p_not()
        while peek() == "and":
            take()
            r = p_not()
            v = v and r
        return v

    def p_not():
        if peek() == "not":
            take()
            return not p_not()
        return p_atom()

    def p_atom():
        t = take()
        if t == "(":
            v = p_or()
            if take() != ")":
                raise Unsupported("unbalanced parentheses")
            return v
        if t in ("1", "all") and peek() == "of":
            take()
            pat = take()
            names = list(results) if pat == "them" else [n for n in results if fnmatch.fnmatchcase(n, pat)]
            vals = [results[n] for n in names]
            return bool(vals) and (any(vals) if t == "1" else all(vals))
        if t not in results:
            raise Unsupported(f"unknown selection {t}")
        return results[t]

    v = p_or()
    if pos != len(toks):
        raise Unsupported(f"trailing tokens in condition: {cond}")
    return v


def fires(rule, ev):
    det = rule["detection"]
    results = {k: match_selection(ev, v) for k, v in det.items() if k not in ("condition", "timeframe")}
    return eval_condition(det["condition"], results)


def load_events(path):
    out = []
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.strip():
            try:
                out.append((i, json.loads(line)))
            except json.JSONDecodeError as e:
                raise ValueError(f"{path}:{i}: {e}")
    return out


def main():
    failures, ran, skipped = [], 0, 0
    for path in sorted((ROOT / "rules" / "sigma").rglob("*.yml")):
        name = path.stem
        rule = yaml.safe_load(path.read_text(encoding="utf-8"))
        missing = [k for k in REQUIRED if k not in rule]
        if missing:
            failures.append(f"{name}: missing required fields {missing}")
            continue
        try:
            uuid.UUID(str(rule["id"]))
        except ValueError:
            failures.append(f"{name}: id is not a UUID")
            continue
        if rule.get("x_not_run") or "|" in str(rule["detection"].get("condition", "")):
            skipped += 1
            print(f"SKIP {name}: {rule.get('x_not_run') or 'aggregation in condition'}")
            continue
        tp_f, bn_f = ROOT / "tests" / "true_positive" / f"{name}.jsonl", ROOT / "tests" / "benign" / f"{name}.jsonl"
        if not (tp_f.exists() and bn_f.exists()):
            failures.append(f"{name}: missing dataset file(s)")
            continue
        try:
            tps, bns = load_events(tp_f), load_events(bn_f)
            if len(tps) < 3 or len(bns) < 3:
                failures.append(f"{name}: needs >=3 true-positive and >=3 benign events ({len(tps)}/{len(bns)})")
            bad = [f"{name}: true-positive line {i} MISSED" for i, e in tps if not fires(rule, e)]
            bad += [f"{name}: benign line {i} FIRED" for i, e in bns if fires(rule, e)]
        except (Unsupported, ValueError) as e:
            failures.append(f"{name}: {e}")
            continue
        failures += bad
        ran += 1
        print(f"{'FAIL' if bad else 'ok  '} {name} (tp {len(tps)}, benign {len(bns)})")
    print(f"\n{ran} rules run, {skipped} skipped, {len(failures)} problem(s)")
    for f in failures:
        print("  " + f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
