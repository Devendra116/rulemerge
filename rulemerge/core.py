"""Rules, people and decisions, kept in four JSON files:

    vocabulary.json   the words rules may use: facts, actions, definitions
    people.json       who is on the team, and which role owns which word
    rules.json        every rule, live or waiting
    decisions.json    every answer given, and why

How this file is laid out:
    Result, Verdict       what you get back
    check                 may the agent do this?
    rules                 add, answer a question, retire
    people and words      who is here and what rules may talk about
    moving a change on    clash search and approvals, until it is live
    judging               one action against the live rules
    past decisions        what a change would have answered differently
    small helpers, files
"""
import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import validate
from .logic import APPROVAL, CannotDecide, Logic


@dataclass
class Result:
    """What happened to a rule or a definition."""
    id: str
    status: str          # live | conflict | review | unclear | rejected | retired
    message: str
    rules: list = field(default_factory=list)     # rules involved
    seen_in: list = field(default_factory=list)   # past decisions where this clash came up
    example: dict = None                          # a situation that breaks
    ask: list = field(default_factory=list)       # people who can answer
    options: list = field(default_factory=list)   # what they can answer
    changes: list = field(default_factory=list)   # past decisions that would now differ

    def to_dict(self):
        return asdict(self)


@dataclass
class Verdict:
    """May the agent do this?"""
    id: str
    status: str          # allow | ask | block | unknown
    message: str
    rules: list = field(default_factory=list)     # rules behind the answer
    ask: list = field(default_factory=list)       # people who could approve
    missing: list = field(default_factory=list)   # facts needed to decide

    @property
    def allowed(self):
        return self.status == "allow"

    def to_dict(self):
        return asdict(self)


def _sentence(text):
    return f"{text[0].upper()}{text[1:]}."


def _kind(item):
    """A waiting item is either a rule or a new meaning for a definition."""
    return "definition" if "means" in item else "rule"


