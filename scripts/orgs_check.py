"""Proof for the stage 2 term maps (backend/_seed/soc/orgs/). Run from backend/: python scripts/orgs_check.py

For each chapter in orgs/ and each other client of its slot, applies the map as a single-pass, case-insensitive,
case-preserving whole-term swap to the chapter's learner-facing text (everything but `written`) and its key, and
reports: (a) a canonical term left behind, (b) a term that matched inside a longer word, (c) two source terms with
one target. Also: (d) the swap read back gives the canonical text, (e) a target form already in the canonical text,
(f) a form of one client inside a form of another. Exit 0 only when all are empty.
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import orgs  # noqa: E402  (only for which clients a term file has to serve; the swap below is this script's own)

SEED = Path(__file__).resolve().parent.parent / "_seed"
ORGS = SEED / "soc" / "orgs"
WORD = "A-Za-z0-9"


def load(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def swapper(pairs):
    """One pass, longest first, whole match (no letter or digit on either side), re.I. The replacement takes the
    case of what it matched: exactly as listed -> as listed; else all lower, all upper, or as listed. The exact-match
    first rule is what lets an acronym target (ESSG) read back to a mixed-case source (American Media).
    This is the rule WP8's orgs.swapper must copy."""
    if not pairs:
        return lambda s: s
    low = {k.lower(): (k, v) for k, v in pairs.items()}
    alt = "|".join(re.escape(k) for k in sorted(low, key=len, reverse=True))
    rx = re.compile(rf"(?<![{WORD}])(?:{alt})(?![{WORD}])", re.I)

    def one(m):
        g = m.group(0)
        k, v = low[g.lower()]
        return v if g == k else v.lower() if g.islower() else v.upper() if g.isupper() else v

    return lambda s: rx.sub(one, s)


def walk(o, f):
    if isinstance(o, str):
        return f(o)
    if isinstance(o, dict):
        return {k: walk(v, f) for k, v in o.items()}
    if isinstance(o, list):
        return [walk(v, f) for v in o]
    return o


def strs(o, p=""):
    if isinstance(o, str):
        yield p, o
    elif isinstance(o, dict):
        for k, v in o.items():
            yield from strs(v, f"{p}/{k}")
    elif isinstance(o, list):
        for i, v in enumerate(o):
            yield from strs(v, f"{p}/{i}")


