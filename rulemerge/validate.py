"""Checks the four files when they are read, so a wrong file stops everything loudly and names
itself. A rule that is quietly skipped because of a typo is far worse than one that refuses to
start."""
import re

from .logic import Logic

STATUSES = ("open", "live", "rejected", "retired")
QUESTIONS = ("meaning", "approval", "conflict", "check", "retire", "redefine")
TYPES = ("number", "yes_no", "choice")


def valid_name(value, what="word"):
    """Facts, actions, definitions and roles are lowercase letters, digits and underscores,
    starting with a letter."""
    if not (isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_]*", value)):
        raise ValueError(f"{value!r} is not a valid {what} name. Use lowercase letters, digits "
                         "and underscores, starting with a letter")
    return value


def check(files, vocabulary, team, rules, decisions):
    """Fills in empty sections, then raises ValueError('<file>: <what is wrong>') for anything
    the engine can't trust."""
    names = {kind: str(path) for kind, path in files.items()}
    _vocabulary(names["vocabulary"], vocabulary)
    _people(names["people"], team, vocabulary)
    logic = Logic(vocabulary, sorted({person["role"] for person in team["people"].values()}))
    for word, definition in vocabulary["definitions"].items():
        problem = logic.problem(definition["means"], (word,))
        if problem:
            _fail(names["vocabulary"], f"definition '{word}': {problem}")
        if "proposed" in definition:
            _proposed(names["vocabulary"], word, definition["proposed"], logic)
    _rules(names["rules"], rules, logic)
    _decisions(names["decisions"], decisions)


# ---------------------------------------------------------------- small checks

def _fail(file, what):
    raise ValueError(f"{file}: {what}")


def _is_int(value):
    return type(value) is int          # True and False are not numbers here


def _is_text(value):
    return isinstance(value, str) and value != ""


def _is_text_list(value):
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _named(file, value, what):
    try:
        valid_name(value, what)
    except ValueError as error:
        _fail(file, str(error))


def _section(file, data, key):
    """data[key], created empty if it is not there."""
    if not isinstance(data.setdefault(key, {}), dict):
        _fail(file, f"'{key}' must be an object")
    return data[key]


# ---------------------------------------------------------------- vocabulary.json

def _vocabulary(file, vocabulary):
    if not isinstance(vocabulary, dict):
        _fail(file, "must be an object")
    seen = set()
    for section in ("facts", "actions", "definitions"):
        kind = section[:-1]                         # "facts" -> "fact"
        for word, spec in _section(file, vocabulary, section).items():
            _named(file, word, kind)
            if word in seen:
                _fail(file, f"'{word}' is used twice")
            seen.add(word)
            if not isinstance(spec, dict):
                _fail(file, f"{kind} '{word}' must be an object")
            if kind == "definition":
                if not isinstance(spec.get("means"), dict) or not _is_int(spec.get("version")):
                    _fail(file, f"definition '{word}' needs 'means' and a whole-number 'version'")
            else:
                _type(file, f"{kind} '{word}'", spec)


def _type(file, where, spec):
    """A fact or action: its type, and the limits that go with it."""
    if spec.get("type") not in TYPES:
        _fail(file, f"{where}: type must be one of {', '.join(TYPES)}")
    if spec["type"] == "number":
        for limit in ("min", "max"):
            if limit in spec and not _is_int(spec[limit]):
                _fail(file, f"{where}: {limit} must be a whole number")
        if "min" in spec and "max" in spec and spec["min"] > spec["max"]:
            _fail(file, f"{where}: min is above max")
    if spec["type"] == "choice":
        choices = spec.get("choices")
        if not (_is_text_list(choices) and choices):
            _fail(file, f"{where}: choices must be a list of words")


# ---------------------------------------------------------------- people.json

def _people(file, team, vocabulary):
    if not isinstance(team, dict):
        _fail(file, "must be an object")
    people = _section(file, team, "people")
    owners = _section(file, team, "owners")
    for id, person in people.items():
        if not isinstance(person, dict) or not _is_text(person.get("role")):
            _fail(file, f"person '{id}' needs a role")
        _named(file, person["role"], "role")
    for word, roles in owners.items():
        if not (isinstance(roles, list) and roles and all(_is_text(role) for role in roles)):
            _fail(file, f"owners of '{word}' must be a list of roles")
        for role in roles:
            _named(file, role, "role")
    # a word nobody owns could never be approved
    for word in [*vocabulary["actions"], *vocabulary["definitions"]]:
        if word not in owners:
            _fail(file, f"'{word}' has no owner. Add it under 'owners'")