class RuleMerge:
    def __init__(self, vocabulary=None, people=None, rules=None, decisions=None, reader=None):
        """Four file names. Any you leave out use the default name in the current directory.
        A file that doesn't exist yet starts empty and is created on the first change."""
        given = {"vocabulary": vocabulary, "people": people, "rules": rules, "decisions": decisions}
        self.files = {name: Path(path or f"{name}.json") for name, path in given.items()}
        self.reader = reader
        if len({path.resolve() for path in self.files.values()}) < 4:
            raise ValueError("the four files must be different")
        if any(path.exists() for path in self.files.values()):
            # a mistyped rules file must not quietly mean "no rules, allow everything"
            for name, path in given.items():
                if path and not self.files[name].exists():
                    raise FileNotFoundError(f"{name} file '{path}' not found")
        self._had_rules = False
        self._reload()

    # ================================================== check: the one call an agent needs

    def check(self, action, facts, approved_by=(), ref=None):
        """May the agent take this action, given these facts? `ref` is your own id for the case."""
        self._reload()
        self._refuse_bad_request(action, facts, approved_by)
        verdict = self._verdict(action, facts, list(approved_by))
        verdict.id = self._id("dec", ref, json.dumps(action), len(self.decisions))
        versions = {name: d["version"] for name, d in self.vocabulary["definitions"].items()}
        self._log(verdict.id, "check", verdict.status, ref=ref, action=action, facts=facts,
                  approved_by=list(approved_by), rules=verdict.rules, definitions=versions)
        # A check changes only the log, so it must not rewrite the other files. The first use
        # creates all four, which is how a missing rules file can be told apart from a setup
        # that has no rules yet.
        first_use = any(not path.exists() for path in self.files.values())
        if first_use:
            self._save()
        else:
            self._save("decisions")
        return verdict

    def _refuse_bad_request(self, action, facts, approved_by):
        """A request that makes no sense is an error, never an "allow"."""
        logic = self._logic()
        if not action:
            raise ValueError("no action given. Say what the agent wants to do, as "
                             "{action_name: value}, using an action from the vocabulary")
        # mixing up facts and actions would hide the very rules that apply
        for word in action:
            if word in logic.facts:
                raise ValueError(f"'{word}' is a fact, not an action. Pass it in facts")
        for word in facts:
            if word in logic.actions:
                raise ValueError(f"'{word}' is an action, not a fact. Pass it in action")
        for word, value in (facts | action).items():
            problem = logic.bad_value(word, value)
            if problem:
                raise ValueError(problem)
        for person in approved_by:
            self._person(person)

    def read_value(self, word, text):
        """Turn text typed on a command line into a value of the word's type:
        a whole number, yes or no, or the text itself."""
        self._reload()
        spec = {**self.vocabulary["facts"], **self.vocabulary["actions"]}.get(word)
        if spec is None:
            raise ValueError(f"unknown word '{word}'")
        if spec["type"] == "number":
            if not re.fullmatch(r"-?[0-9]+", text):
                raise ValueError(f"'{text}' is not a whole number, and '{word}' is a number")
            return int(text)
        if spec["type"] == "yes_no":
            if text.lower() not in ("yes", "true", "no", "false"):
                raise ValueError(f"'{text}' is not yes or no, and '{word}' is a yes/no")
            return text.lower() in ("yes", "true")
        return text

    # ================================================== rules

    def add_rule(self, text, by, when=None, then=None, id=None):
        """Add a rule. Pass `when` and `then`, or leave them out and let the reader
        work them out from `text`."""
        self._reload()
        self._person(by)
        if then:
            meanings = [{"when": when or {"all": []}, "then": then}]
        elif self.reader:
            draft = self.reader(text, self, by)
            if not draft["meanings"]:
                why = draft.get("why") or "This doesn't state a rule."
                return self._turned_down(by, text, why, id)
            meanings = draft["meanings"]
        else:
            raise ValueError("pass `then`, or create RuleMerge with a reader")

        problem = self._first_problem(meanings)
        if problem:
            return self._turned_down(by, text, _sentence(problem), id)
        if id and self._find(id):
            raise ValueError(f"id '{id}' is already used")

        rule = {"id": id or self._id("rule", by, text), "text": text, "by": by, "status": "open",
                **meanings[0], "gives_way_to": [], "approved_by": []}
        rule.pop("label", None)
        if len(meanings) > 1:
            rule["meanings"] = meanings        # the proposer has to say which one they meant
        self.rules.append(rule)
        return self._advance(rule)

    def _first_problem(self, meanings):
        """Why one of the drafted conditions can't be used, or None."""
        logic = self._logic()
        for meaning in meanings:
            for part in ("when", "then"):
                problem = logic.problem(meaning[part])
                if problem:
                    return problem
        return None

    def resolve(self, id, answer, by):
        """Answer an open question about a rule or a definition. `answer` is one of its options."""
        self._reload()
        self._person(by)
        item = self._find(id)
        if not item or "question" not in item:
            raise ValueError(f"nothing is open under '{id}'")
        question = item["question"]
        if by not in question["ask"]:
            raise PermissionError(f"{by} can't answer this. "
                                  f"It needs {' or '.join(question['ask'])}.")
        if answer not in question["options"]:
            raise ValueError(f"choose one of: {', '.join(question['options'])}")

        if answer == "reject":
            return self._reject(item, id, by)
        if question["about"] == "meaning":
            chosen = item.pop("meanings")[int(answer) - 1]
            item |= {key: value for key, value in chosen.items() if key != "label"}
        else:
            still_waiting = self._vote(item, id, answer, by)
            if still_waiting:
                return still_waiting
        item.pop("question")
        if question["about"] == "retire":
            return self._retire(item, by)
        return self._advance(item)

    def _reject(self, item, id, by):
        """Drop the change. Answers already given for it are dropped with it."""
        if item["question"]["about"] == "retire":
            item.pop("question")
            item.pop("status_shown", None)
            item.pop("settled", None)
            self._log(id, "rule", "live", by=by, kept="retirement rejected")
            self._save()
            return Result(id, "live", f"Kept. {id} stays live.")
        kind = _kind(item)
        if kind == "definition":
            del self.vocabulary["definitions"][id]["proposed"]
        else:
            item.pop("question")
            item.pop("settled", None)
            item["status"] = "rejected"
        self._log(id, kind, "rejected", by=by)
        self._save()
        return Result(id, "rejected", f"Rejected by {by}.")

    def _vote(self, item, id, answer, by):
        """Count one reviewer's answer. Returns a Result if the question stays open,
        or None once everyone needed has agreed."""
        question = item["question"]
        question["votes"][by] = answer
        if len(set(question["votes"].values())) > 1:
            question["votes"] = {}
            question["ask"] = self._reviewers(question["needs"], [])
            return self._still_open(item, id, "The reviewers disagree, so nothing changed.")
        waiting = self._reviewers(question["needs"], question["votes"])
        if waiting:
            question["ask"] = waiting
            return self._still_open(item, id, "Saved. One more answer is needed.")

        if question["about"] in ("approval", "conflict"):
            item["approved_by"] = sorted({*item["approved_by"], *question["votes"]})
        if question["about"] in ("conflict", "retire", "redefine"):
            # held back until every clash is settled, so a later "reject" leaves nothing behind
            others = [rule_id for rule_id in question["rules"] if rule_id != answer]
            item.setdefault("settled", []).append([answer, others])
            self._log(id, "rule", "resolved", by=by, gives_way=answer, to=others)
        return None

    def _still_open(self, item, id, message):
        self._save()
        question = item["question"]
        return Result(id, item["status_shown"], message,
                      ask=question["ask"], options=question["options"])

    def retire_rule(self, id, by):
        """Switch a rule off. It stays in the file.
        If that would make live rules clash, the owner settles it first."""
        self._reload()
        rule = self._find(id)
        if not rule or self._reviewers(self._needs([rule]), [by]):
            raise PermissionError(f"{by} can't retire {id}")
        rule.pop("settled", None)          # asking again starts over
        return self._retire(rule, by)

    # ================================================== people and words

    def add_person(self, id, name, role):
        validate.valid_name(role, "role")
        self._reload()
        if id in self.team["people"]:
            raise ValueError(f"{id} is already a person here. "
                             "Remove them first to change their role.")
        self.team["people"][id] = {"name": name, "role": role}
        self._log(id, "person", "added", name=name, role=role)
        self._reask()
        self._save()

    def remove_person(self, id):
        self._reload()
        role = self._person(id)["role"]
        if self._holders(role) == [id]:
            needs = self._needing(role)
            if needs:
                raise ValueError(f"{id} is the only {role}, and {', '.join(needs)} need that "
                                 "role. Add someone to the role first.")
        only_theirs = [item["id"] for item in self._waiting()
                       if item["question"]["about"] == "meaning" and item["by"] == id]
        if only_theirs:
            raise ValueError(f"only {id} can say what they meant by {', '.join(only_theirs)}. "
                             "Answer or reject that first.")
        del self.team["people"][id]
        self._log(id, "person", "removed", role=role)
        self._reask()
        self._save()

    def add_fact(self, name, type, **limits):
        """type: number (min, max), yes_no, or choice (choices=[...])"""
        self._reload()
        self._new_word(name)
        self.vocabulary["facts"][name] = {"type": type, **limits}
        self._log(name, "fact", "added", type=type, **limits)
        self._save()

    def add_action(self, name, type, owner, **limits):
        """Like a fact, but something the agent chooses.
        `owner` is the role that approves rules about it."""
        owners = [owner] if isinstance(owner, str) else list(owner)
        for role in owners:
            validate.valid_name(role, "role")
        self._reload()
        self._new_word(name)
        self.vocabulary["actions"][name] = {"type": type, **limits}
        self.team["owners"][name] = owners
        self._log(name, "action", "added", type=type, owners=owners, **limits)
        self._save()

    def define(self, name, means, by, owner=None):
        """Name a condition, or change what a name means. Rules that use the name follow it."""
        self._reload()
        self._person(by)
        validate.valid_name(name, "definition")
        if owner is not None:
            validate.valid_name(owner, "role")
        old = self.vocabulary["definitions"].get(name)

        problem = self._logic().problem(means, (name,))
        if problem:
            self._log(name, "definition", "rejected", by=by, why=_sentence(problem))
            self._save()
            return Result(name, "rejected", _sentence(problem))
        if old:
            old["proposed"] = {"id": name, "means": means, "by": by,
                               "status": "open", "approved_by": []}
            return self._advance_definition(name)

        self._new_word(name)
        self.vocabulary["definitions"][name] = {"version": 1, "means": means}
        self.team["owners"][name] = [owner or self._person(by)["role"]]
        self._log(name, "definition", "live", by=by, version=1)
        self._save()
        return Result(name, "live", "Defined.")

    # ================================================== moving a change on until it is live

    def _advance(self, item):
        """Take a waiting rule as far as it can go: ask what it means, ask which rule gives way,
        ask for approval, or make it live."""
        if _kind(item) == "definition":
            return self._advance_definition(item["id"])
        rule = item
        if "meanings" in rule:
            return self._ask_meaning(rule)

        rules = self._with(self._live() + [rule], rule.get("settled", []))
        logic = self._logic()
        try:
            clash = next(logic.conflicts(rules, rule["id"]), None)
        except CannotDecide as error:
            return self._question(rule, "check", "review", f"Could not be checked: {error}.", [],
                                  needs=self._needs([rule]))
        if clash:
            return self._report_clash(rule, rules, logic, clash)

        needs = self._needs([rule])
        approvals = [rule["by"], *rule["approved_by"]]
        if self._reviewers(needs, approvals):
            return self._question(rule, "approval", "review",
                                  "Fits every live rule. Needs an owner's approval.", ["approve"],
                                  needs=needs, votes=dict.fromkeys(approvals, "approve"))
        return self._go_live(rule)

    def _ask_meaning(self, rule):
        meanings = rule["meanings"]
        lines = "".join(f"\n  {number}. {meaning['label']}"
                        for number, meaning in enumerate(meanings, 1))
        options = [str(number) for number in range(1, len(meanings) + 1)]
        return self._question(rule, "meaning", "unclear",
                              f"This can mean {len(meanings)} things:{lines}", options,
                              ask=[rule["by"]])

    def _report_clash(self, rule, rules, logic, clash):
        ids, example = clash
        if ids == [rule["id"]]:
            rule["status"] = "rejected"
            rule.pop("settled", None)
            refused = self._turned_down(rule["by"], rule["text"],
                                        "This rule can never be followed.", rule["id"])
            refused.example = example
            return refused
        seen = self._seen(logic, rules, rule["id"], ids)
        needs = self._needs([other for other in rules if other["id"] in ids])
        result = self._question(rule, "conflict", "conflict",
                                f"These {len(ids)} rules can't all be followed. "
                                "Which one gives way?", ids, needs=needs, rules=ids)
        result.rules = ids
        result.example = example
        result.seen_in = [decision["ref"] or decision["id"] for decision in seen]
        return result

    def _go_live(self, rule):
        before = self._replay(checks=self._touching([rule, *self._losers(rule)]))
        self._keep(rule)
        rule["status"] = "live"
        rule["approved_by"] = rule["approved_by"] or [rule["by"]]
        rule.pop("status_shown", None)
        self._log(rule["id"], "rule", "live", by=rule["by"], approved_by=rule["approved_by"])
        self._save()
        return Result(rule["id"], "live", "Live.", changes=self._differences(before))

    def _turned_down(self, by, text, why, id=None):
        """A proposal refused before it became a rule. It is logged, so nothing is silent."""
        rule_id = id or self._id("rule", by, text)
        self._log(rule_id, "rule", "rejected", by=by, text=text, why=why)
        self._save()
        return Result(rule_id, "rejected", why)

    def _retire(self, rule, by):
        if rule["status"] == "live":
            blocked = self._clash_left_by_retiring(rule)
            if blocked:
                return blocked
        woken = [other for other in self._live()
                 if any(rule["id"] in group for group in other["gives_way_to"])]
        before = self._replay(checks=self._touching([rule, *woken, *self._losers(rule)]))
        self._keep(rule)
        rule["status"] = "retired"
        rule.pop("question", None)
        rule.pop("status_shown", None)
        self._log(rule["id"], "rule", "retired", by=by)
        self._save()
        return Result(rule["id"], "retired", "Retired.", changes=self._differences(before))

    def _clash_left_by_retiring(self, rule):
        """Rules that gave way to this one wake up when it goes. Only they can start a new clash.
        Returns None if retiring is safe."""
        logic = self._logic()
        others = [other for other in self._live() if other["id"] != rule["id"]]
        rest = self._with(others, rule.get("settled", []))
        waking = [other for other in rest
                  if any(rule["id"] in group for group in other["gives_way_to"])]
        try:
            clash = self._first_clash(logic, rest, waking)
        except CannotDecide as error:
            rule.pop("settled", None)
            return Result(rule["id"], "review", "Could not check whether retiring this is safe: "
                                                f"{error}. Nothing changed.")
        if not clash:
            return None
        ids, example = clash
        needs = self._needs([other for other in rest if other["id"] in ids])
        result = self._question(rule, "retire", "conflict",
                                f"Retiring {rule['id']} would leave {len(ids)} live rule(s) that "
                                "can't all be followed. Which one gives way? "
                                "Or reject, to keep it live.", ids, needs=needs, rules=ids)
        result.rules = ids
        result.example = example
        return result

    def _advance_definition(self, name):
        """Take a new meaning for a word as far as it can go.
        The old meaning stays in force until then."""
        current = self.vocabulary["definitions"][name]
        new = current["proposed"]
        logic = self._logic()
        using = [rule for rule in self._live()
                 if name in logic.mentions(rule["when"]) | logic.mentions(rule["then"])]
        # the vocabulary as it would be with the new meaning
        trial = {**self.vocabulary,
                 "definitions": {**self.vocabulary["definitions"], name: {"means": new["means"]}}}
        settled = new.get("settled", [])

        needs = [self.team["owners"][name], *self._needs(using)]
        affected_checks = self._touching([*using, *self._losers(new)], None, trial)
        before = self._replay(checks=affected_checks)
        changes = self._differences(before, trial, settled)

        approvals = [new["by"], *new["approved_by"]]
        if self._reviewers(needs, approvals):
            return self._ask_for_new_meaning(name, new, using, changes, needs, approvals)

        live = self._with(self._live(), settled)
        using_ids = {rule["id"] for rule in using}
        # Only rules that use the name, or give way to one that does, can behave differently.
        affected = [rule for rule in live
                    if rule["id"] in using_ids
                    or any(using_ids & set(group) for group in rule["gives_way_to"])]
        try:
            clash = self._first_clash(self._logic(trial), live, affected)
        except CannotDecide as error:
            return self._drop_unchecked_meaning(name, new, using_ids, error)
        if clash:
            return self._report_new_meaning_clash(name, new, live, clash)
        return self._adopt_meaning(name, new, current["version"] + 1, changes)

    def _ask_for_new_meaning(self, name, new, using, changes, needs, approvals):
        result = self._question(new, "approval", "review",
                                f"Changes what '{name}' means in {len(using)} live rule(s).",
                                ["approve"], needs=needs,
                                votes=dict.fromkeys(approvals, "approve"))
        result.rules = [rule["id"] for rule in using]
        result.changes = changes
        return result

    def _drop_unchecked_meaning(self, name, new, using_ids, error):
        """The solver could not decide, so the new meaning does not take effect."""
        del self.vocabulary["definitions"][name]["proposed"]
        self._log(name, "definition", "review", by=new["by"], note="could not be checked")
        self._save()
        return Result(name, "review",
                      f"Could not check whether the new meaning of '{name}' is safe: "
                      f"{error}. Nothing changed.", rules=sorted(using_ids))

    def _adopt_meaning(self, name, new, version, changes):
        self._keep(new)
        self.vocabulary["definitions"][name] = {"version": version, "means": new["means"]}
        self._log(name, "definition", "live", by=new["by"], approved_by=new["approved_by"],
                  version=version)
        self._save()
        return Result(name, "live", f"Live as version {version}.", changes=changes)

    def _report_new_meaning_clash(self, name, new, live, clash):
        ids, example = clash
        needs = self._needs([rule for rule in live if rule["id"] in ids])
        result = self._question(new, "redefine", "conflict",
                                f"The new meaning of '{name}' would leave {len(ids)} live rule(s) "
                                "that can't all be followed. Which one gives way? "
                                "Or reject, to keep the old meaning.", ids, needs=needs, rules=ids)
        result.rules = ids
        result.example = example
        return result

    @staticmethod
    def _first_clash(logic, rules, suspects):
        """The first set of rules that can't all be followed and includes one of the suspects."""
        for suspect in suspects:
            for clash in logic.conflicts(rules, suspect["id"]):
                return clash
        return None

    # ================================================== open questions

    def _question(self, item, about, status, message, options,
                  ask=None, needs=None, votes=None, **extra):
        """Put a question on a rule or new meaning, log it, and return it to the caller."""
        counted = {person: answer for person, answer in (votes or {}).items()
                   if person in self.team["people"]
                   and any(self._person(person)["role"] in group for group in needs)}
        ask = ask or self._reviewers(needs, counted)
        options = [*options, "reject"]
        item["question"] = {"about": about, "ask": ask, "options": options,
                            "needs": needs or [], "votes": counted, **extra}
        item["status_shown"] = status
        self._log(item["id"], _kind(item), status, by=item["by"], ask=ask, **extra)
        self._save()
        return Result(item["id"], status, message, ask=ask, options=list(options))

    def _waiting(self):
        """Every rule and new meaning with an open question."""
        proposed = [d["proposed"] for d in self.vocabulary["definitions"].values()
                    if "proposed" in d]
        return [item for item in [*self.rules, *proposed] if "question" in item]

    def _reask(self):
        """People changed, so who can answer may have too.
        A vote from someone who has left no longer counts."""
        for item in self._waiting():
            question = item["question"]
            if question["about"] == "meaning":
                continue                      # only the proposer can answer that
            question["votes"] = {person: answer for person, answer in question["votes"].items()
                                 if person in self.team["people"]}
            ask = self._reviewers(question["needs"], question["votes"])
            if ask != question["ask"]:
                question["ask"] = ask
                self._log(item["id"], _kind(item), item["status_shown"], by=item["by"], ask=ask)

    # ================================================== judging one action

    def _verdict(self, action, facts, approved_by, vocabulary=None, settled=()):
        logic = self._logic(vocabulary)
        live = self._with(self._live(), settled)
        roles = {self.team["people"][person]["role"] for person in approved_by
                 if person in self.team["people"]}
        relevant = [rule for rule in live if self._is_about(logic, rule, action)]
        try:
            found = {rule["id"]: logic.judge(rule, live, facts, action, roles)
                     for rule in relevant}
            broken = [rule_id for rule_id, outcome in found.items() if outcome == "broken"]
            if broken:
                return self._refusal(logic, live, relevant, facts, action, roles, broken)
        except CannotDecide as error:
            return Verdict("", "unknown", f"Could not be checked: {error}.")

        unsure = [rule_id for rule_id, outcome in found.items() if outcome == "unknown"]
        if unsure:
            return self._cannot_tell(logic, facts, action, unsure)
        return Verdict("", "allow", "Every rule allows this.")

    @staticmethod
    def _is_about(logic, rule, action):
        """A rule that names other actions says nothing about this one."""
        named = (logic.mentions(rule["when"]) | logic.mentions(rule["then"])) & set(logic.actions)
        return not named or bool(named & set(action))

    def _refusal(self, logic, live, relevant, facts, action, roles, broken):
        """`ask` if more approvals would fix every broken rule, otherwise `block`."""
        missing_roles = {word.removeprefix(APPROVAL)
                         for rule_id in broken
                         for word in logic.mentions(self._find(rule_id)["then"])
                         if word.startswith(APPROVAL)}
        approval_would_fix = missing_roles and all(
            logic.judge(rule, live, facts, action, roles | missing_roles) != "broken"
            for rule in relevant)
        if not approval_would_fix:
            return Verdict("", "block", self._quote(broken), broken)
        approvers = [person for role in sorted(missing_roles) for person in self._holders(role)]
        return Verdict("", "ask", f"Needs approval. {self._quote(broken)}", broken, approvers)

    def _cannot_tell(self, logic, facts, action, unsure):
        used = set()
        for rule_id in unsure:
            rule = self._find(rule_id)
            used |= logic.mentions(rule["when"]) | logic.mentions(rule["then"])
        missing = sorted((used & set(logic.words)) - set(facts) - set(action))
        return Verdict("", "unknown", f"Can't tell without: {', '.join(missing)}.", unsure,
                       missing=missing)

    # ================================================== past decisions

    def _past(self):
        """Past checks, one per case and action, newest wins."""
        latest = {}
        for decision in self.decisions:
            if decision["kind"] == "check":
                case = (decision["ref"], json.dumps(decision["action"]),
                        json.dumps(decision["facts"]))
                latest[case] = decision
        return list(latest.values())

    def _seen(self, logic, rules, about, ids):
        """Past checks where this clash really came up: every fact its rules look at was given,
        and no action fit."""
        group = [rule for rule in rules if rule["id"] in ids]
        used = set().union(*[logic.mentions(rule["when"]) for rule in group]) & set(logic.facts)

        def came_up(decision):
            facts = decision["facts"]
            # a rule that cannot apply to these facts is never part of a smallest clash,
            # so the slower search can be skipped
            if not used <= set(facts):
                return False
            if any(self._never(logic, rule["when"], facts) for rule in group):
                return False
            return any(set(found) == set(ids)
                       for found, _ in logic.conflicts(rules, about, facts))

        return [decision for decision in self._past() if came_up(decision)]

    @staticmethod
    def _never(logic, when, facts):
        try:
            return logic.cannot_hold(when, facts)
        except CannotDecide:
            return False

    def _touching(self, rules, *vocabularies):
        """The past checks a change to these rules could answer differently. A check is left out
        only when the `when` of every one of the rules certainly cannot hold for its facts,
        in every vocabulary given. If unsure, it stays in."""
        logics = [self._logic(vocabulary) for vocabulary in (vocabularies or (None,))]
        return [decision for decision in self._past()
                if any(not self._never(logic, rule["when"], decision["facts"])
                       for rule in rules for logic in logics)]

    def _replay(self, vocabulary=None, checks=None, settled=()):
        """What each past check would answer now: {id: (decision, status)}."""
        answers = {}
        for decision in self._past() if checks is None else checks:
            verdict = self._verdict(decision["action"], decision["facts"],
                                    decision["approved_by"], vocabulary, settled)
            answers[decision["id"]] = (decision, verdict.status)
        return answers

    def _differences(self, before, vocabulary=None, settled=()):
        """Replay the same checks again and list the answers that changed."""
        after = self._replay(vocabulary, [decision for decision, _ in before.values()], settled)
        return [{"case": decision["ref"] or id, "action": decision["action"],
                 "was": was, "now": after[id][1]}
                for id, (decision, was) in before.items() if after[id][1] != was]

    # ================================================== held answers

    @staticmethod
    def _with(rules, settled):
        """The rules as they would be with answers that are given but not yet in force."""
        return [{**rule, "gives_way_to": rule["gives_way_to"]
                 + [group for winner, group in settled if winner == rule["id"]]}
                for rule in rules]

    def _losers(self, item):
        """The rules that a held answer says will give way."""
        return [self._find(rule_id) for rule_id, _ in item.get("settled", [])]

    def _keep(self, item):
        """Every clash is settled: put the held answers into force."""
        for winner, group in item.pop("settled", []):
            self._find(winner)["gives_way_to"].append(group)

    # ================================================== who must agree

    def _needs(self, rules):
        """The groups of roles that must agree: whoever owns each action or approval
        these rules touch."""
        logic = self._logic()
        groups = []
        for rule in rules:
            words = {word for word in logic.mentions(rule["then"])
                     if word in logic.actions or word.startswith(APPROVAL)}
            for word in sorted(words):
                if word.startswith(APPROVAL):
                    group = [word.removeprefix(APPROVAL)]
                else:
                    group = self.team["owners"][word]
                if group not in groups:
                    groups.append(group)
        return groups

    def _reviewers(self, needs, votes):
        """Who can still answer: people in the groups that nobody has answered for yet."""
        voted = {self.team["people"][person]["role"] for person in votes
                 if person in self.team["people"]}
        return sorted({person for group in needs if not voted & set(group)
                       for role in group for person in self._holders(role)})

    def _needing(self, role):
        """What stops working, or stops loading, with nobody in this role:
        words it owns, and rules and meanings that name its approval."""
        logic = self._logic()
        approval = f"{APPROVAL}{role}"
        named = [word for word, roles in self.team["owners"].items() if role in roles]
        named += [rule["id"] for rule in self.rules
                  if approval in logic.mentions(rule["when"]) | logic.mentions(rule["then"])]
        for name, definition in self.vocabulary["definitions"].items():
            meanings = [definition["means"]]
            if "proposed" in definition:
                meanings.append(definition["proposed"]["means"])
            if name not in named and any(approval in logic.mentions(m) for m in meanings):
                named.append(name)
        return named

    # ================================================== small helpers

    def _holders(self, role):
        return [id for id, person in self.team["people"].items() if person["role"] == role]

    def _person(self, id):
        if id not in self.team["people"]:
            raise PermissionError(f"no person with id '{id}'")
        return self.team["people"][id]

    def _live(self):
        return [rule for rule in self.rules if rule["status"] == "live"]

    def _logic(self, vocabulary=None):
        roles = sorted({person["role"] for person in self.team["people"].values()})
        return Logic(vocabulary or self.vocabulary, roles)

    def _quote(self, ids):
        return " ".join(f"{id} says \"{self._find(id)['text']}\"." for id in ids)

    def _find(self, id):
        """A rule by its id, or the waiting new meaning of a definition by its name."""
        for rule in self.rules:
            if rule["id"] == id:
                return rule
        return self.vocabulary["definitions"].get(id, {}).get("proposed")

    def _new_word(self, name):
        validate.valid_name(name)
        if any(name in section for section in self.vocabulary.values()):
            raise ValueError(f"'{name}' already exists")

    def _id(self, kind, *parts):
        """A short id that is the same for the same input, and not used before."""
        attempt = 0
        while True:
            digest = hashlib.sha256(repr((*parts, attempt)).encode()).hexdigest()[:6]
            id = f"{kind}_{digest}"
            if not self._find(id) and all(decision["id"] != id for decision in self.decisions):
                return id
            attempt += 1

    def _log(self, id, kind, status, **more):
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.decisions.append({"id": id, "kind": kind, "status": status, "at": now, **more})

    # ================================================== files

    def _reload(self):
        """Read the files again, so another process's changes are seen
        and never overwritten with stale data."""
        rules = self.files["rules"]
        if not rules.exists() and (self._had_rules or self.files["decisions"].exists()):
            # rules that vanished must never quietly mean "no rules, allow everything"
            raise FileNotFoundError(f"rules file '{rules}' is missing, but this setup has been "
                                    f"used before. Restore it, or delete {self.files['decisions']}"
                                    " to start over")
        self._had_rules = rules.exists()
        self.vocabulary = self._load("vocabulary",
                                     {"facts": {}, "actions": {}, "definitions": {}})
        self.team = self._load("people", {"people": {}, "owners": {}})
        self.rules = self._load("rules", [])
        self.decisions = self._load("decisions", [])
        validate.check(self.files, self.vocabulary, self.team, self.rules, self.decisions)

    def _load(self, name, empty):
        path = self.files[name]
        if not path.exists():
            return empty
        try:
            return json.loads(path.read_text())
        except json.JSONDecodeError as error:
            raise ValueError(f"{path}: not valid JSON ({error.msg}, line {error.lineno})") from None

    def _save(self, *only):
        """Write all four files, or only the ones named."""
        contents = {"vocabulary": self.vocabulary, "people": self.team,
                    "rules": self.rules, "decisions": self.decisions}
        for name, data in contents.items():
            if only and name not in only:
                continue
            path = self.files[name]
            temporary = path.with_name(path.name + ".tmp")
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps(data, indent=2) + "\n")
            temporary.replace(path)        # a reader never sees half a file
