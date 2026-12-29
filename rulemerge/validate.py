"""Checks the four files when they are read, so a wrong file stops everything loudly and names itself.
A rule that is quietly skipped because of a typo is far worse than one that refuses to start."""
import re

from .logic import Logic

STATUSES = ("open", "live", "rejected", "retired")
QUESTIONS = ("meaning", "approval", "conflict", "check", "retire", "redefine")
TYPES = ("number", "yes_no", "choice")
_int = lambda v: type(v) is int
_text = lambda v: isinstance(v, str) and v != ""


def _fail(name, what): raise ValueError(f"{name}: {what}")


def valid_name(value, what="word"):
    """Facts, actions, definitions and roles are lowercase letters, digits and underscores, starting with a letter."""
    if not (isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_]*", value)):
        raise ValueError(f"{value!r} is not a valid {what} name. Use lowercase letters, digits and underscores, starting with a letter")
    return value


def _named(file, value, what):
    try: valid_name(value, what)
    except ValueError as e: _fail(file, str(e))


def check(files, vocabulary, team, rules, decisions):
    """Fills in empty sections, then raises ValueError('<file>: <what is wrong>') for anything the engine can't trust."""
    f = {k: str(v) for k, v in files.items()}
    _vocabulary(f["vocabulary"], vocabulary)
    _people(f["people"], team, vocabulary)
    logic = Logic(vocabulary, sorted({p["role"] for p in team["people"].values()}))
    for n, d in vocabulary["definitions"].items():
        if p := logic.problem(d["means"], (n,)): _fail(f["vocabulary"], f"definition '{n}': {p}")
        if "proposed" in d: _proposed(f["vocabulary"], n, d["proposed"], logic)
    _rules(f["rules"], rules, logic)
    _decisions(f["decisions"], decisions)


def _section(name, data, key):
    if not isinstance(data.setdefault(key, {}), dict): _fail(name, f"'{key}' must be an object")
    return data[key]


def _vocabulary(name, v):
    if not isinstance(v, dict): _fail(name, "must be an object")
    seen = set()
    for kind in ("facts", "actions", "definitions"):
        for w, d in _section(name, v, kind).items():
            _named(name, w, kind[:-1])
            if w in seen: _fail(name, f"'{w}' is used twice")
            seen.add(w)
            if not isinstance(d, dict): _fail(name, f"{kind[:-1]} '{w}' must be an object")
            if kind == "definitions":
                if not isinstance(d.get("means"), dict) or not _int(d.get("version")): _fail(name, f"definition '{w}' needs 'means' and a whole-number 'version'")
                continue
            if d.get("type") not in TYPES: _fail(name, f"{kind[:-1]} '{w}': type must be one of {', '.join(TYPES)}")
            if d["type"] == "number":
                for lim in ("min", "max"):
                    if lim in d and not _int(d[lim]): _fail(name, f"{kind[:-1]} '{w}': {lim} must be a whole number")
                if d.get("min", 0) > d.get("max", 0) and "min" in d and "max" in d: _fail(name, f"{kind[:-1]} '{w}': min is above max")
            if d["type"] == "choice" and not (isinstance(d.get("choices"), list) and d["choices"] and all(isinstance(c, str) for c in d["choices"])):
                _fail(name, f"{kind[:-1]} '{w}': choices must be a list of words")


def _people(name, t, v):
    if not isinstance(t, dict): _fail(name, "must be an object")
    people, owners = _section(name, t, "people"), _section(name, t, "owners")
    for i, p in people.items():
        if not isinstance(p, dict) or not _text(p.get("role")): _fail(name, f"person '{i}' needs a role")
        _named(name, p["role"], "role")
    for w, roles in owners.items():
        if not (isinstance(roles, list) and roles and all(_text(r) for r in roles)): _fail(name, f"owners of '{w}' must be a list of roles")
        for r in roles: _named(name, r, "role")
    for w in [*v["actions"], *v["definitions"]]:          # a word nobody owns could never be approved
        if w not in owners: _fail(name, f"'{w}' has no owner. Add it under 'owners'")


