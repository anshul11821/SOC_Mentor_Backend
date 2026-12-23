"""The strict learner test (docs/TASKS.md section 7): work a task from what the learner is sent, then score it.

    python scripts/blind.py show V1-C01              the chapter as the learner gets it (no key), read from the source file
    python scripts/blind.py score V1-C01 answers.json   answers = {"1": ..., "2": ..., "m": 1}, graded by app/soc.py
    python scripts/blind.py show V1-C12 --org american-media-networks-corp     the same two, as a learner of that client
    python scripts/blind.py score V1-C12 answers.json --org american-media-networks-corp

--org <client label> (docs/orgs/ORG_PLAN.md C4 point 10): the task under that client's names, renamed by the swap the
server runs (app/orgs.py), and scored against the key renamed the same way. It is refused for a chapter that has no
term file, and for the chapter's own client, which is the chapter as written.

Answer shapes: pick = option index; multi = [indexes]; fill = ["text", ...]; write = "text"; query = "the search";
verdict = {"verdict": "TP|BTP|FP|IND", "escalate": true|false, "techniques": ["T1059.001"]}; "m" = reply index.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_soc  # noqa: E402
from app import orgs, soc  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")
args = sys.argv[1:]
org = args.pop(args.index("--org") + 1) if "--org" in args else None
cmd, name, *rest = [a for a in args if a != "--org"]
ch = build_soc.load(name)
if org:
    ps = orgs.pairs(name, org)
    if not ps:
        sys.exit(f"{name} is not renamed for {org!r}: it has no term file in _seed/soc/orgs/, or that is its own client, or the label is not one of its slot")
    ch = orgs.walk(ch, orgs.swapper(ps))
pub, keys = build_soc.split(ch)
if cmd == "show":
    print(json.dumps(pub, ensure_ascii=False, indent=1))
    sys.exit(0)
answers = json.loads(Path(rest[0]).read_text(encoding="utf-8"))
bad = 0
for n, key in keys.items():
    if n not in answers:
        print(f"step {n}: NOT ANSWERED")
        bad += 1
    elif key["kind"] == "msg":
        ok = answers[n] == key["ans"]
        bad += not ok
        print(f"reply: {'right' if ok else 'WRONG'}" + ("" if ok else f" (best {key['ans']}: {key['why']})"))
    else:
        # The step is passed in: a search runs over this copy's own table, and a written answer lifted from the evidence
        # or the model answer scores nothing, as on the server.
        r = soc.grade(key, answers[n], next(s for s in pub["lab"]["steps"] if str(s["n"]) == n))
        bad += not r["passed"]
        print(f"step {n} ({key['kind']}): {'right' if r['passed'] else 'WRONG'} {r['score']}/{key['pts']}"
              + ("" if r["passed"] else f"\n   check saw: {json.dumps(r['detail'], ensure_ascii=False)[:600]}\n   key: {json.dumps(soc.reveal(key), ensure_ascii=False)[:900]}"))
print(f"{len(keys) - bad} of {len(keys)} right")
sys.exit(1 if bad else 0)
