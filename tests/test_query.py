"""The typed-search evaluator (app/query.py): what it reads, what it refuses, and that a refusal is one plain sentence.

Runs alone too: python tests/test_query.py
"""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from app.query import QueryError, search, table_rows  # noqa: E402


def test_the_search_reads_what_the_help_promises_and_refuses_the_rest_in_plain_words():
    h = ["time", "host", "event_id", "user", "bytes", "detail"]
    rows = [dict(zip(h, r)) for r in (
        ["2026-08-05T01:58:10Z", "FS-02", "4624", "p.nair", "120", "logon type 3"],
        ["2026-08-05T02:14:07Z", "FS-02", "4625", "P.Nair", "9", "bad password"],
        ["2026-08-05T02:40:00Z", "FS-03", "4624", "svc-backup", "20480", "net user /add"],
        ["2026-08-05T03:00:04Z", "fs-02", "4624", "p.naidu", "1000", "logon type 10"])]
    run = lambda q: search(q, rows)  # noqa: E731
    assert run("host:FS-02") == [0, 1, 3] and run("HOST:fs-02 EVENT_ID:4624") == [0, 3]            # no case; implicit AND
    assert run("event_id:4625 OR host:FS-03 AND user:svc*") == [1, 2]                            # AND before OR
    assert run("(event_id:4625 OR host:FS-03) AND user:svc*") == [2]                             # brackets
    assert run("NOT host:FS-02") == [2] and run("host:fs-02 and not event_id:4624") == [1]       # NOT, lower-case words
    assert run('detail:"net user /add"') == [2] and run('"bad password"') == [1]                  # quotes; a bare value
    assert run("user:p.na*") == [0, 1, 3] and run("user:*nair") == [0, 1] and run("detail:*type*") == [0, 3]
    assert run("bytes>=1000") == [2, 3] and run("bytes < 100") == [1]                             # numbers, not text
    assert search("bytes>100", [{"bytes": "mixed"}, {"bytes": "312"}]) == [1]                    # a cell that is no number never matches one
    assert run('time>="2026-08-05T02:00" AND time<2026-08-05T03:00') == [1, 2]                    # times, quoted or not
    assert run("4624") == [0, 2, 3] and run("user:nobody") == []
    assert run("host=FS-03") == [2] and run("event_id = 4625 OR bytes=20480") == [1, 2]             # the equals sign of the chapter's own examples
    for bad, said in (("usr:p.nair", 'no field called "usr"'), ("host:FS-02 AND", "term was expected"), ("(host:FS-02", "never closed"),
                      ("host:FS-02)", "no opening bracket"), ('user:"p.nair', "double quote"), ("host:", "no value"), ("OR host:x", "OR needs"),
                      ("   ", "Type a search"), ("host:" + "a" * 300, "too long"), ("(" * 9 + "host:x" + ")" * 9, "Too many brackets"),
                      ("http://x.example", 'no field called "http"'), (None, "Type a search")):
        try:
            search(bad, rows)
        except QueryError as x:
            assert said in str(x), (bad, str(x))
            assert "Traceback" not in str(x) and len(str(x)) < 260
        else:
            raise AssertionError(f"{bad!r} was read")


FOREIGN = (("bytes:[100 TO 200]", "Write bytes>=100 and bytes<=200."), ("bytes:{100 to *}", "Write bytes>=100."), ("bytes:>=100", "write bytes>=100."),
           ("bytes: > 100", "write bytes>100."), ("host:FS-02 && event_id:4625", "Write and between"), ("event_id:4624||event_id:4625", "Write or between"),
           ("!host:FS-02", "Write not host:FS-02."), ("!(host:x)", "Write not before the term."), ("-host:FS-02", "Write not host:FS-02."),
           ("host!=FS-02", "Write not host:FS-02."), ("user:10.20.3.0/24", "Write user:10.20.3.*."), ("NOT 10.20.0.0/20", "Write 10.20.*, which is a wider range."))


def test_a_form_from_another_search_language_is_refused_with_the_form_to_use():
    rows = [{"host": "FS-02", "event_id": "4624", "user": "-", "bytes": "120"}, {"host": "a && b", "event_id": "!x", "user": "10.20.3.0/24", "bytes": "9"}]
    for q, says in FOREIGN:
        try:
            search(q, rows)
        except QueryError as x:
            assert says in str(x), (q, str(x))
        else:
            raise AssertionError(f"{q!r} was read")
    assert search("-", rows) == [0] and search("user:-", rows) == [0] and search("host:FS-02 -x", rows) == []   # an empty cell's own text; a plain word
    assert search('"a && b"', rows) == search('"!x"', rows) == search('user:"10.20.3.0/24"', rows) == [1]       # quoted text is only looked for


def test_every_typed_search_step_still_reads_its_model_answer_and_every_value_in_its_table():
    seed = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "_seed")
    load = lambda f: json.load(open(os.path.join(seed, f), encoding="utf8"))  # noqa: E731
    keys, n = load("soc_keys.json"), 0
    for cid, ch in load("soc_content.json")["chapters"].items():
        for s in (ch.get("lab") or {}).get("steps") or []:
            if s["kind"] != "query":
                continue
            n, key, rows = n + 1, keys[cid][str(s["n"])], table_rows(next(b for b in s["data"] if b["type"] == "table"))
            assert search(key["model"], rows) == key["ans"], (cid, s["n"])
            for i, r in enumerate(rows):
                for h, v in r.items():
                    if v and not set(v) & set(' ()"'):   # what a learner may type without quotes
                        assert i in search(f"{h}:{v}", rows), (cid, s["n"], h, v)
    assert n


def test_a_table_block_becomes_rows_keyed_by_its_headers():
    assert table_rows({"h": ["time", "user"], "r": [["02:14", "p.nair"]]}) == [{"time": "02:14", "user": "p.nair"}]
    assert search("x:1", []) == []   # an empty table matches nothing rather than naming a field it does not have


if __name__ == "__main__":
    test_the_search_reads_what_the_help_promises_and_refuses_the_rest_in_plain_words()
    test_a_form_from_another_search_language_is_refused_with_the_form_to_use()
    test_every_typed_search_step_still_reads_its_model_answer_and_every_value_in_its_table()
    test_a_table_block_becomes_rows_keyed_by_its_headers()
    print("test_query.py: all checks passed")
