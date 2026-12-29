"""Turns conditions into Z3 and answers two questions: can these rules conflict, and is this
action allowed? Knows nothing about people, files, or any subject.

A condition is a small dict, for example {"fact": "some_word", "is": "at_least", "value": 5},
or "all" / "any" / "not" around other conditions.
"""
from z3 import (And, Bool, BoolVal, Implies, Int, IntVal, Not, Or, Solver, String, StringVal,
                is_true, sat, substitute, unsat)

COMPARE = {
    "equals": lambda box, value: box == value,
    "more_than": lambda box, value: box > value,
    "at_least": lambda box, value: box >= value,
    "less_than": lambda box, value: box < value,
    "at_most": lambda box, value: box <= value,
    "one_of": lambda box, values: Or([box == value for value in values]),
}

KEYS = {"all", "any", "not", "approval", "definition", "fact", "action", "is", "value"}
FORMS = ("all", "any", "not", "approval", "definition", "fact", "action")
APPROVAL = "approval:"       # how an approval is told apart from a word


class CannotDecide(Exception):
    """Z3 ran out of time. Never treat this as 'no conflict'."""


class Logic:
    def __init__(self, vocabulary, roles):
        self.facts = vocabulary["facts"]
        self.actions = vocabulary["actions"]
        self.definitions = vocabulary["definitions"]
        self.words = self.facts | self.actions
        # One Z3 variable per word and per approval. Every name starts with its kind
        # (fact:, action:, approval:, look:), so a user's word can never collide with another kind.
        make = {"number": Int, "yes_no": Bool, "choice": String}
        self.box = {}
        for word, spec in self.words.items():
            kind = "fact" if word in self.facts else "action"
            self.box[word] = make[spec["type"]](f"{kind}:{word}")
        self.approval = {role: Bool(f"{APPROVAL}{role}") for role in roles}

    # -------------------------------------------------------------- reading conditions

    def problem(self, condition, seen=()):
        """Why a condition can't be used, or None. Answers for any input, however malformed;
        it never raises. `seen` holds the definitions already being expanded."""
        if not isinstance(condition, dict):
            return "a condition must be an object"
        extra = sorted(map(str, set(condition) - KEYS))
        if extra:
            return f"unknown key '{extra[0]}'"
        forms = [form for form in FORMS if form in condition]
        if len(forms) != 1:
            found = " and ".join(forms) + " together is too many" if forms else "none found"
            return f"a condition must say exactly one thing: {found}"

        form = forms[0]
        if form in ("all", "any"):
            return self._list_problem(form, condition[form], seen)
        if form == "not":
            return self.problem(condition["not"], seen)
        word = condition[form]
        if not isinstance(word, str):
            return f"'{form}' needs a name"
        if form == "approval":
            if word in self.approval and condition.get("is") in ("required", "skipped"):
                return None
            return f"unknown approval '{word}'"
        if form == "definition":
            return self._definition_problem(word, seen)
        return self._comparison_problem(form, word, condition)

    def _list_problem(self, form, items, seen):
        if not isinstance(items, list):
            return f"'{form}' needs a list"
        for item in items:
            problem = self.problem(item, seen)
            if problem:
                return problem
        return None

    def _definition_problem(self, name, seen):
        if name in seen:
            return f"'{name}' is defined by itself"
        definition = self.definitions.get(name)
        if not definition:
            return f"unknown word '{name}'"
        return self.problem(definition["means"], (*seen, name))

    def _comparison_problem(self, form, word, condition):
        """For a single test: one word, one comparison, one value."""
        spec = (self.facts if form == "fact" else self.actions).get(word)
        if spec is None:
            return f"unknown word '{word}'"
        comparison = condition.get("is")
        if not isinstance(comparison, str) or comparison not in COMPARE:
            return f"unknown comparison '{comparison}'"
        if "value" not in condition:
            return f"'{word}' needs a value"
        if comparison not in ("equals", "one_of") and spec["type"] != "number":
            return f"'{word}' is not a number"

        values = [condition["value"]]
        if comparison == "one_of":
            values = condition["value"]
            if not (isinstance(values, list) and values):
                return f"'one_of' needs a list of values for '{word}'"
        for value in values:
            problem = self.bad_value(word, value)
            if problem:
                return problem
        return None

    def bad_value(self, word, value):
        """Why this value doesn't fit the word, or None."""
        spec = self.words.get(word)
        if spec is None:
            return f"unknown word '{word}'"
        if spec["type"] == "number":
            fits = (type(value) is int
                    and spec.get("min", value) <= value <= spec.get("max", value))
        elif spec["type"] == "yes_no":
            fits = type(value) is bool
        else:
            fits = value in spec["choices"]
        return None if fits else f"{value!r} is not a valid value for '{word}'"

    def mentions(self, condition):
        """Every word and approval a condition uses, following definitions."""
        for form in ("all", "any"):
            if form in condition:
                return set().union(*[self.mentions(item) for item in condition[form]])
        if "not" in condition:
            return self.mentions(condition["not"])
        if "approval" in condition:
            return {f"{APPROVAL}{condition['approval']}"}
        if "definition" in condition:
            name = condition["definition"]
            return {name} | self.mentions(self.definitions[name]["means"])
        return {condition.get("fact") or condition["action"]}

    # -------------------------------------------------------------- turning them into Z3

    def z3(self, condition):
        if "all" in condition:
            return And([self.z3(item) for item in condition["all"]] or [BoolVal(True)])
        if "any" in condition:
            return Or([self.z3(item) for item in condition["any"]] or [BoolVal(False)])
        if "not" in condition:
            return Not(self.z3(condition["not"]))
        if "approval" in condition:
            approved = self.approval[condition["approval"]]
            return approved if condition["is"] == "required" else Not(approved)
        if "definition" in condition:
            return self.z3(self.definitions[condition["definition"]]["means"])
        box = self.box[condition.get("fact") or condition["action"]]
        return COMPARE[condition["is"]](box, condition["value"])

    def rule(self, rule, everyone):
        """WHEN this, THEN that, except where the rule gives way to a group of others."""
        when = {other["id"]: other["when"] for other in everyone}
        # it gives way only while every rule of a group is present and applies
        gives_way = [And([self.z3(when[id]) for id in group])
                     for group in rule["gives_way_to"]
                     if all(id in when for id in group)]
        applies = And(self.z3(rule["when"]), *[Not(group) for group in gives_way])
        return Implies(applies, self.z3(rule["then"]))

    def limits(self, words):
        """The values each word may take: its min, max and choices."""
        limits = []
        for word, spec in words.items():
            if "min" in spec:
                limits.append(self.box[word] >= spec["min"])
            if "max" in spec:
                limits.append(self.box[word] <= spec["max"])
            if spec["type"] == "choice":
                limits.append(Or([self.box[word] == choice for choice in spec["choices"]]))
        return limits

    def fill(self, values):
        """Pairs of (variable, known value), ready to be put into a formula."""
        def constant(value):
            if isinstance(value, bool):
                return BoolVal(value)
            if isinstance(value, int):
                return IntVal(value)
            return StringVal(value)

        return [(self.box[word], constant(value)) for word, value in values.items()]

    @staticmethod
    def solver(*parts):
        solver = Solver()
        solver.set("timeout", 5000)          # milliseconds
        for part in parts:
            solver.add(part)
        return solver

    @staticmethod
    def ask(solver):
        """True if something satisfies the solver, False if nothing can."""
        answer = solver.check()
        if answer not in (sat, unsat):
            raise CannotDecide("Z3 ran out of time")
        return answer == sat

    # -------------------------------------------------------------- questions

    def conflicts(self, rules, about, facts=None, rounds=5000):
        """Yields (rule ids, example): the smallest groups including `about` that leave no possible
        action. Searches every situation the vocabulary allows, or only `facts` if given.

        It repeats three steps:
          1. invent a situation, and a group of rules that might clash in it
          2. if some action satisfies the group, rule that action out and try again
          3. if none does, shrink the group to the rules to blame and report it
        """
        formulas = {rule["id"]: self.rule(rule, rules) for rule in rules}
        # look[id] is true when that rule is part of the group being tried
        look = {id: Bool(f"look:{id}") for id in formulas}
        known = [box == value for box, value in self.fill(facts or {})]
        search = self.solver(self.limits(self.facts), look[about], known)

        for _ in range(rounds):
            if not self.ask(search):
                return                                   # nothing left to try
            model = search.model()

            # 1. the situation and group the solver came up with
            situation = [(self.box[word], _value(model, self.box[word])) for word in self.facts]
            group = [id for id in formulas if is_true(_value(model, look[id]))]

            solver = self._actions_that_fit(formulas, group, situation)
            if self.ask(solver):
                # 2. an action works: next time the group must include a rule that forbids it
                search.add(self._must_forbid(solver.model(), formulas, look))
                continue

            # 3. no action works
            group = self._only_to_blame(formulas, group, situation)
            if about in group:
                example = {word: _plain(value)
                           for word, (_, value) in zip(self.facts, situation)}
                yield group, example
            search.add(Not(And([look[id] for id in group])))     # don't report it twice
        raise CannotDecide("too many situations to search")

    def _actions_that_fit(self, formulas, ids, situation):
        """A solver looking for an action that keeps all these rules in this situation."""
        here = [substitute(formulas[id], *situation) for id in ids]
        return self.solver(self.limits(self.actions), here)

    def _only_to_blame(self, formulas, group, situation):
        """Drop every rule the clash does not depend on."""
        for id in list(group):
            without = [other for other in group if other != id]
            if not self.ask(self._actions_that_fit(formulas, without, situation)):
                group = without
        return group

    def _must_forbid(self, model, formulas, look):
        """At least one chosen rule has to be broken by the action the model found."""
        boxes = [*(self.box[word] for word in self.actions), *self.approval.values()]
        action = [(box, _value(model, box)) for box in boxes]
        return Or([And(look[id], Not(substitute(formulas[id], *action))) for id in formulas])

    def judge(self, rule, everyone, facts, action, approvals):
        """One rule against one real action: 'kept', 'broken' or 'unknown'."""
        known = self.fill(facts | action)
        known += [(box, BoolVal(role in approvals)) for role, box in self.approval.items()]
        formula = substitute(self.rule(rule, everyone), *known)
        unknown_words = {word: spec for word, spec in self.words.items()
                         if word not in facts and word not in action}
        free = self.limits(unknown_words)

        if not self.ask(self.solver(free, Not(formula))):
            return "kept"                    # nothing missing could break it
        if self.ask(self.solver(free, formula)):
            return "unknown"                 # it depends on what is missing
        return "broken"

    def cannot_hold(self, condition, facts):
        """True only when the condition is false for these facts whatever the action and
        approvals are. A fact not given could be anything."""
        missing = {word: spec for word, spec in self.facts.items() if word not in facts}
        possible = self.solver(self.limits(missing), self.limits(self.actions),
                               substitute(self.z3(condition), *self.fill(facts)))
        return not self.ask(possible)

    def holds(self, condition, facts):
        """True when the condition is true for these facts, whatever else is."""
        opposite = Not(substitute(self.z3(condition), *self.fill(facts)))
        return not self.ask(self.solver(self.limits(self.facts), opposite))


def _value(model, box):
    """What the solver chose for a variable. Any value will do if it did not care."""
    return model.eval(box, model_completion=True)


def _plain(value):
    """A Z3 value as an ordinary Python value."""
    text = str(value)
    if text in ("True", "False"):
        return text == "True"
    if text.lstrip("-").isdigit():
        return int(text)
    return text.strip('"')