# ---------------------------------------------------------------- rules.json

def _rules(file, rules, logic):
    if not isinstance(rules, list):
        _fail(file, "must be a list")
    ids = set()
    for rule in rules:
        if not isinstance(rule, dict) or not _is_text(rule.get("id")):
            _fail(file, "every rule needs an id")
        id = rule["id"]
        if id in ids:
            _fail(file, f"id '{id}' is used twice")
        ids.add(id)
        _rule(file, f"rule '{id}'", rule, logic)


def _rule(file, where, rule, logic):
    if rule.get("status") not in STATUSES:
        _fail(file, f"{where}: status {rule.get('status')!r} is not one of {', '.join(STATUSES)}")
    for part in ("when", "then"):
        if part not in rule:
            _fail(file, f"{where} has no '{part}'")
        problem = logic.problem(rule[part])
        if problem:
            _fail(file, f"{where} ({part}): {problem}")
    if not _is_text(rule.get("text")):
        _fail(file, f"{where} needs its 'text'")
    if not _is_text(rule.get("by")):
        _fail(file, f"{where} needs 'by', the id of who proposed it")
    groups = rule.get("gives_way_to")
    if not (isinstance(groups, list) and all(_is_text_list(group) for group in groups)):
        _fail(file, f"{where}: gives_way_to must be a list of lists of rule ids")
    if not _is_text_list(rule.get("approved_by")):
        _fail(file, f"{where}: approved_by must be a list of people ids")
    if "question" in rule:
        _question(file, where, rule["question"])
    _settled(file, where, rule)
    if "meanings" in rule:
        _meanings(file, where, rule["meanings"], logic)


def _meanings(file, where, meanings, logic):
    if not isinstance(meanings, list):
        _fail(file, f"{where}: meanings must be a list")
    for meaning in meanings:
        for part in ("when", "then"):
            if not isinstance(meaning, dict) or part not in meaning:
                _fail(file, f"{where}: every entry in 'meanings' needs '{part}'")
            problem = logic.problem(meaning[part])
            if problem:
                _fail(file, f"{where} (meanings, {part}): {problem}")


# ---------------------------------------------------------------- waiting changes

def _question(file, where, question):
    ok = (isinstance(question, dict)
          and question.get("about") in QUESTIONS
          and isinstance(question.get("votes"), dict)
          and isinstance(question.get("needs"), list)
          and all(_is_text_list(question.get(key)) for key in ("ask", "options")))
    if not ok:
        _fail(file, f"{where}: its open 'question' is malformed. It needs 'about' "
                    f"({', '.join(QUESTIONS)}), 'ask', 'options', 'votes' and 'needs'")


def _settled(file, where, item):
    """Answers held until every clash is settled: [[rule that gives way, [the others]], ...]"""
    settled = item.get("settled", [])
    ok = isinstance(settled, list) and all(
        isinstance(entry, list) and len(entry) == 2
        and isinstance(entry[0], str) and _is_text_list(entry[1])
        for entry in settled)
    if not ok:
        _fail(file, f"{where}: settled must be a list of [rule id, list of rule ids]")


def _proposed(file, word, proposed, logic):
    where = f"definition '{word}' (proposed change)"
    ok = (isinstance(proposed, dict)
          and _is_text(proposed.get("id"))
          and _is_text(proposed.get("by"))
          and isinstance(proposed.get("means"), dict)
          and isinstance(proposed.get("approved_by"), list))
    if not ok:
        _fail(file, f"{where}: 'proposed' needs 'id', 'by', 'means' and 'approved_by'")
    problem = logic.problem(proposed["means"], (word,))
    if problem:
        _fail(file, f"{where}: {problem}")
    if "question" in proposed:
        _question(file, where, proposed["question"])
    _settled(file, where, proposed)


# ---------------------------------------------------------------- decisions.json

def _decisions(file, log):
    if not isinstance(log, list):
        _fail(file, "must be a list")
    for entry in log:
        if (not isinstance(entry, dict)
                or not _is_text(entry.get("id"))
                or not _is_text(entry.get("kind"))):
            _fail(file, "every entry needs an id and a kind")
        if entry["kind"] != "check":
            continue
        complete = (isinstance(entry.get("action"), dict)
                    and isinstance(entry.get("facts"), dict)
                    and isinstance(entry.get("approved_by"), list)
                    and "ref" in entry)
        if not complete:
            _fail(file, f"check '{entry['id']}' is missing its action, facts, approved_by or ref")