def _rules(name, rules, logic):
    if not isinstance(rules, list): _fail(name, "must be a list")
    ids = set()
    for r in rules:
        if not isinstance(r, dict) or not _text(r.get("id")): _fail(name, "every rule needs an id")
        i = r["id"]
        if i in ids: _fail(name, f"id '{i}' is used twice")
        ids.add(i)
        if r.get("status") not in STATUSES: _fail(name, f"rule '{i}': status {r.get('status')!r} is not one of {', '.join(STATUSES)}")
        for part in ("when", "then"):
            if part not in r: _fail(name, f"rule '{i}' has no '{part}'")
            if p := logic.problem(r[part]): _fail(name, f"rule '{i}' ({part}): {p}")
        if not _text(r.get("text")): _fail(name, f"rule '{i}' needs its 'text'")
        if not _text(r.get("by")): _fail(name, f"rule '{i}' needs 'by', the id of who proposed it")
        g = r.get("gives_way_to")
        if not (isinstance(g, list) and all(isinstance(x, list) and all(isinstance(y, str) for y in x) for x in g)): _fail(name, f"rule '{i}': gives_way_to must be a list of lists of rule ids")
        if not (isinstance(r.get("approved_by"), list) and all(isinstance(x, str) for x in r["approved_by"])): _fail(name, f"rule '{i}': approved_by must be a list of people ids")
        if "question" in r: _question(name, f"rule '{i}'", r["question"])
        _settled(name, f"rule '{i}'", r)
        if "meanings" in r:
            if not isinstance(r["meanings"], list): _fail(name, f"rule '{i}': meanings must be a list")
            for m in r["meanings"]:
                for part in ("when", "then"):
                    if not isinstance(m, dict) or part not in m: _fail(name, f"rule '{i}': every entry in 'meanings' needs '{part}'")
                    if p := logic.problem(m[part]): _fail(name, f"rule '{i}' (meanings, {part}): {p}")


def _question(name, where, q):
    ok = (isinstance(q, dict) and q.get("about") in QUESTIONS and isinstance(q.get("votes"), dict) and isinstance(q.get("needs"), list)
          and all(isinstance(q.get(k), list) and all(isinstance(x, str) for x in q[k]) for k in ("ask", "options")))
    if not ok: _fail(name, f"{where}: its open 'question' is malformed. It needs 'about' ({', '.join(QUESTIONS)}), 'ask', 'options', 'votes' and 'needs'")


def _settled(name, where, item):
    s = item.get("settled", [])
    if not (isinstance(s, list) and all(isinstance(x, list) and len(x) == 2 and isinstance(x[0], str) and isinstance(x[1], list)
                                        and all(isinstance(y, str) for y in x[1]) for x in s)):
        _fail(name, f"{where}: settled must be a list of [rule id, list of rule ids]")


def _proposed(name, word, p, logic):
    where = f"definition '{word}' (proposed change)"
    if not (isinstance(p, dict) and _text(p.get("id")) and _text(p.get("by")) and isinstance(p.get("means"), dict) and isinstance(p.get("approved_by"), list)):
        _fail(name, f"{where}: 'proposed' needs 'id', 'by', 'means' and 'approved_by'")
    if problem := logic.problem(p["means"], (word,)): _fail(name, f"{where}: {problem}")
    if "question" in p: _question(name, where, p["question"])
    _settled(name, where, p)


def _decisions(name, log):
    if not isinstance(log, list): _fail(name, "must be a list")
    for d in log:
        if not isinstance(d, dict) or not _text(d.get("id")) or not _text(d.get("kind")): _fail(name, "every entry needs an id and a kind")
        if d["kind"] == "check" and not (isinstance(d.get("action"), dict) and isinstance(d.get("facts"), dict) and isinstance(d.get("approved_by"), list) and "ref" in d):
            _fail(name, f"check '{d['id']}' is missing its action, facts, approved_by or ref")
