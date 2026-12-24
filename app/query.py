"""The search a learner types on a `query` step, run over that step's own table (docs/TASKS.md section 8).

    search('host:ESS-FS-02 AND event_id:4624 AND time>=02:00', rows) -> [3, 7, 9]     the indexes of the matching rows

It reads like the Wazuh dashboard's query language (DQL), which the home lab teaches, so the habit carries over:
  field:value      the whole cell equals the value; capitals are ignored in field names and in values. field=value is
                   read the same way, because the SIEM chapter's own examples are written with an equals sign
  field:"a b"      double quotes keep spaces (and colons) in one value
  * at an end      user:p.*  starts with, image:*.exe  ends with, detail:*create*  holds, field:*  any value
  > >= < <=        a number as a number (a cell that is not one never matches); anything else, times included, as text
  AND OR NOT ( )   NOT binds tightest, then AND, then OR; two terms with nothing between them are joined with AND
  a bare value     4625 or "net user" matches a row where any field equals it (wildcards as above)
It is a filter over a list of dicts and nothing else: no database, no file, no eval, no regular expression built from
the learner's text. A search it cannot read raises QueryError with one plain sentence, never a traceback.

ponytail: a time is compared as text, which is right while one column prints one format (ISO and hh:mm:ss both sort
as text). Parse dates if a table ever mixes formats.
ponytail: no field:(a OR b) group, no ranges, no escaped quote inside a value. Add them when a step needs one. What other
search languages write for these is refused with the form to use (_foreign), because no hits looks like proof of nothing.
web/src/lib/siem.ts reads a search the same way (its `exact` mode): change both together.
"""

from __future__ import annotations

import operator
import re

MAX_LEN = 300   # characters; longer is refused before it is read
MAX_DEPTH = 8   # brackets inside brackets
_OPS = {">": operator.gt, ">=": operator.ge, "<": operator.lt, "<=": operator.le}
_TOKEN = re.compile(r'''\s*(?:(?P<paren>[()])
    | (?P<field>[A-Za-z_][\w.]*)\s*(?P<op>>=|<=|>|<|:|=)\s*(?P<val>"[^"]*"|[^\s()"]+)?
    | (?P<word>"[^"]*"|[^\s()"]+))''', re.X)


class QueryError(ValueError):
    """The search could not be read. The message is one sentence for the learner."""


def _like(cell: str, v: str) -> bool:
    """Does the cell match the value? Both are lower case. A star at an end means "anything here"."""
    core, lead, trail = v.strip("*"), v.startswith("*"), v.endswith("*")
    return core in cell if lead and trail else cell.endswith(core) if lead else cell.startswith(core) if trail else cell == v


def _compare(op: str, cell: str, value: str) -> bool:
    """A number in the search is compared as a number, and a cell that is not one ("mixed") never matches it."""
    try:
        want = float(value)
    except ValueError:
        return _OPS[op](cell.lower(), value.lower())
    try:
        return _OPS[op](float(cell), want)
    except ValueError:
        return False


