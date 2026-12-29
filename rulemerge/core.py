"""Rules, people and decisions, kept in four JSON files:

    vocabulary.json   the words rules may use: facts, actions, definitions
    people.json       who is on the team, and which role owns which word
    rules.json        every rule, live or waiting
    decisions.json    every answer given, and why
"""
import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import validate
from .logic import CannotDecide, Logic


@dataclass
class Result:
    """What happened to a rule or a definition."""
    id: str
    status: str                                   # live | conflict | review | unclear | rejected | retired
    message: str
    rules: list = field(default_factory=list)     # rules involved
    seen_in: list = field(default_factory=list)   # past decisions where this conflict really came up
    example: dict = None                          # a situation that breaks
    ask: list = field(default_factory=list)       # people who can answer
    options: list = field(default_factory=list)   # what they can answer
    changes: list = field(default_factory=list)   # past decisions that would come out differently now
    def to_dict(self): return asdict(self)


@dataclass
class Verdict:
    """May the agent do this?"""
    id: str
    status: str                                   # allow | ask | block | unknown
    message: str
    rules: list = field(default_factory=list)     # rules behind the answer
    ask: list = field(default_factory=list)       # people who could approve
    missing: list = field(default_factory=list)   # facts needed to decide
    @property
    def allowed(self): return self.status == "allow"
    def to_dict(self): return asdict(self)