def main():
    cfg = load(ORGS / "clients.json")
    cl, slots = cfg["clients"], cfg["slots"]
    keys = load(SEED / "soc_keys.json")
    bad, shown = [], []
    for f in sorted(ORGS.glob("V*.json")):
        cid, m = f.stem, load(f)
        ch = load(SEED / "soc" / "chapters" / f"{cid}.json")
        ch.pop("written", None)  # the build log is not learner-facing
        canon = {"chapter": ch, "key": keys[cid]}
        nat, terms = m["native"], m["terms"]
        own, others = nat.split("|"), orgs.variants(m, slots)  # role "AB": two clients in one label, joined by "|"
        if len(own) != len(m["role"]) or any(x not in slots[s] for x, s in zip(own, m["role"])):
            bad.append(f"{cid}: native {nat} is not a client of slot {m['role']}")
        rx_all = re.compile(rf"(?<![{WORD}])(?:{'|'.join(re.escape(k) for k in sorted(terms, key=len, reverse=True))})(?![{WORD}])", re.I)
        n_terms = dict.fromkeys(terms, 0)  # whole-term matches, longest first, so a host is not also counted as its company name
        low_t = {t.lower(): t for t in terms}
        for _, s in strs(canon):
            for x in rx_all.finditer(s):
                n_terms[low_t[x.group(0).lower()]] += 1
        shown.append(f"{cid} (native {nat}): " + ", ".join(f"{t} x{n}" for t, n in n_terms.items()))
        for t, n in n_terms.items():
            if not n:
                bad.append(f"{cid}: term {t!r} no longer appears (stale entry)")
        if len({t.lower() for t in terms}) != len(terms):
            bad.append(f"(c) {cid}: two source terms differ only in case")
        for o in others:
            want = o.split("|")
            if any(not any(set(slots[s]) - set(own) <= set(v) for s in m["role"]) for v in terms.values()):
                bad.append(f"{cid}: a term has no form for {o}")
                continue
            pairs = {t: next(v[x] for x in want if x in v) for t, v in terms.items() if set(want) & set(v)}
            fwd, back = swapper(pairs), swapper({v: k for k, v in pairs.items()})
            # (c) one target from two sources
            seen = {}
            for s, t in pairs.items():
                if t.lower() in seen:
                    bad.append(f"(c) {cid}->{o}: {seen[t.lower()]!r} and {s!r} both map to {t!r}")
                seen[t.lower()] = s
            # (b) a source term inside a longer word: raw hit not covered by a whole-term match
            rx_whole = re.compile(rf"(?<![{WORD}])(?:{'|'.join(re.escape(k) for k in sorted(pairs, key=len, reverse=True))})(?![{WORD}])", re.I)
            for p, s in strs(canon):
                spans = [x.span() for x in rx_whole.finditer(s)]
                for t in pairs:
                    for x in re.finditer(re.escape(t), s, re.I):
                        if not any(a <= x.start() and x.end() <= b for a, b in spans):
                            bad.append(f"(b) {cid}->{o}: {t!r} inside a longer word at {p}: ...{s[max(0, x.start()-15):x.end()+15]!r}")
            out = walk(canon, fwd)
            # (a) canonical term left behind: the map's own terms, plus the native client's patterns
            pats = [rx_whole.pattern] + [p for x in own if x not in want for p in cl[x]["native_patterns"]] + m.get("also_native", [])  # also_native: a chapter's own extra pattern, e.g. a bare word too short to be a term
            for p, s in strs(out):
                for pat in pats:
                    for x in re.finditer(pat, s, re.I):
                        bad.append(f"(a) {cid}->{o}: left behind {x.group(0)!r} at {p}")
            # (d) read back gives the canonical text
            if walk(out, back) != canon:
                bad.append(f"(d) {cid}->{o}: swapping back does not give the canonical text")
            # (e) a target form already in the canonical text would be read back wrongly
            tgt = re.compile(rf"(?<![{WORD}])(?:{'|'.join(re.escape(v) for v in pairs.values())})(?![{WORD}])", re.I)
            for p, s in strs(canon):
                for x in tgt.finditer(s):
                    bad.append(f"(e) {cid}->{o}: target form {x.group(0)!r} already in the canonical text at {p}")
            # host shape of the target: every renamed host is <site>-<role>-<number>, a site code from the target's card
            sites = "|".join(s for x in want for s in cl[x]["site_codes"])
            for src, v in pairs.items():
                if re.fullmatch(r"[A-Z]+-[A-Z]+-\d+", src) and not re.fullmatch(rf"(?:{sites})-[A-Z]+-\d+", v):
                    bad.append(f"{cid}->{o}: host {src} -> {v} does not fit <{sites}>-<role>-<number>")
    # (f) forms of one client inside forms of another
    forms = {c: {x for k in ("name", "name_short", "short", "label", "domain", "corp_domain", "host_prefix", "netbios") for x in [cl[c][k]]} for c in cl}
    for a in cl:
        for b in cl:
            if a != b:
                for x in forms[a]:
                    for y in forms[b]:
                        if x.lower() in y.lower():
                            bad.append(f"(f) {a} form {x!r} is inside {b} form {y!r}")
    print("\n".join(shown))
    print("(a) left behind, (b) inside a word, (c) shared target, (d) read back, (e) target already present, (f) cross-client: "
          + ("all empty" if not bad else f"{len(bad)} problem(s)"))
    print("\n".join(bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
