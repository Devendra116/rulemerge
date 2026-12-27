"""Turns conditions into Z3 and answers two questions: can these rules conflict, and is this action allowed?
Knows nothing about people, files, or any subject."""
from z3 import (And, Bool, BoolVal, Implies, Int, IntVal, Not, Or, Solver, String, StringVal,
                is_true, sat, substitute, unsat)

COMPARE = {
    "equals": lambda b, v: b == v,
    "more_than": lambda b, v: b > v, "at_least": lambda b, v: b >= v,
    "less_than": lambda b, v: b < v, "at_most": lambda b, v: b <= v,
    "one_of": lambda b, v: Or([b == x for x in v]),
}


KEYS = {"all", "any", "not", "approval", "definition", "fact", "action", "is", "value"}
FORMS = ("all", "any", "not", "approval", "definition", "fact", "action")


class CannotDecide(Exception):
    """Z3 ran out of time. Never treat this as 'no conflict'."""


class Logic:
    def __init__(self, vocabulary, roles):
        self.facts, self.actions, self.definitions = vocabulary["facts"], vocabulary["actions"], vocabulary["definitions"]
        self.words = self.facts | self.actions
        make = {"number": Int, "yes_no": Bool, "choice": String}
        # every Z3 name starts with its kind (fact:, action:, approval:, look:), so a user's word can never collide with another kind
        self.box = {w: make[d["type"]](f"{'fact' if w in self.facts else 'action'}:{w}") for w, d in self.words.items()}
        self.approval = {r: Bool(f"approval:{r}") for r in roles}

    # -------------------------------------------------------------- conditions

    def problem(self, c, seen=()):
        """Why a condition can't be used, or None. Answers for any input, however malformed; it never raises."""
        if not isinstance(c, dict): return "a condition must be an object"
        if extra := sorted(map(str, set(c) - KEYS)): return f"unknown key '{extra[0]}'"
        forms = [k for k in FORMS if k in c]
        if len(forms) != 1: return "a condition must say exactly one thing: " + (" and ".join(forms) + " together is too many" if forms else "none found")
        form = forms[0]
        if form in ("all", "any"):
            if not isinstance(c[form], list): return f"'{form}' needs a list"
            return next((p for x in c[form] if (p := self.problem(x, seen))), None)
        if form == "not": return self.problem(c["not"], seen)
        word = c[form]
        if not isinstance(word, str): return f"'{form}' needs a name"
        if form == "approval":
            return None if word in self.approval and c.get("is") in ("required", "skipped") else f"unknown approval '{word}'"
        if form == "definition":
            if word in seen: return f"'{word}' is defined by itself"
            d = self.definitions.get(word)
            return self.problem(d["means"], (*seen, word)) if d else f"unknown word '{word}'"
        d = (self.facts if form == "fact" else self.actions).get(word)
        if d is None: return f"unknown word '{word}'"
        if not isinstance(c.get("is"), str) or c["is"] not in COMPARE: return f"unknown comparison '{c.get('is')}'"
        if "value" not in c: return f"'{word}' needs a value"
        if c["is"] not in ("equals", "one_of") and d["type"] != "number": return f"'{word}' is not a number"
        if c["is"] == "one_of" and not (isinstance(c["value"], list) and c["value"]): return f"'one_of' needs a list of values for '{word}'"
        return next((p for v in (c["value"] if c["is"] == "one_of" else [c["value"]]) if (p := self.bad_value(word, v))), None)

    def bad_value(self, word, v):
        d = self.words.get(word)
        if d is None: return f"unknown word '{word}'"
        if d["type"] == "number": ok = type(v) is int and d.get("min", v) <= v <= d.get("max", v)
        elif d["type"] == "yes_no": ok = type(v) is bool
        else: ok = v in d["choices"]
        return None if ok else f"{v!r} is not a valid value for '{word}'"

    def mentions(self, c):
        """Every word and approval a condition uses, following definitions."""
        for block in ("all", "any"):
            if block in c: return set().union(*[self.mentions(x) for x in c[block]])
        if "not" in c: return self.mentions(c["not"])
        if "approval" in c: return {f"approval:{c['approval']}"}
        if "definition" in c: return {c["definition"]} | self.mentions(self.definitions[c["definition"]]["means"])
        return {c.get("fact") or c["action"]}

    def z3(self, c):
        if "all" in c: return And([self.z3(x) for x in c["all"]] or [BoolVal(True)])
        if "any" in c: return Or([self.z3(x) for x in c["any"]] or [BoolVal(False)])
        if "not" in c: return Not(self.z3(c["not"]))
        if "approval" in c: return self.approval[c["approval"]] if c["is"] == "required" else Not(self.approval[c["approval"]])
        if "definition" in c: return self.z3(self.definitions[c["definition"]]["means"])
        return COMPARE[c["is"]](self.box[c.get("fact") or c["action"]], c["value"])

    def rule(self, r, everyone):
        """WHEN this, THEN that, except where the rule gives way to a group of others."""
        when = {x["id"]: x["when"] for x in everyone}
        gives_way = [And([self.z3(when[i]) for i in g]) for g in r["gives_way_to"] if all(i in when for i in g)]
        return Implies(And(self.z3(r["when"]), *[Not(g) for g in gives_way]), self.z3(r["then"]))

    # -------------------------------------------------------------- questions

    def limits(self, words):
        out = []
        for w, d in words.items():
            if "min" in d: out.append(self.box[w] >= d["min"])
            if "max" in d: out.append(self.box[w] <= d["max"])
            if d["type"] == "choice": out.append(Or([self.box[w] == x for x in d["choices"]]))
        return out

    def fill(self, values):
        wrap = lambda v: BoolVal(v) if isinstance(v, bool) else IntVal(v) if isinstance(v, int) else StringVal(v)
        return [(self.box[w], wrap(v)) for w, v in values.items()]

    @staticmethod
    def solver(*parts):
        s = Solver(); s.set("timeout", 5000)
        for p in parts: s.add(p)
        return s

    @staticmethod
    def ask(s):
        answer = s.check()
        if answer not in (sat, unsat): raise CannotDecide("Z3 ran out of time")
        return answer == sat

    def conflicts(self, rules, about, facts=None, rounds=5000):
        """Yields (rule ids, example): the smallest groups including `about` that leave no possible action.
        Searches every situation the vocabulary allows, or only `facts` if given."""
        logic = {r["id"]: self.rule(r, rules) for r in rules}
        look = {i: Bool(f"look:{i}") for i in logic}
        search = self.solver(self.limits(self.facts), look[about], [b == v for b, v in self.fill(facts or {})])
        for _ in range(rounds):
            if not self.ask(search): return
            m = search.model()                                       # 1. invent a situation
            value = lambda b: m.eval(b, model_completion=True)
            here = [(self.box[w], value(self.box[w])) for w in self.facts]
            fits = lambda ids: self.solver(self.limits(self.actions), [substitute(logic[i], *here) for i in ids])
            group = [i for i in logic if is_true(value(look[i]))]
            s = fits(group)
            if self.ask(s):                                          # 2. an action works: make it fail next time
                a = s.model()
                act = [(b, a.eval(b, model_completion=True)) for b in [*(self.box[w] for w in self.actions), *self.approval.values()]]
                search.add(Or([And(look[i], Not(substitute(logic[i], *act))) for i in logic]))
            else:                                                    # 3. none works: keep only the rules to blame
                for i in list(group):
                    rest = [x for x in group if x != i]
                    if not self.ask(fits(rest)): group = rest
                if about in group: yield group, {w: _plain(v) for w, (_, v) in zip(self.facts, here)}
                search.add(Not(And([look[i] for i in group])))
        raise CannotDecide("too many situations to search")

    def judge(self, r, everyone, facts, action, approvals):
        """One rule against one real action: 'kept', 'broken' or 'unknown'."""
        pairs = self.fill(facts | action) + [(b, BoolVal(role in approvals)) for role, b in self.approval.items()]
        rule = substitute(self.rule(r, everyone), *pairs)
        free = self.limits({w: d for w, d in self.words.items() if w not in facts and w not in action})
        if not self.ask(self.solver(free, Not(rule))): return "kept"
        return "unknown" if self.ask(self.solver(free, rule)) else "broken"

    def cannot_hold(self, c, facts):
        """True only when `c` is false for these facts whatever the action and approvals are. A fact not given could be anything."""
        free = self.limits({w: d for w, d in self.facts.items() if w not in facts})
        return not self.ask(self.solver(free, self.limits(self.actions), substitute(self.z3(c), *self.fill(facts))))

    def holds(self, c, facts):
        return not self.ask(self.solver(self.limits(self.facts), Not(substitute(self.z3(c), *self.fill(facts)))))


def _plain(v):
    s = str(v)
    return s == "True" if s in ("True", "False") else int(s) if s.lstrip("-").isdigit() else s.strip('"')