class RuleMerge:
    def __init__(self, vocabulary=None, people=None, rules=None, decisions=None, reader=None):
        """Four file names. Any you leave out use the default name in the current directory.
        A file that doesn't exist yet starts empty and is created on the first change."""
        given = {"vocabulary": vocabulary, "people": people, "rules": rules, "decisions": decisions}
        self.files, self.reader = {k: Path(f or f"{k}.json") for k, f in given.items()}, reader
        if len({f.resolve() for f in self.files.values()}) < 4: raise ValueError("the four files must be different")
        if any(f.exists() for f in self.files.values()):
            # a mistyped rules file must not quietly mean "no rules, allow everything"
            for k, f in given.items():
                if f and not self.files[k].exists(): raise FileNotFoundError(f"{k} file '{f}' not found")
        self._had_rules = False
        self._reload()

    def _reload(self):
        """Read the files again, so another process's changes are seen and never overwritten with stale data."""
        rules = self.files["rules"]
        if not rules.exists() and (self._had_rules or self.files["decisions"].exists()):
            # rules that vanished must never quietly mean "no rules, allow everything"
            raise FileNotFoundError(f"rules file '{rules}' is missing, but this setup has been used before. Restore it, or delete {self.files['decisions']} to start over")
        self._had_rules = rules.exists()
        self.vocabulary = self._load("vocabulary", {"facts": {}, "actions": {}, "definitions": {}})
        self.team = self._load("people", {"people": {}, "owners": {}})
        self.rules = self._load("rules", [])
        self.decisions = self._load("decisions", [])
        validate.check(self.files, self.vocabulary, self.team, self.rules, self.decisions)

    # ============================================================ check: the one call an agent needs

    def check(self, action, facts, approved_by=(), ref=None):
        """May the agent take this action, given these facts? `ref` is your own id for the case."""
        self._reload()
        logic = self._logic()
        if not action: raise ValueError("no action given. Say what the agent wants to do, as {action_name: value}, using an action from the vocabulary")
        for word in action:        # a mix-up here would hide the very rules that apply, so it is an error and never an "allow"
            if word in logic.facts: raise ValueError(f"'{word}' is a fact, not an action. Pass it in facts")
        for word in facts:
            if word in logic.actions: raise ValueError(f"'{word}' is an action, not a fact. Pass it in action")
        for word, v in (facts | action).items():
            if p := logic.bad_value(word, v): raise ValueError(p)
        for p in approved_by: self._person(p)
        v = self._verdict(action, facts, list(approved_by))
        v.id = self._id("dec", ref, json.dumps(action), len(self.decisions))
        self._log(v.id, "check", v.status, ref=ref, action=action, facts=facts, approved_by=list(approved_by),
                  rules=v.rules, definitions={n: d["version"] for n, d in self.vocabulary["definitions"].items()})
        # a check changes only the log, so it must not rewrite the other files. The first use creates all four,
        # which is how a missing rules file can be told apart from a setup that has no rules yet.
        self._save(*(() if any(not f.exists() for f in self.files.values()) else ("decisions",)))
        return v

    def read_value(self, word, text):
        """Turn text typed on a command line into a value of the word's type: a whole number, yes or no, or the text itself."""
        self._reload()
        spec = {**self.vocabulary["facts"], **self.vocabulary["actions"]}.get(word)
        if spec is None: raise ValueError(f"unknown word '{word}'")
        if spec["type"] == "number":
            if not re.fullmatch(r"-?[0-9]+", text): raise ValueError(f"'{text}' is not a whole number, and '{word}' is a number")
            return int(text)
        if spec["type"] == "yes_no":
            if text.lower() not in ("yes", "true", "no", "false"): raise ValueError(f"'{text}' is not yes or no, and '{word}' is a yes/no")
            return text.lower() in ("yes", "true")
        return text

    # ============================================================ rules

    def add_rule(self, text, by, when=None, then=None, id=None):
        """Add a rule. Pass `when` and `then`, or leave them out and let the reader work them out from `text`."""
        self._reload(); self._person(by)
        if then: meanings = [{"when": when or {"all": []}, "then": then}]
        elif self.reader:
            read = self.reader(text, self, by)
            if not read["meanings"]: return self._turned_down(by, text, read.get("why") or "This doesn't state a rule.", id)
            meanings = read["meanings"]
        else: raise ValueError("pass `then`, or create RuleMerge with a reader")
        for m in meanings:
            for part in ("when", "then"):
                if p := self._logic().problem(m[part]): return self._turned_down(by, text, f"{p[0].upper()}{p[1:]}.", id)
        if id and self._find(id): raise ValueError(f"id '{id}' is already used")
        rule = {"id": id or self._id("rule", by, text), "text": text, "by": by, "status": "open", **meanings[0],
                "gives_way_to": [], "approved_by": []}
        rule.pop("label", None)
        if len(meanings) > 1: rule["meanings"] = meanings
        self.rules.append(rule)
        return self._advance(rule)

    def resolve(self, id, answer, by):
        """Answer an open question about a rule or a definition. `answer` is one of its options."""
        self._reload(); self._person(by)
        item = self._find(id)
        if not item or "question" not in item: raise ValueError(f"nothing is open under '{id}'")
        q = item["question"]
        if by not in q["ask"]: raise PermissionError(f"{by} can't answer this. It needs {' or '.join(q['ask'])}.")
        if answer not in q["options"]: raise ValueError(f"choose one of: {', '.join(q['options'])}")
        if answer == "reject" and q["about"] == "retire":
            item.pop("question"); item.pop("status_shown", None); item.pop("settled", None)
            self._log(id, "rule", "live", by=by, kept="retirement rejected"); self._save()
            return Result(id, "live", f"Kept. {id} stays live.")
        if answer == "reject":
            if "means" in item: del self.vocabulary["definitions"][id]["proposed"]
            else: item.pop("question"); item.pop("settled", None); item["status"] = "rejected"
            self._log(id, "definition" if "means" in item else "rule", "rejected", by=by); self._save()
            return Result(id, "rejected", f"Rejected by {by}.")
        if q["about"] == "meaning":
            item |= {k: v for k, v in item.pop("meanings")[int(answer) - 1].items() if k != "label"}
        else:
            q["votes"][by] = answer
            if len(set(q["votes"].values())) > 1:
                q["votes"] = {}; q["ask"] = self._reviewers(q["needs"], []); self._save()
                return Result(id, item["status_shown"], "The reviewers disagree, so nothing changed.", ask=q["ask"], options=q["options"])
            if waiting := self._reviewers(q["needs"], q["votes"]):
                q["ask"] = waiting; self._save()
                return Result(id, item["status_shown"], "Saved. One more answer is needed.", ask=waiting, options=q["options"])
            if q["about"] in ("approval", "conflict"): item["approved_by"] = sorted({*item["approved_by"], *q["votes"]})
            if q["about"] in ("conflict", "retire", "redefine"):
                # held back until every clash is settled, so a later "reject" leaves nothing behind
                item.setdefault("settled", []).append([answer, [i for i in q["rules"] if i != answer]])
                self._log(id, "rule", "resolved", by=by, gives_way=answer, to=[i for i in q["rules"] if i != answer])
        item.pop("question")
        return self._retire(item, by) if q["about"] == "retire" else self._advance(item)

    def retire_rule(self, id, by):
        """Switch a rule off. It stays in the file. If that would make live rules clash, the owner settles it first."""
        self._reload(); rule = self._find(id)
        if not rule or self._reviewers(self._needs([rule]), [by]): raise PermissionError(f"{by} can't retire {id}")
        rule.pop("settled", None)                     # asking again starts over
        return self._retire(rule, by)

    # ============================================================ people and words

    def add_person(self, id, name, role):
        validate.valid_name(role, "role"); self._reload()
        if id in self.team["people"]: raise ValueError(f"{id} is already a person here. Remove them first to change their role.")
        self.team["people"][id] = {"name": name, "role": role}
        self._log(id, "person", "added", name=name, role=role); self._reask(); self._save()

    def remove_person(self, id):
        self._reload(); role = self._person(id)["role"]
        if self._holders(role) == [id] and (needs := self._needing(role)):
            raise ValueError(f"{id} is the only {role}, and {', '.join(needs)} need that role. Add someone to the role first.")
        if mine := [i["id"] for i in self._waiting() if i["question"]["about"] == "meaning" and i["by"] == id]:
            raise ValueError(f"only {id} can say what they meant by {', '.join(mine)}. Answer or reject that first.")
        del self.team["people"][id]; self._log(id, "person", "removed", role=role); self._reask(); self._save()

    def _waiting(self):
        """Every rule and new meaning with an open question."""
        items = [*self.rules, *[d["proposed"] for d in self.vocabulary["definitions"].values() if "proposed" in d]]
        return [i for i in items if "question" in i]

    def _reask(self):
        """People changed, so who can answer may have too. A vote from someone who has left no longer counts."""
        for item in self._waiting():
            q = item["question"]
            if q["about"] == "meaning": continue        # only the proposer can answer that
            q["votes"] = {p: a for p, a in q["votes"].items() if p in self.team["people"]}
            if (ask := self._reviewers(q["needs"], q["votes"])) != q["ask"]:
                q["ask"] = ask
                self._log(item["id"], "definition" if "means" in item else "rule", item["status_shown"], by=item["by"], ask=ask)

    def _needing(self, role):
        """What stops working, or stops loading, with nobody in this role: words it owns, rules and meanings that name its approval."""
        logic, wanted = self._logic(), f"approval:{role}"
        named = [w for w, roles in self.team["owners"].items() if role in roles]
        named += [r["id"] for r in self.rules if wanted in logic.mentions(r["when"]) | logic.mentions(r["then"])]
        for n, d in self.vocabulary["definitions"].items():
            meanings = [d["means"], *([d["proposed"]["means"]] if "proposed" in d else [])]
            if any(wanted in logic.mentions(m) for m in meanings) and n not in named: named.append(n)
        return named

    def add_fact(self, name, type, **limits):
        """type: number (min, max), yes_no, or choice (choices=[...])"""
        self._reload(); self._new_word(name); self.vocabulary["facts"][name] = {"type": type, **limits}
        self._log(name, "fact", "added", type=type, **limits); self._save()

    def add_action(self, name, type, owner, **limits):
        """Like a fact, but something the agent chooses. `owner` is the role that approves rules about it."""
        owners = [owner] if isinstance(owner, str) else list(owner)
        for role in owners: validate.valid_name(role, "role")
        self._reload(); self._new_word(name); self.vocabulary["actions"][name] = {"type": type, **limits}
        self.team["owners"][name] = owners
        self._log(name, "action", "added", type=type, owners=owners, **limits); self._save()

    def define(self, name, means, by, owner=None):
        """Name a condition, or change what a name means. Rules that use the name follow it."""
        self._reload(); self._person(by)
        validate.valid_name(name, "definition")
        if owner is not None: validate.valid_name(owner, "role")
        old = self.vocabulary["definitions"].get(name)
        if p := self._logic().problem(means, (name,)):
            self._log(name, "definition", "rejected", by=by, why=f"{p[0].upper()}{p[1:]}."); self._save()
            return Result(name, "rejected", f"{p[0].upper()}{p[1:]}.")
        if not old:
            self._new_word(name)
            self.vocabulary["definitions"][name] = {"version": 1, "means": means}
            self.team["owners"][name] = [owner or self._person(by)["role"]]
            self._log(name, "definition", "live", by=by, version=1); self._save()
            return Result(name, "live", "Defined.")
        old["proposed"] = {"id": name, "means": means, "by": by, "status": "open", "approved_by": []}
        return self._advance_definition(name)

    # ============================================================ moving things forward

    def _advance(self, rule):
        if "means" in rule: return self._advance_definition(rule["id"])
        if "meanings" in rule:
            lines = "".join(f"\n  {n}. {m['label']}" for n, m in enumerate(rule["meanings"], 1))
            return self._question(rule, "meaning", "unclear", f"This can mean {len(rule['meanings'])} things:{lines}", [str(n) for n in range(1, len(rule["meanings"]) + 1)], ask=[rule["by"]])
        everyone, logic = self._with(self._live() + [rule], rule.get("settled", [])), self._logic()
        try: found = next(logic.conflicts(everyone, rule["id"]), None)
        except CannotDecide as e: return self._question(rule, "check", "review", f"Could not be checked: {e}.", [], needs=self._needs([rule]))
        if found:
            ids, example = found
            if ids == [rule["id"]]:
                rule["status"] = "rejected"; rule.pop("settled", None)
                refused = self._turned_down(rule["by"], rule["text"], "This rule can never be followed.", rule["id"])
                refused.example = example
                return refused
            seen = self._seen(logic, everyone, rule["id"], ids)
            r = self._question(rule, "conflict", "conflict", f"These {len(ids)} rules can't all be followed. Which one gives way?", ids,
                               needs=self._needs([r for r in everyone if r["id"] in ids]), rules=ids)
            r.rules, r.example, r.seen_in = ids, example, [d["ref"] or d["id"] for d in seen]
            return r
        needs = self._needs([rule])
        if self._reviewers(needs, [rule["by"], *rule["approved_by"]]):
            return self._question(rule, "approval", "review", "Fits every live rule. Needs an owner's approval.", ["approve"], needs=needs, votes=dict.fromkeys([rule["by"], *rule["approved_by"]], "approve"))
        before = self._replay(checks=self._touching([rule, *self._losers(rule)]))
        self._keep(rule)
        rule["status"] = "live"; rule["approved_by"] = rule["approved_by"] or [rule["by"]]; rule.pop("status_shown", None)
        self._log(rule["id"], "rule", "live", by=rule["by"], approved_by=rule["approved_by"]); self._save()
        return Result(rule["id"], "live", "Live.", changes=self._differences(before))

    def _turned_down(self, by, text, why, id=None):
        """A proposal that was refused before it became a rule. It is logged, so nothing is silent."""
        rule_id = id or self._id("rule", by, text)
        self._log(rule_id, "rule", "rejected", by=by, text=text, why=why); self._save()
        return Result(rule_id, "rejected", why)

    def _retire(self, rule, by):
        if rule["status"] == "live":
            logic, rest = self._logic(), self._with([r for r in self._live() if r["id"] != rule["id"]], rule.get("settled", []))
            # Rules that gave way to this one wake up when it goes. Only they can start a new clash.
            waking = [r for r in rest if any(rule["id"] in group for group in r["gives_way_to"])]
            try: found = next(((ids, example) for r in waking for ids, example in logic.conflicts(rest, r["id"])), None)
            except CannotDecide as e:
                rule.pop("settled", None)
                return Result(rule["id"], "review", f"Could not check whether retiring this is safe: {e}. Nothing changed.")
            if found:
                ids, example = found
                answer = self._question(rule, "retire", "conflict", f"Retiring {rule['id']} would leave {len(ids)} live rule(s) that can't all be followed. "
                                        "Which one gives way? Or reject, to keep it live.", ids, needs=self._needs([r for r in rest if r["id"] in ids]), rules=ids)
                answer.rules, answer.example = ids, example
                return answer
        woken = [r for r in self._live() if any(rule["id"] in g for g in r["gives_way_to"])]
        before = self._replay(checks=self._touching([rule, *woken, *self._losers(rule)]))
        self._keep(rule)
        rule["status"] = "retired"; rule.pop("question", None); rule.pop("status_shown", None)
        self._log(rule["id"], "rule", "retired", by=by); self._save()
        return Result(rule["id"], "retired", "Retired.", changes=self._differences(before))

    def _advance_definition(self, name):
        d = self.vocabulary["definitions"][name]; new, logic = d["proposed"], self._logic()
        hit = [r for r in self._live() if name in logic.mentions(r["when"]) | logic.mentions(r["then"])]
        trial = {**self.vocabulary, "definitions": {**self.vocabulary["definitions"], name: {"means": new["means"]}}}
        settled = new.get("settled", [])
        needs, before = [self.team["owners"][name], *self._needs(hit)], self._replay(checks=self._touching([*hit, *self._losers(new)], None, trial))
        changes = self._differences(before, trial, settled)
        if self._reviewers(needs, [new["by"], *new["approved_by"]]):
            r = self._question(new, "approval", "review", f"Changes what '{name}' means in {len(hit)} live rule(s).", ["approve"], needs=needs, votes=dict.fromkeys([new["by"], *new["approved_by"]], "approve"))
            r.rules, r.changes = [x["id"] for x in hit], changes
            return r
        live, hit_ids = self._with(self._live(), settled), {h["id"] for h in hit}
        # Only rules that use the name, or give way to one that does, can behave differently under the new meaning.
        affected = [r for r in live if r["id"] in hit_ids or any(hit_ids & set(group) for group in r["gives_way_to"])]
        try: found = next(((ids, example) for r in affected for ids, example in self._logic(trial).conflicts(live, r["id"])), None)
        except CannotDecide as e:
            d.pop("proposed"); self._log(name, "definition", "review", by=new["by"], note="could not be checked"); self._save()
            return Result(name, "review", f"Could not check whether the new meaning of '{name}' is safe: {e}. Nothing changed.", rules=sorted(hit_ids))
        if found:                                   # the old meaning stays in force until the owner settles it
            ids, example = found
            asked = self._question(new, "redefine", "conflict", f"The new meaning of '{name}' would leave {len(ids)} live rule(s) that can't all be followed. "
                                   "Which one gives way? Or reject, to keep the old meaning.", ids, needs=self._needs([r for r in live if r["id"] in ids]), rules=ids)
            asked.rules, asked.example = ids, example
            return asked
        self._keep(new)
        self.vocabulary["definitions"][name] = {"version": d["version"] + 1, "means": new["means"]}
        self._log(name, "definition", "live", by=new["by"], approved_by=new["approved_by"], version=d["version"] + 1); self._save()
        return Result(name, "live", f"Live as version {d['version'] + 1}.", changes=changes)

    def _question(self, item, about, status, message, options, ask=None, needs=None, votes=None, **extra):
        votes = {p: a for p, a in (votes or {}).items() if p in self.team["people"] and any(self._person(p)["role"] in g for g in needs)}
        ask = ask or self._reviewers(needs, votes)
        item["question"] = {"about": about, "ask": ask, "options": [*options, "reject"], "needs": needs or [], "votes": votes, **extra}
        item["status_shown"] = status
        self._log(item["id"], "definition" if "means" in item else "rule", status, by=item["by"], ask=ask, **extra); self._save()
        return Result(item["id"], status, message, ask=ask, options=[*options, "reject"])

    # ============================================================ inside

    def _verdict(self, action, facts, approved_by, vocabulary=None, settled=()):
        logic, live = self._logic(vocabulary), self._with(self._live(), settled)
        roles = {self.team["people"][p]["role"] for p in approved_by if p in self.team["people"]}
        about = [r for r in live if not (used := (logic.mentions(r["when"]) | logic.mentions(r["then"])) & set(logic.actions)) or used & set(action)]
        try:
            found = {r["id"]: logic.judge(r, live, facts, action, roles) for r in about}
            broken = [i for i, x in found.items() if x == "broken"]
            if broken:
                need = {w[9:] for i in broken for w in logic.mentions(self._find(i)["then"]) if w.startswith("approval:")}
                if need and all(logic.judge(r, live, facts, action, roles | need) != "broken" for r in about):
                    return Verdict("", "ask", f"Needs approval. {self._quote(broken)}", broken, [p for role in sorted(need) for p in self._holders(role)])
                return Verdict("", "block", self._quote(broken), broken)
        except CannotDecide as e: return Verdict("", "unknown", f"Could not be checked: {e}.")
        if unsure := [i for i, x in found.items() if x == "unknown"]:
            used = set().union(*[logic.mentions(self._find(i)["when"]) | logic.mentions(self._find(i)["then"]) for i in unsure])
            missing = sorted((used & set(logic.words)) - set(facts) - set(action))
            return Verdict("", "unknown", f"Can't tell without: {', '.join(missing)}.", unsure, missing=missing)
        return Verdict("", "allow", "Every rule allows this.")

    def _past(self):
        """Past checks, one per case and action, newest wins."""
        return list({(d["ref"], json.dumps(d["action"]), json.dumps(d["facts"])): d for d in self.decisions if d["kind"] == "check"}.values())

    def _seen(self, logic, rules, about, ids):
        """Past checks where this clash really came up: every fact its rules look at was given, and no action fit."""
        used = set().union(*[logic.mentions(r["when"]) for r in rules if r["id"] in ids]) & set(logic.facts)
        group = [r for r in rules if r["id"] in ids]
        def came_up(d):
            # a rule that cannot apply to these facts is never part of a smallest clash, so the search can be skipped
            if not used <= set(d["facts"]) or any(self._never(logic, r["when"], d["facts"]) for r in group): return False
            return any(set(g) == set(ids) for g, _ in logic.conflicts(rules, about, d["facts"]))
        return [d for d in self._past() if came_up(d)]

    @staticmethod
    def _never(logic, when, facts):
        try: return logic.cannot_hold(when, facts)
        except CannotDecide: return False

    def _touching(self, rules, *vocabularies):
        """The past checks a change to these rules could answer differently. A check is left out only when the `when` of
        every one of the rules certainly cannot hold for its facts, in every vocabulary given. If unsure, it stays in."""
        logics = [self._logic(v) for v in (vocabularies or (None,))]
        return [d for d in self._past() if any(not self._never(lg, r["when"], d["facts"]) for r in rules for lg in logics)]

    def _replay(self, vocabulary=None, checks=None, settled=()):
        return {d["id"]: (d, self._verdict(d["action"], d["facts"], d["approved_by"], vocabulary, settled).status) for d in (self._past() if checks is None else checks)}

    def _differences(self, before, vocabulary=None, settled=()):
        after = self._replay(vocabulary, [d for d, _ in before.values()], settled)
        return [{"case": d["ref"] or i, "action": d["action"], "was": was, "now": after[i][1]} for i, (d, was) in before.items() if after[i][1] != was]

    @staticmethod
    def _with(rules, settled):
        """The rules as they would be with answers that are given but not yet in force."""
        return [{**r, "gives_way_to": r["gives_way_to"] + [group for winner, group in settled if winner == r["id"]]} for r in rules]

    def _losers(self, item): return [self._find(i) for i, _ in item.get("settled", [])]

    def _keep(self, item):
        """Every clash is settled: put the held answers into force."""
        for winner, group in item.pop("settled", []): self._find(winner)["gives_way_to"].append(group)

    def _needs(self, rules):
        """The groups of roles that must agree: whoever owns each action or approval these rules touch."""
        logic, out = self._logic(), []
        for r in rules:
            then = {w for w in logic.mentions(r["then"]) if w in logic.actions or w.startswith("approval:")}
            for w in sorted(then):
                group = [w[9:]] if w.startswith("approval:") else self.team["owners"][w]
                if group not in out: out.append(group)
        return out

    def _reviewers(self, needs, votes):
        voted = {self.team["people"][p]["role"] for p in votes if p in self.team["people"]}
        return sorted({p for g in needs if not voted & set(g) for role in g for p in self._holders(role)})

    def _holders(self, role): return [i for i, p in self.team["people"].items() if p["role"] == role]
    def _person(self, id):
        if id not in self.team["people"]: raise PermissionError(f"no person with id '{id}'")
        return self.team["people"][id]
    def _live(self): return [r for r in self.rules if r["status"] == "live"]
    def _logic(self, vocabulary=None): return Logic(vocabulary or self.vocabulary, sorted({p["role"] for p in self.team["people"].values()}))
    def _quote(self, ids): return " ".join(f"{i} says \"{self._find(i)['text']}\"." for i in ids)
    def _find(self, id):
        return next((r for r in self.rules if r["id"] == id), None) or self.vocabulary["definitions"].get(id, {}).get("proposed")
    def _new_word(self, name):
        validate.valid_name(name)
        if any(name in part for part in self.vocabulary.values()): raise ValueError(f"'{name}' already exists")
    def _id(self, kind, *parts):
        n = 0
        while True:
            id = f"{kind}_{hashlib.sha256(repr((*parts, n)).encode()).hexdigest()[:6]}"
            if not self._find(id) and all(d["id"] != id for d in self.decisions): return id
            n += 1
    def _log(self, id, kind, status, **more):
        self.decisions.append({"id": id, "kind": kind, "status": status, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **more})
    def _load(self, name, empty):
        f = self.files[name]
        try: return json.loads(f.read_text()) if f.exists() else empty
        except json.JSONDecodeError as e: raise ValueError(f"{f}: not valid JSON ({e.msg}, line {e.lineno})") from None
    def _save(self, *only):
        for name, data in (("vocabulary", self.vocabulary), ("people", self.team), ("rules", self.rules), ("decisions", self.decisions)):
            if only and name not in only: continue
            f = self.files[name]; tmp = f.with_name(f.name + ".tmp"); f.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(data, indent=2) + "\n"); tmp.replace(f)