def _foreign(field: str | None, value: str, rest: str) -> str | None:
    """What Lucene, KQL and Splunk write and this search does not read: the sentence with the form to use, or None.
    siem.ts `foreign`, word for word. `value` stood without quotes and `rest` is the search from there on. A "-" on its
    own stays a value, because the tables print it for an empty cell; quoted text is never refused."""
    f, text = field or "", " To look for the text itself, put it in double quotes."
    if field is not None:
        if m := re.match(r"[\[{]\s*([^\s\]}]+)\s+to\s+([^\s\]}]+)\s*[\]}]", rest, re.I):
            ends = [f"{f}{op}{v}" for op, v in ((">=", m[1]), ("<=", m[2])) if v != "*"]
            return f"A range in brackets is not read here. Write {' and '.join(ends) or f + ':*'}."
        if m := re.match(r'([<>]=?)(?:\s+(?=[0-9]))?("[^"]*"|[^\s()"=][^\s()"]*)', rest):
            return f"Leave out the colon: write {f}{m[1]}{m[2]}."
    if (m := re.fullmatch(r"((?:[0-9]{1,3}\.){3}[0-9]{1,3})/([0-9]{1,2})", value)) and 8 <= int(m[2]) < 32:
        start = ".".join(m[1].split(".")[:int(m[2]) // 8])
        return (f"An address range with a slash is not read here. Write {f and f + ':'}{start}.*"
                f"{', which is a wider range' if int(m[2]) % 8 else ''}.{text}")
    if m := re.search(r"&&|\|\|", value):
        return f'"{m[0]}" is not read here. Write {"and" if m[0] == "&&" else "or"} between the two terms.{text}'
    if field is not None:
        return None
    if m := re.fullmatch(r"([^!]+)!=(.*)", value):
        return f'"!=" is not read here. Write not {m[1]}:{m[2] or "value"}.{text}'
    if re.match(r"!|-(?:[^\W\d]|@)[^\s:<>=]*[:<>=]", value):
        return f'"{value[0]}" for "not" is not read here. Write not {value[1:] or "before the term"}.{text}'
    return None


def _tokens(q: str) -> list[tuple]:
    """("(",) (")",) ("kw", "AND") or ("term", field or None, op, value)."""
    if q.count('"') % 2:
        raise QueryError('A double quote (") is opened and never closed.')
    out, pos = [], 0
    while m := _TOKEN.match(q, pos):
        pos = m.end()
        bare = m["val"] or m["word"]
        if bare and bare[0] != '"' and (why := _foreign(m["field"], bare, q[pos - len(bare):])):
            raise QueryError(why)
        if m["field"] and m["val"] is None:
            raise QueryError(f'"{m["field"]}{m["op"]}" has no value after it.')
        word = m["word"] or ""
        out.append((m["paren"],) if m["paren"] else ("term", m["field"], ":" if m["op"] == "=" else m["op"], m["val"].strip('"')) if m["field"]
                   else ("kw", word.upper()) if word.upper() in ("AND", "OR", "NOT") else ("term", None, ":", word.strip('"')))
    return out


def _compile(tokens: list[tuple], names: dict[str, str]):
    """The row test for a token list. `names` is lower-case field name -> the row's own key."""
    pos = 0

    def peek():
        return tokens[pos] if pos < len(tokens) else None

    def term(depth: int):
        nonlocal pos
        t = peek()
        if t is None:
            raise QueryError("The search stops where a term was expected. Finish it or remove the last word.")
        pos += 1
        if t == ("kw", "NOT"):
            inner = term(depth)
            return lambda r: not inner(r)
        if t == ("(",):
            if depth >= MAX_DEPTH:
                raise QueryError("Too many brackets inside brackets.")
            inner = either(depth + 1)
            if peek() != (")",):
                raise QueryError("A bracket is opened and never closed.")
            pos += 1
            return inner
        if t[0] != "term":
            raise QueryError("A closing bracket has no opening bracket." if t == (")",) else f"{t[1]} needs a term on each side of it.")
        _, field, op, value = t
        v = value.lower()
        if field is None:
            return lambda r: any(_like(str(c).lower(), v) for c in r.values())
        key = names.get(field.lower())
        if key is None:
            raise QueryError(f'There is no field called "{field}". This table has: {", ".join(names.values())}. '
                             "To search for a value with a colon or an equals sign in it, put it in double quotes.")
        return (lambda r: _like(str(r[key]).lower(), v)) if op == ":" else (lambda r: _compare(op, str(r[key]), value))

    def both(depth: int):
        nonlocal pos
        left = term(depth)
        while (t := peek()) is not None and t not in ((")",), ("kw", "OR")):
            pos += t == ("kw", "AND")  # the word is optional: two terms side by side are joined with AND
            left = (lambda a, b: lambda r: a(r) and b(r))(left, term(depth))
        return left

    def either(depth: int):
        nonlocal pos
        left = both(depth)
        while peek() == ("kw", "OR"):
            pos += 1
            left = (lambda a, b: lambda r: a(r) or b(r))(left, both(depth))
        return left

    test = either(0)
    if peek() is not None:  # only a ")" stops either() early
        raise QueryError("A closing bracket has no opening bracket.")
    return test


def search(q: object, rows: list[dict]) -> list[int]:
    """The indexes of the rows the search matches, in the table's order. QueryError when it cannot be read."""
    if not isinstance(q, str) or not q.strip():
        raise QueryError("Type a search first.")
    if len(q) > MAX_LEN:
        raise QueryError(f"That search is too long: {MAX_LEN} characters at most.")
    if not rows:
        return []
    test = _compile(_tokens(q), {k.lower(): k for k in rows[0]})
    return [i for i, r in enumerate(rows) if test(r)]


def table_rows(block: dict) -> list[dict]:
    """A chapter's table block ({"h": headers, "r": rows of cells}) as the rows a search runs over."""
    return [dict(zip(block["h"], r)) for r in block["r"]]
