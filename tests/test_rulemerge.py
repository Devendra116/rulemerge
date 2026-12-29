"""python -m pytest    The first test compares Z3 with trying every possibility by hand."""
import ast
import itertools
import json
import operator
import os
import random
import re
import shlex
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from rulemerge import RuleMerge
from rulemerge.logic import Logic
from rulemerge.reader import llm_reader

OPS = {"equals": operator.eq, "more_than": operator.gt, "at_least": operator.ge, "less_than": operator.lt, "at_most": operator.le,
       "one_of": lambda a, b: a in b}
V = {"facts": {"f": {"type": "number", "min": 0, "max": 3}, "g": {"type": "yes_no"}, "h": {"type": "choice", "choices": ["a", "b"]}},
     "actions": {"x": {"type": "number", "min": 0, "max": 3}, "y": {"type": "yes_no"}}, "definitions": {}}


def holds(c, v):
    if "all" in c: return all(holds(x, v) for x in c["all"])
    if "any" in c: return any(holds(x, v) for x in c["any"])
    if "not" in c: return not holds(c["not"], v)
    if "approval" in c: return v["ok"] == (c["is"] == "required")
    return OPS[c["is"]](v[c.get("fact") or c["action"]], c["value"])


def a_test(rnd, kind):
    if kind == "action" and rnd.random() < .25: return {"approval": "boss", "is": rnd.choice(["required", "skipped"])}
    w = rnd.choice(list(V[kind + "s"])); t = V[kind + "s"][w]["type"]
    if t == "number": return {kind: w, "is": rnd.choice(["equals", "more_than", "at_least", "less_than", "at_most"]), "value": rnd.randint(0, 3)}
    if t == "yes_no": return {kind: w, "is": "equals", "value": rnd.random() < .5}
    return {kind: w, "is": "one_of", "value": rnd.choice([["a"], ["b"], ["a", "b"]])}


def a_condition(rnd, kinds):
    tests = [a_test(rnd, rnd.choice(kinds)) for _ in range(rnd.randint(1, 2))]
    c = {rnd.choice(["all", "any"]): tests}
    return {"not": c} if rnd.random() < .2 else c


def test_conflicts_match_brute_force():
    """Every clash reported is real, each rule in it is needed, and none goes unnoticed."""
    rnd, facts = random.Random(11), [dict(zip("fgh", x)) for x in itertools.product(range(4), (True, False), "ab")]
    actions = [dict(zip(("x", "y", "ok"), x)) for x in itertools.product(range(4), (True, False), (True, False))]
    checked = clashes = 0
    while checked < 300:
        rules = [{"id": f"r{i}", "when": a_condition(rnd, ["fact", "fact", "action"]), "then": a_condition(rnd, ["action"]), "gives_way_to": []} for i in range(rnd.randint(2, 4))]
        if rnd.random() < .4: rules[0]["gives_way_to"] = [["r1"]]
        by_id, about = {r["id"]: r for r in rules}, rules[-1]["id"]
        def kept(r, v):
            yields = any(all(holds(by_id[i]["when"], v) for i in g) for g in r["gives_way_to"])
            return yields or not holds(r["when"], v) or holds(r["then"], v)
        stuck = lambda ids, f: not any(all(kept(by_id[i], f | a) for i in ids) for a in actions)
        if any(stuck([i for i in by_id if i != about], f) for f in facts): continue      # live rules are always settled first
        got = list(Logic(V, ["boss"]).conflicts(rules, about))
        for ids, example in got:
            assert stuck(ids, example) and not any(stuck([x for x in ids if x != i], example) for i in ids)
        assert bool(got) == any(stuck(list(by_id), f) for f in facts)
        checked += 1; clashes += bool(got)
    assert clashes >= 20                    # enough real clashes for the test to mean something


EXAMPLE = Path(__file__).parent.parent / "example"


@pytest.fixture
def rm(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rm = RuleMerge()
    rm.add_person("u1", "Raj", "finance"); rm.add_person("u2", "Priya", "sales")
    rm.add_fact("seats", "number", min=1, max=5000); rm.add_fact("cancel", "yes_no"); rm.add_action("discount", "number", owner="finance", min=0, max=100)
    return rm


def big(rm, by="u1"): return rm.add_rule("max 15 for big", by, {"fact": "seats", "is": "at_least", "value": 200}, {"action": "discount", "is": "at_most", "value": 15})
def save(rm, by="u2"): return rm.add_rule("20 to cancelers", by, {"fact": "cancel", "is": "equals", "value": True}, {"action": "discount", "is": "equals", "value": 20})


def test_owner_goes_live_others_need_approval(rm):
    assert big(rm).status == "live"
    r = rm.add_rule("max 50", "u2", None, {"action": "discount", "is": "at_most", "value": 50})
    assert (r.status, r.ask) == ("review", ["u1"]) and len(rm._live()) == 1
    assert rm.resolve(r.id, "approve", "u1").status == "live"


def test_conflict_needs_the_owner_and_stays_settled(rm):
    a, b = big(rm), save(rm)
    assert b.status == "conflict" and set(b.rules) == {a.id, b.id}
    with pytest.raises(PermissionError): rm.resolve(b.id, a.id, "u2")
    assert rm.resolve(b.id, a.id, "u1").status == "live"
    assert rm.check({"discount": 20}, {"seats": 900, "cancel": True}).allowed
    assert rm.check({"discount": 20}, {"seats": 900, "cancel": False}).status == "block"


def test_waiting_rules_have_no_effect(rm):
    save(rm); assert rm.check({"discount": 3}, {"seats": 5, "cancel": True}).allowed


def test_missing_facts_are_never_allowed(rm):
    big(rm); v = rm.check({"discount": 20}, {})
    assert (v.status, v.missing) == ("unknown", ["seats"])


def test_unknown_words_values_and_people_are_refused(rm):
    assert rm.add_rule("x", "u1", {"fact": "region", "is": "equals", "value": "EU"}, {"action": "discount", "is": "at_most", "value": 5}).status == "rejected"
    with pytest.raises(ValueError): rm.check({"discount": 200}, {})
    with pytest.raises(ValueError): rm.check({"refund": 1}, {})
    with pytest.raises(PermissionError): big(rm, by="stranger")


def test_approval(rm):
    rm.add_rule("ask me", "u1", {"action": "discount", "is": "more_than", "value": 0}, {"approval": "finance", "is": "required"})
    assert rm.check({"discount": 5}, {}).status == "ask" and rm.check({"discount": 5}, {}, approved_by=["u2"]).status == "ask"
    assert rm.check({"discount": 5}, {}, approved_by=["u1"]).allowed


def test_new_meaning_waits_for_everyone_it_affects(rm):
    rm.define("large", {"fact": "seats", "is": "at_least", "value": 200}, by="u2")
    rm.add_rule("cap", "u1", {"definition": "large"}, {"action": "discount", "is": "at_most", "value": 15})
    rm.check({"discount": 20}, {"seats": 100, "cancel": False}, ref="c1")
    r = rm.define("large", {"fact": "seats", "is": "at_least", "value": 50}, by="u2")
    assert r.status == "review" and r.ask == ["u1"] and r.changes[0]["now"] == "block"
    assert rm.check({"discount": 20}, {"seats": 100, "cancel": False}).allowed
    assert rm.resolve("large", "approve", "u1").status == "live"
    assert rm.check({"discount": 20}, {"seats": 100, "cancel": False}).status == "block"
    r = rm.define("large", {"fact": "seats", "is": "at_least", "value": 9}, by="u2"); rm.resolve("large", "reject", "u1")
    assert rm.vocabulary["definitions"]["large"]["version"] == 2


def test_everything_survives_a_restart(rm):
    big(rm); b = save(rm); again = RuleMerge()
    assert again.resolve(b.id, b.id, "u1").status == "live"
    assert sorted(p.name for p in rm.files["rules"].resolve().parent.iterdir()) == ["decisions.json", "people.json", "rules.json", "vocabulary.json"]


def test_file_names_can_be_mixed_with_defaults(rm, tmp_path):
    big(rm); (tmp_path / "rules.json").rename(tmp_path / "sales-rules.json")
    assert len(RuleMerge(rules="sales-rules.json").rules) == 1
    with pytest.raises(FileNotFoundError): RuleMerge(rules="sales-rulez.json")
    with pytest.raises(ValueError): RuleMerge(rules="people.json")


def test_reader_drafts_but_the_vocabulary_decides(tmp_path, rm):
    seen = {}
    def model(answer):
        def post(url, key, body): seen.update(url=url, key=key, **body); return {"choices": [{"finish_reason": "stop", "message": {"content": "```json\n" + json.dumps(answer) + "\n```"}}]}
        return llm_reader(model="m", base_url="http://x/v1/", api_key="k", post=post)
    t = lambda w, i, v: {"word": w, "is": i, "value": v}
    m = lambda label, when, then: {"label": label, "when": when, "then": then}
    rm.reader = model({"why": "", "meanings": [m("a", [[t("cancel", "equals", True)]], [t("discount", "equals", 5)]), m("b", [], [t("discount", "equals", 5)])]})
    r = rm.add_rule("vague", "u1"); assert (r.status, r.ask, r.options) == ("unclear", ["u1"], ["1", "2", "reject"])
    assert rm.resolve(r.id, "1", "u1").status == "live"
    rm.reader = model({"why": "", "meanings": [m("a", [[t("moon", "equals", True)]], [t("discount", "equals", 5)])]})
    assert rm.add_rule("invented word", "u1").status == "rejected"
    assert (seen["url"], seen["key"], seen["model"]) == ("http://x/v1/chat/completions", "k", "m")
    rm.reader = model({"why": "It's a joke.", "meanings": []}); assert rm.add_rule("lol 90%", "u1").message == "It's a joke."


def test_reader_http_is_safe_and_forgiving(rm):
    import threading, http.server
    from rulemerge import reader
    got = {}
    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_POST(self):
            n = int(self.headers["Content-Length"]); body = json.loads(self.rfile.read(n))
            if self.path.startswith("/hop"): self.send_response(302); self.send_header("Location", f"http://127.0.0.1:{s.server_port}/final"); self.end_headers(); return
            got.setdefault("auth", []).append((self.path, self.headers["Authorization"]))
            if "response_format" in body and self.path.startswith("/strict"): self.send_response(400); self.end_headers(); self.wfile.write(b"no json_schema, key k"); return
            self.send_response(200); self.end_headers()
            self.wfile.write(json.dumps({"choices": [{"message": {"content": [{"type": "text", "text": '{"why":"nope","meanings":[]}'}]}}]}).encode())
    s = http.server.HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=s.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{s.server_port}"
    with pytest.raises(ConnectionError): reader._post(base + "/hop", "k", {})          # a redirect is never followed, so the key goes nowhere else
    assert "auth" not in got
    assert reader.llm_reader(model="m", base_url=base + "/strict", api_key="k")("lol", rm, "u1")["why"] == "nope"   # retried without response_format
    for bad in ("file:///etc/passwd", "ftp://x/y", "http://example.com/v1", "https://user:pw@example.com/v1"):
        with pytest.raises(ValueError): reader._check_url(bad)
    reader._check_url("https://api.openai.com/v1"); reader._check_url("http://localhost:11434/v1")
    junk = lambda content: reader.llm_reader(model="m", api_key="k", post=lambda *a: {"choices": [{"message": {"content": content}}]})
    for c in (None, "no json", '{"meanings": null}', '{"why": "", "meanings": [{"label": "a", "when": [], "then": "x"}]}'):
        assert junk(c)("x", rm, "u1")["meanings"] == []     # garbage in, a clean refusal out; never a crash



def test_check_sees_other_processes_and_never_overwrites_their_rules(rm):
    agent = RuleMerge()                                                                             # loaded before the rule exists
    rm.add_rule("cap", "u1", then={"action": "discount", "is": "at_most", "value": 10})
    assert agent.check({"discount": 50}, {}).status == "block"                                      # sees the new rule
    assert [r["text"] for r in json.loads(rm.files["rules"].read_text())] == ["cap"]               # and did not erase it


def test_a_missing_rules_file_is_never_read_as_no_rules(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for f in ("vocabulary", "people"): shutil.copy(EXAMPLE / f"{f}.json", ".")
    rm = RuleMerge()                                           # hand-written vocabulary and people, no rules yet: fine
    rm.add_rule("cap", "u_101", then={"action": "discount_percent", "is": "at_most", "value": 15})
    ask = lambda r: r.check({"discount_percent": 50}, {"seats": 700, "asked_to_cancel": False}).status
    assert ask(rm) == "block"
    (tmp_path / "rules.json").unlink()                         # lost while the agent is running
    with pytest.raises(FileNotFoundError, match="rules file"): ask(rm)
    with pytest.raises(FileNotFoundError, match="rules file"): ask(RuleMerge())      # lost before a restart
    (tmp_path / "decisions.json").unlink()
    with pytest.raises(FileNotFoundError): ask(rm)             # even with the log gone, this process remembers


def test_first_check_creates_all_four_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for f in ("vocabulary", "people"): shutil.copy(EXAMPLE / f"{f}.json", ".")
    assert RuleMerge().check({"discount_percent": 5}, {"seats": 1, "asked_to_cancel": False}).status == "allow"
    assert sorted(p.name for p in tmp_path.glob("*.json")) == ["decisions.json", "people.json", "rules.json", "vocabulary.json"]


def broken(tmp_path, monkeypatch, file, change):
    """Copy the example files, break one of them, and return what RuleMerge() says."""
    monkeypatch.chdir(tmp_path)
    for f in ("vocabulary", "people", "rules", "decisions"): shutil.copy(EXAMPLE / f"{f}.json", ".")
    data = json.loads((tmp_path / f"{file}.json").read_text()); change(data)
    (tmp_path / f"{file}.json").write_text(json.dumps(data))
    return RuleMerge


def _set(path, value):
    def go(d):
        for k in path[:-1]: d = d[k]
        d[path[-1]] = value
    return go


@pytest.mark.parametrize("file, change, words", [
    ("rules", _set([0, "status"], "Live"), "status 'Live'"),                                           # a typo must not mean "not enforced"
    ("rules", _set([0, "then", "action"], "moon"), "unknown word 'moon'"),
    ("rules", _set([0, "then"], {"action": "discount_percent", "is": "equals"}), "needs a value"),
    ("rules", _set([0, "then"], {"all": 5}), "needs a list"),
    ("rules", lambda r: r.append(dict(r[0])), "used twice"),
    ("rules", _set([0, "gives_way_to"], "x"), "gives_way_to"),
    ("rules", lambda r: r.__setitem__(0, 5), "needs an id"),
    ("vocabulary", _set(["actions", "discount_percent", "type"], "money"), "type must be"),
    ("vocabulary", _set(["facts", "region", "choices"], []), "choices"),
    ("vocabulary", _set(["facts", "discount_percent"], {"type": "yes_no"}), "used twice"),
    ("people", lambda p: p["owners"].pop("discount_percent"), "has no owner"),
    ("people", _set(["people", "u_101", "role"], ""), "needs a role"),
    ("decisions", lambda d: d.append({"id": "x", "kind": "check"}), "missing its action"),
])
def test_a_wrong_file_stops_loudly_and_names_itself(tmp_path, monkeypatch, file, change, words):
    cls = broken(tmp_path, monkeypatch, file, change)
    with pytest.raises(ValueError) as e: cls()
    assert f"{file}.json" in str(e.value) and words in str(e.value)


def test_a_file_that_is_not_json_names_itself(tmp_path, monkeypatch):
    broken(tmp_path, monkeypatch, "rules", lambda r: None); (tmp_path / "rules.json").write_text("{oops")
    with pytest.raises(ValueError, match="rules.json: not valid JSON"): RuleMerge()


@pytest.mark.parametrize("then", [{"action": "discount", "is": "equals"}, {"all": 5}, {"all": [], "not": {"all": []}}, {"action": "discount", "fact": "seats", "is": "equals", "value": 1},
                                  {"action": ["x"], "is": "equals", "value": 1}, {"action": "discount", "is": ["equals"], "value": 1}, {"action": "discount", "is": "one_of", "value": 5}, {"oops": 1}, "x"])
def test_a_malformed_condition_is_rejected_not_a_crash(rm, then):
    assert rm.add_rule("bad", "u1", then=then).status == "rejected"


@pytest.mark.parametrize("action, facts, words", [
    ({}, {"seats": 700}, "no action given"),                                   # nothing to judge must never read as "allowed"
    ({}, {"seats": 700, "discount": 50}, "no action given"),                   # the action put under facts by mistake
    ({"discount": 50}, {"discount": 5}, "is an action, not a fact"),
    ({"seats": 700}, {}, "is a fact, not an action"),
    ({"seats": 700, "discount": 5}, {}, "is a fact, not an action"),
])
def test_a_mixed_up_check_is_an_error_not_an_allow(rm, action, facts, words):
    big(rm)
    with pytest.raises(ValueError, match=words): rm.check(action, facts)
    assert not [d for d in rm.decisions if d["kind"] == "check"]               # and it is not logged as a decision


BAD_NAMES = ["approval:boss", "look:r2", "Has Space", "", "Größe", "9lives", "a-b", "UPPER", "x\n"]


@pytest.mark.parametrize("name", BAD_NAMES)
def test_names_follow_the_format(rm, name):
    """CLAUDE.md section 4: facts, actions, definitions and roles are lowercase letters, digits and underscores."""
    for call in (lambda: rm.add_fact(name, "yes_no"), lambda: rm.add_action(name, "yes_no", owner="finance"),
                 lambda: rm.define(name, {"fact": "seats", "is": "at_least", "value": 1}, "u1"),
                 lambda: rm.add_person("p9", "Pat", name), lambda: rm.add_action("fine_name", "yes_no", owner=name)):
        with pytest.raises(ValueError, match="name"): call()


def test_names_are_checked_on_load_too(tmp_path, monkeypatch):
    for file, change in (("vocabulary", lambda v: v["facts"].update({"approval:boss": {"type": "yes_no"}})),
                         ("people", lambda p: p["people"]["u_101"].update(role="Finance Lead!"))):
        broken(tmp_path, monkeypatch, file, change)
        with pytest.raises(ValueError, match=f"{file}.json.*name"): RuleMerge()


def test_a_word_can_never_collide_with_an_internal_name():
    """CLAUDE.md section 7: every Z3 name has a prefix by kind. A fact called 'approval:boss' must not count as boss approving."""
    vocab = {"facts": {"approval:boss": {"type": "yes_no"}}, "actions": {"go": {"type": "yes_no"}}, "definitions": {}}
    logic = Logic(vocab, ["boss"])
    rule = {"id": "r", "when": {"action": "go", "is": "equals", "value": True}, "then": {"approval": "boss", "is": "required"}, "gives_way_to": []}
    assert logic.judge(rule, [rule], {"approval:boss": True}, {"go": True}, set()) == "broken"       # nobody approved
    assert logic.judge(rule, [rule], {"approval:boss": False}, {"go": True}, {"boss"}) == "kept"     # boss did


def retire_setup(rm):
    """X: large companies get at most 15. Y: cancelling gets exactly 20, and gives way to X. Z: large companies get at most 12."""
    X = big(rm)
    Y = rm.add_rule("cancelling: exactly 20", "u1", {"fact": "cancel", "is": "equals", "value": True}, {"action": "discount", "is": "equals", "value": 20})
    assert Y.status == "conflict"; rm.resolve(Y.id, Y.id, "u1")
    Z = rm.add_rule("large: at most 12", "u1", {"fact": "seats", "is": "at_least", "value": 200}, {"action": "discount", "is": "at_most", "value": 12})
    assert Z.status == "live"
    return X, Y, Z


def clashes(rm):
    live = [r for r in rm.rules if r["status"] == "live"]
    return [ids for r in live for ids, _ in rm._logic().conflicts(live, r["id"])]


def test_retiring_a_rule_cannot_uncover_a_clash_nobody_settled(rm):
    X, Y, Z = retire_setup(rm)
    large_cancelling = lambda d: rm.check({"discount": d}, {"seats": 500, "cancel": True}).status
    assert clashes(rm) == []
    r = rm.retire_rule(X.id, "u1")                                   # Y would wake up and clash with Z
    assert (r.status, sorted(r.rules), r.ask) == ("conflict", sorted([Y.id, Z.id]), ["u1"])
    assert r.example and Y.id in r.options and Z.id in r.options and "reject" in r.options
    assert next(x for x in rm.rules if x["id"] == X.id)["status"] == "live"        # still enforced while the question is open
    assert (large_cancelling(12), large_cancelling(20)) == ("allow", "block")
    done = rm.resolve(X.id, Y.id, "u1")                                              # Y gives way to Z
    assert (done.status, next(x for x in rm.rules if x["id"] == X.id)["status"]) == ("retired", "retired")
    assert clashes(rm) == [] and (large_cancelling(12), large_cancelling(20)) == ("allow", "block")


def test_rejecting_keeps_the_rule_live(rm):
    X, Y, Z = retire_setup(rm)
    rm.retire_rule(X.id, "u1")
    r = rm.resolve(X.id, "reject", "u1")
    x = next(x for x in rm.rules if x["id"] == X.id)
    assert (r.status, x["status"], "question" in x) == ("live", "live", False)


def test_retiring_a_harmless_rule_just_retires_it(rm):
    X = big(rm)
    r = rm.retire_rule(X.id, "u1")
    assert (r.status, r.message) == ("retired", "Retired.")
    assert rm.check({"discount": 50}, {"seats": 500, "cancel": False}).status == "allow"
    assert [d["status"] for d in rm.decisions if d["id"] == X.id][-1] == "retired"          # logged, and the rule is kept in the file
    assert [x["id"] for x in rm.rules] == [X.id]


def test_only_an_owner_can_retire(rm):
    X = big(rm)
    with pytest.raises(PermissionError): rm.retire_rule(X.id, "u2")


def test_a_clash_that_cannot_be_checked_never_retires(rm, monkeypatch):
    from rulemerge.logic import CannotDecide, Logic
    X, Y, Z = retire_setup(rm)
    def too_hard(self, *a, **k): raise CannotDecide("Z3 ran out of time")
    monkeypatch.setattr(Logic, "conflicts", too_hard)
    r = rm.retire_rule(X.id, "u1")
    assert r.status == "review" and next(x for x in rm.rules if x["id"] == X.id)["status"] == "live"


def redefine_setup(rm):
    """large = 200+ seats. cap: large -> at most 15. save: cancelling -> exactly 20, and gives way to cap. twelve: 300+ seats -> at most 12."""
    rm.define("large", {"fact": "seats", "is": "at_least", "value": 200}, "u2")
    cap = rm.add_rule("cap", "u1", {"definition": "large"}, {"action": "discount", "is": "at_most", "value": 15})
    save = rm.add_rule("save", "u1", {"fact": "cancel", "is": "equals", "value": True}, {"action": "discount", "is": "equals", "value": 20})
    assert save.status == "conflict"; rm.resolve(save.id, save.id, "u1")
    twelve = rm.add_rule("twelve", "u1", {"fact": "seats", "is": "at_least", "value": 300}, {"action": "discount", "is": "at_most", "value": 12})
    assert twelve.status == "live"
    return cap, save, twelve


def test_a_new_meaning_cannot_uncover_a_clash_nobody_settled(rm):
    cap, save, twelve = redefine_setup(rm)
    at_400 = lambda d: rm.check({"discount": d}, {"seats": 400, "cancel": True}).status
    assert clashes(rm) == []
    assert rm.define("large", {"fact": "seats", "is": "at_least", "value": 500}, "u2").status == "review"      # the rules' owner has to agree first
    r = rm.resolve("large", "approve", "u1")                           # save would wake up for 300 to 499 seats and clash with twelve
    assert (r.status, sorted(r.rules), r.ask) == ("conflict", sorted([save.id, twelve.id]), ["u1"]) and r.example
    assert rm.vocabulary["definitions"]["large"]["version"] == 1 and rm.vocabulary["definitions"]["large"]["means"]["value"] == 200   # the old meaning still rules
    assert (at_400(12), at_400(20)) == ("allow", "block")
    done = rm.resolve("large", save.id, "u1")                          # save gives way to twelve
    assert done.status == "live" and rm.vocabulary["definitions"]["large"]["version"] == 2
    assert clashes(rm) == [] and (at_400(12), at_400(20)) == ("allow", "block")           # not blocked for everything


def test_rejecting_keeps_the_old_meaning(rm):
    redefine_setup(rm)
    rm.define("large", {"fact": "seats", "is": "at_least", "value": 500}, "u2"); rm.resolve("large", "approve", "u1")
    r = rm.resolve("large", "reject", "u1")
    d = rm.vocabulary["definitions"]["large"]
    assert r.status == "rejected" and d["version"] == 1 and "proposed" not in d and clashes(rm) == []


def test_a_new_meaning_that_cannot_be_checked_is_not_adopted(rm, monkeypatch):
    from rulemerge.logic import CannotDecide, Logic
    redefine_setup(rm)
    rm.define("large", {"fact": "seats", "is": "at_least", "value": 500}, "u2")
    def too_hard(self, *a, **k): raise CannotDecide("Z3 ran out of time")
    monkeypatch.setattr(Logic, "conflicts", too_hard)
    r = rm.resolve("large", "approve", "u1")
    d = rm.vocabulary["definitions"]["large"]
    assert r.status == "review" and d["version"] == 1 and d["means"]["value"] == 200 and "proposed" not in d


def cli(monkeypatch, capsys, *args):
    monkeypatch.setattr(sys, "argv", ["rulemerge", *args])
    from rulemerge.cli import main
    code = main()
    return code, capsys.readouterr().out


@pytest.fixture
def cli_setup(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    for args in (("add-person", "p", "Pat", "boss"), ("add-fact", "answer", "choice", "--choices", "yes", "no", "maybe"),
                 ("add-fact", "grade", "choice", "--choices", "1", "2", "3"), ("add-fact", "seats", "number", "--min", "0", "--max", "100"),
                 ("add-fact", "vip", "yes_no"), ("add-action", "go", "yes_no", "--owner", "boss")):
        assert cli(monkeypatch, capsys, *args)[0] == 0
    return tmp_path


def test_cli_reads_each_value_by_its_type_in_the_vocabulary(cli_setup, monkeypatch, capsys):
    """CLAUDE.md section 6: never guess from the text. A choice called 'yes' stays text, and so does '2'."""
    code, out = cli(monkeypatch, capsys, "check", "go=yes", "--facts", "answer=yes", "grade=2", "seats=007", "vip=no", "--ref", "c1")
    assert code == 0, out
    last = [d for d in json.loads((cli_setup / "decisions.json").read_text()) if d["kind"] == "check"][-1]
    assert last["action"] == {"go": True} and last["facts"] == {"answer": "yes", "grade": "2", "seats": 7, "vip": False}


@pytest.mark.parametrize("args, words", [
    (["--facts", "seats=5.0"], "whole number"), (["--facts", "seats=abc"], "whole number"), (["--facts", "vip=maybe"], "yes or no"),
    (["--facts", "moon=1"], "unknown word"), (["--facts", "answer=perhaps"], "not a valid value"), (["--facts", "seats"], "name=value"),
])
def test_cli_refuses_values_that_do_not_fit_their_type(cli_setup, monkeypatch, capsys, args, words):
    code, out = cli(monkeypatch, capsys, "check", "go=yes", *args)
    assert code == 2 and "refused" in out and words in out


@pytest.fixture
def cli_rules(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    for args in (("add-person", "p", "Pat", "boss"), ("add-fact", "seats", "number", "--min", "0", "--max", "1000"), ("add-action", "go", "number", "--owner", "boss", "--min", "0", "--max", "100")):
        assert cli(monkeypatch, capsys, *args)[0] == 0
    return tmp_path


BIG = '{"fact":"seats","is":"at_least","value":200}'


def test_cli_define_makes_and_names_a_condition(cli_rules, monkeypatch, capsys):
    code, out = cli(monkeypatch, capsys, "define", "large", "--means", BIG, "--by", "p")
    assert code == 0 and "LIVE" in out
    assert json.loads((cli_rules / "vocabulary.json").read_text())["definitions"]["large"]["version"] == 1
    assert json.loads((cli_rules / "people.json").read_text())["owners"]["large"] == ["boss"]
    code, out = cli(monkeypatch, capsys, "define", "other", "--means", BIG, "--by", "p", "--owner", "boss")
    assert code == 0
    code, out = cli(monkeypatch, capsys, "define", "bad", "--means", '{"fact":"moon","is":"equals","value":1}', "--by", "p")
    assert code == 1 and "REJECTED" in out and "moon" in out


def test_cli_retire_rule_switches_a_rule_off(cli_rules, monkeypatch, capsys):
    cli(monkeypatch, capsys, "add-rule", "cap", "--by", "p", "--then", '{"action":"go","is":"at_most","value":5}')
    rule = json.loads((cli_rules / "rules.json").read_text())[0]["id"]
    assert cli(monkeypatch, capsys, "check", "go=50")[0] == 1
    code, out = cli(monkeypatch, capsys, "retire-rule", rule, "--by", "p")
    assert code == 0 and "RETIRED" in out                                       # a successful retirement is a success
    assert cli(monkeypatch, capsys, "check", "go=50")[0] == 0
    assert json.loads((cli_rules / "rules.json").read_text())[0]["status"] == "retired"
    code, out = cli(monkeypatch, capsys, "retire-rule", rule, "--by", "nobody")
    assert code == 2 and "refused" in out


def test_cli_remove_person(cli_rules, monkeypatch, capsys):
    cli(monkeypatch, capsys, "add-person", "q", "Quinn", "guest")
    code, out = cli(monkeypatch, capsys, "remove-person", "q")
    assert code == 0 and "removed" in out and "q" not in json.loads((cli_rules / "people.json").read_text())["people"]
    code, out = cli(monkeypatch, capsys, "remove-person", "p")                  # the only boss, and boss owns 'go'
    assert code == 2 and "refused" in out


def test_cli_json_prints_what_the_library_returns(cli_rules, monkeypatch, capsys):
    code, out = cli(monkeypatch, capsys, "--json", "define", "large", "--means", BIG, "--by", "p")
    assert code == 0 and json.loads(out)["status"] == "live" and json.loads(out)["id"] == "large"


README = (Path(__file__).parent.parent / "README.md").read_text()


def test_readme_says_numbers_are_whole():
    """CLAUDE.md section 10: decimals are not supported yet, so the README must say so and say what to do instead."""
    assert "whole number" in README and "cents" in README


def test_the_project_has_a_license():
    root = Path(__file__).parent.parent
    text = (root / "LICENSE").read_text()
    assert text.startswith("MIT License") and "Copyright (c) 2026 " in text and "THE SOFTWARE IS PROVIDED \"AS IS\"" in text
    assert "MIT" in (root / "pyproject.toml").read_text() and "MIT" in README


FENCE = re.compile(r"```(\w*)\n(.*?)```", re.S)


def test_every_readme_example_runs_and_prints_what_it_says(tmp_path, monkeypatch, capsys):
    """CLAUDE.md section 8. Each README section runs in its own folder: a copy of example/ if it says
    'the `example/` folder', otherwise only the vocabulary and people. The AI reader is skipped: it needs a key."""
    for n, section in enumerate(re.split(r"\n(?=## )", README)):
        work = tmp_path / f"section{n}"; work.mkdir(); monkeypatch.chdir(work)
        for f in (("vocabulary", "people", "rules", "decisions") if "`example/` folder" in section else ("vocabulary", "people")):
            shutil.copy(EXAMPLE / f"{f}.json", work)
        ns = {}
        for lang, code in FENCE.findall(section):
            if "llm_reader" in code or "RULEMERGE_" in code: continue
            if lang == "python":
                if "sales-rules.json" in code:                                   # the README says: rename the files first, then pass the new names
                    (work / "logs").mkdir(); (work / "rules.json").rename(work / "sales-rules.json"); (work / "decisions.json").rename(work / "logs/decisions.json")
                exec(code, ns)
                for line in code.splitlines():                                    # `value   # "literal"` must hold
                    m = re.match(r"^([A-Za-z_][\w.]*)\s+# (.+)$", line)
                    if m:
                        try: said = ast.literal_eval(m.group(2))
                        except (ValueError, SyntaxError): continue
                        assert eval(m.group(1), ns) == said, f"README says {line.strip()!r}"
            elif lang == "json":
                assert json.loads(code) == ns["result"].to_dict(), "the README JSON is not what the library returns"
            elif lang == "bash":
                shown = ""
                for line in code.splitlines():
                    words = shlex.split(line, comments=True)
                    if not words or words[0] in ("pip", "cd"): continue
                    if words[0] == "cp": shutil.copy(words[1], words[2])
                    else:
                        assert words[0] == "rulemerge", line
                        shown += cli(monkeypatch, capsys, *words[1:])[1]
                ns["shown"] = shown
            elif lang == "text":
                assert code.rstrip("\n") == ns["shown"].rstrip("\n"), "the README output is not what the command prints"


def test_the_library_names_no_subject():
    """CLAUDE.md section 2.7: words like discount, customer or interview belong in the demo, examples, tests and docs only."""
    for name in ("core", "logic", "reader", "validate", "cli", "__init__"):
        text = (Path(__file__).parent.parent / "rulemerge" / f"{name}.py").read_text().lower()
        for word in ("discount", "customer", "interview", "hiring", "seats", "refund", "invoice", "salary", "price", "finance", "sales"):
            assert word not in text, f"'{word}' is in rulemerge/{name}.py"


QUESTION = {"about": "approval", "ask": ["u_101"], "options": ["approve", "reject"], "votes": {}, "needs": []}


@pytest.mark.parametrize("file, change, words", [
    ("rules", lambda r: r[0].pop("text"), "'text'"),
    ("rules", lambda r: r[0].pop("by"), "'by'"),
    ("rules", lambda r: r[0].update(by=5), "'by'"),
    ("rules", lambda r: r[0].update(approved_by=[5]), "approved_by"),
    ("rules", lambda r: r[0].update(question="x"), "question"),
    ("rules", lambda r: r[0].update(question={**QUESTION, "about": "moon"}), "question"),
    ("rules", lambda r: r[0].update(question={k: v for k, v in QUESTION.items() if k != "options"}), "question"),
    ("rules", lambda r: r[0].update(meanings="x"), "meanings"),
    ("rules", lambda r: r[0].update(meanings=[{"label": "a"}]), "meanings"),
    ("vocabulary", lambda v: v["definitions"]["large_company"].update(proposed="x"), "proposed"),
    ("vocabulary", lambda v: v["definitions"]["large_company"].update(proposed={"id": "large_company"}), "proposed"),
])
def test_a_rule_with_missing_or_wrong_fields_is_a_clear_error(tmp_path, monkeypatch, capsys, file, change, words):
    broken(tmp_path, monkeypatch, file, change)
    with pytest.raises(ValueError) as e: RuleMerge()
    assert f"{file}.json" in str(e.value) and words in str(e.value)
    code, out = cli(monkeypatch, capsys, "list")                       # and the command line says so plainly
    assert code == 2 and "refused" in out and "Traceback" not in out and words in out


def test_an_unexpected_error_in_the_command_line_exits_with_2(cli_rules, monkeypatch, capsys):
    def boom(self, *a, **k): raise RuntimeError("boom")
    monkeypatch.setattr(RuleMerge, "check", boom)
    code, out = cli(monkeypatch, capsys, "check", "go=1")
    assert code == 2 and "boom" in out and "RuntimeError" in out and "Traceback" not in out


def test_every_change_and_every_rejected_proposal_is_written_to_decisions(tmp_path, monkeypatch):
    """CLAUDE.md section 2.6: nothing is silent."""
    monkeypatch.chdir(tmp_path)
    log = lambda: json.loads((tmp_path / "decisions.json").read_text())
    last = lambda: {k: v for k, v in log()[-1].items() if k != "at"}
    rm = RuleMerge()
    rm.add_person("u1", "Raj", "finance"); assert last() == {"id": "u1", "kind": "person", "status": "added", "name": "Raj", "role": "finance"}
    rm.add_person("u2", "Priya", "sales")
    rm.add_fact("seats", "number", min=1, max=5000); assert last() == {"id": "seats", "kind": "fact", "status": "added", "type": "number", "min": 1, "max": 5000}
    rm.add_action("discount", "number", owner="finance", min=0, max=100)
    assert last() == {"id": "discount", "kind": "action", "status": "added", "type": "number", "owners": ["finance"], "min": 0, "max": 100}
    rm.remove_person("u2"); assert last() == {"id": "u2", "kind": "person", "status": "removed", "role": "sales"}
    n = len(log())
    r = rm.add_rule("invented", "u1", then={"action": "moon", "is": "equals", "value": 1})                       # a word that isn't in the vocabulary
    assert r.status == "rejected" and len(log()) == n + 1 and last()["status"] == "rejected" and last()["id"] == r.id and last()["by"] == "u1" and "moon" in last()["why"]
    r = rm.add_rule("impossible", "u1", then={"all": [{"action": "discount", "is": "equals", "value": 5}, {"action": "discount", "is": "equals", "value": 6}]})
    assert r.status == "rejected" and last()["id"] == r.id and last()["kind"] == "rule" and last()["status"] == "rejected"      # one that can never be followed
    r = rm.define("big", {"fact": "moon", "is": "equals", "value": 1}, "u1")
    assert r.status == "rejected" and last()["id"] == "big" and last()["kind"] == "definition" and last()["status"] == "rejected"
    rm.reader = lambda text, rm_, by: {"meanings": [], "why": "It's a joke."}
    r = rm.add_rule("lol", "u1")
    assert r.status == "rejected" and last()["status"] == "rejected" and last()["why"] == "It's a joke." and last()["id"] == r.id
    ids = [d["id"] for d in log() if d["status"] == "rejected" and d["kind"] == "rule"]
    assert len(ids) == len(set(ids)) == 3 and all(ids)


def test_z3_timeout_during_a_check_is_unknown(rm, monkeypatch):
    import z3
    big(rm)
    class GivesUp:
        def add(self, *parts): pass
        def check(self): return z3.unknown
    monkeypatch.setattr(Logic, "solver", staticmethod(lambda *parts: GivesUp()))
    for action, facts in (({"discount": 5}, {"seats": 10, "cancel": False}), ({"discount": 50}, {"seats": 500, "cancel": True}), ({"discount": 15}, {})):
        v = rm.check(action, facts)
        assert v.status == "unknown" and "ran out of time" in v.message
    assert rm.check({"discount": 5}, {"seats": 10, "cancel": False}).allowed is False


def test_z3_timeout_during_a_change_never_takes_effect(rm, monkeypatch):
    import z3
    class GivesUp:
        def add(self, *parts): pass
        def check(self): return z3.unknown
    monkeypatch.setattr(Logic, "solver", staticmethod(lambda *parts: GivesUp()))
    r = rm.add_rule("cap", "u1", {"fact": "seats", "is": "at_least", "value": 200}, {"action": "discount", "is": "at_most", "value": 15})
    assert r.status == "review" and [x["status"] for x in rm.rules] == ["open"]            # waiting, not live
    assert rm.rules[0]["question"]["about"] == "check" and RuleMerge().rules[0]["status"] == "open"        # and what was written loads again


def test_reaching_the_search_limit_never_takes_effect(rm, monkeypatch):
    orig = Logic.conflicts
    monkeypatch.setattr(Logic, "conflicts", lambda self, rules, about, facts=None, rounds=5000: orig(self, rules, about, facts, rounds=0))
    r = rm.add_rule("cap", "u1", {"fact": "seats", "is": "at_least", "value": 200}, {"action": "discount", "is": "at_most", "value": 15})
    assert r.status == "review" and "too many situations" in r.message and [x["status"] for x in rm.rules] == ["open"]


def test_check_never_calls_a_model(rm, monkeypatch):
    """CLAUDE.md section 2.5: same rules, same facts, same answer. No model, and no network, in a check."""
    import socket, urllib.request
    from rulemerge import reader
    def forbidden(*a, **k): raise AssertionError("a check reached for a model or the network")
    rm.reader = forbidden
    monkeypatch.setattr(reader, "_post", forbidden); monkeypatch.setattr(urllib.request, "urlopen", forbidden); monkeypatch.setattr(socket.socket, "connect", forbidden)
    big(rm)
    seen = {rm.check({"discount": d}, f).status for d, f in ((5, {"seats": 10, "cancel": False}), (50, {"seats": 500, "cancel": True}), (5, {}), (5, {"seats": 500}))}
    assert {"allow", "block"} <= seen
    root = Path(__file__).parent.parent / "rulemerge"
    for name in ("core", "logic", "validate"):                                        # and nothing it runs on can import one
        assert not re.search(r"^\s*(from|import)\s+.*(reader|urllib|socket|http|requests|anthropic|openai)", (root / f"{name}.py").read_text(), re.M), name


def test_add_person_refuses_an_id_that_exists(rm):
    with pytest.raises(ValueError, match="u1.*already"):
        rm.add_person("u1", "Someone Else", "sales")
    assert rm.team["people"]["u1"] == {"name": "Raj", "role": "finance"}
    assert RuleMerge().team["people"]["u1"] == {"name": "Raj", "role": "finance"}      # and nothing was written



def test_remove_person_refuses_the_last_holder_of_a_role_a_rule_needs(rm):
    rm.add_person("u3", "Lee", "legal")
    r = rm.add_rule("big deals need legal", "u3", {"fact": "seats", "is": "at_least", "value": 200}, {"approval": "legal", "is": "required"})
    assert r.status == "live"
    with pytest.raises(ValueError) as e: rm.remove_person("u3")
    assert r.id in str(e.value) and "legal" in str(e.value)
    assert "u3" in RuleMerge().team["people"]                                             # still there, and the setup still loads
    rm.add_person("u4", "Kim", "legal"); rm.remove_person("u3")                           # fine once someone else holds the role


def test_remove_person_names_the_actions_that_need_the_role(rm):
    with pytest.raises(ValueError, match="discount"): rm.remove_person("u1")


# ---------------------------------------------------------------- a change replays only the past checks it can touch

WORLDS = int(os.environ.get("WORLDS", 60))          # random setups per comparison. The default keeps pytest quick; WORLDS=600 searches harder


def _cond(rnd, depth=0):
    kind = rnd.choice(["p", "q", "z", "big", "all", "any", "not"] if depth < 2 else ["p", "q", "z", "big"])
    if kind in ("p", "q"): return {"fact": kind, "is": rnd.choice(["at_least", "at_most", "equals", "more_than", "less_than"]), "value": rnd.randint(0, 10)}
    if kind == "z": return {"fact": "z", "is": "equals", "value": rnd.random() < 0.5}
    if kind == "big": return {"definition": "big"}
    if kind == "not": return {"not": _cond(rnd, depth + 1)}
    return {kind: [_cond(rnd, depth + 1) for _ in range(rnd.randint(1, 2))]}


def _then(rnd):
    if rnd.random() < 0.15: return {"approval": rnd.choice(["boss", "other"]), "is": rnd.choice(["required", "skipped"])}
    return {"action": "x", "is": rnd.choice(["at_most", "at_least", "equals"]), "value": rnd.randint(0, 20)}


def _world(seed):
    """A small random setup in the current folder. Returns (rm, the change to try on it)."""
    rnd = random.Random(seed); rm = RuleMerge()
    rm.add_person("b", "Bea", "boss"); rm.add_person("o", "Olu", "other")
    rm.add_fact("p", "number", min=0, max=10); rm.add_fact("q", "number", min=0, max=10); rm.add_fact("z", "yes_no")
    rm.add_action("x", "number", owner="boss", min=0, max=20)
    rm.define("big", {"fact": "p", "is": "at_least", "value": rnd.randint(2, 8)}, "b", owner="boss")
    for _ in range(rnd.randint(2, 4)):
        r = rm.add_rule("rule", "b", _cond(rnd) if rnd.random() < 0.8 else None, _then(rnd))
        while r.status in ("conflict", "review") and r.ask: r = rm.resolve(r.id, r.options[rnd.randrange(len(r.options))], r.ask[0])
    for n in range(rnd.randint(4, 12)):
        facts = {w: v for w, v in (("p", rnd.randint(0, 10)), ("q", rnd.randint(0, 10)), ("z", rnd.random() < 0.5)) if rnd.random() < 0.7}
        rm.check({"x": rnd.randint(0, 20)}, facts, approved_by=rnd.choice([[], ["b"], ["o"]]), ref=f"case{n}")
    live = [r["id"] for r in rm.rules if r["status"] == "live"]
    kind = rnd.choice(["add_rule", "add_rule", "retire", "retire", "define", "resolve"])
    if kind == "retire" and live: pick = rnd.choice(live); return rm, lambda rm: rm.retire_rule(pick, "b")        # chosen once, so both runs do the same
    if kind == "define":
        means = {"fact": rnd.choice(["p", "q"]), "is": "at_least", "value": rnd.randint(0, 10)}
        return rm, lambda rm: rm.define("big", means, "b")
    if kind == "resolve":
        for _ in range(8):                                   # keep proposing until one waits for an answer
            r = rm.add_rule("another", "o" if rnd.random() < 0.5 else "b", _cond(rnd), _then(rnd))
            if r.status in ("conflict", "review") and r.ask: return rm, lambda rm: rm.resolve(r.id, r.options[0], r.ask[0])
    when, then, by = _cond(rnd), _then(rnd), rnd.choice(["b", "b", "o"])
    return rm, lambda rm: rm.add_rule("new", by, when, then)


def _state():
    files = {f: json.loads(Path(f).read_text()) for f in ("vocabulary.json", "people.json", "rules.json", "decisions.json")}
    for d in files["decisions.json"]: d.pop("at", None)
    return files


def test_replaying_only_what_a_change_touches_gives_the_same_answer_as_replaying_everything(tmp_path, monkeypatch):
    """Run the same change twice on copies of the same random setup: once skipping what it cannot touch, once skipping nothing.
    Z3 may pick a different example, or a different smallest clash, on every run (even of the same code), so for a clash only the
    status is compared here. The clash search is compared on its own in the next test."""
    changed = 0
    for seed in range(WORLDS):
        home = tmp_path / f"s{seed}"; home.mkdir(); monkeypatch.chdir(home)
        rm, change = _world(seed)
        shutil.copytree(home, tmp_path / f"full{seed}")
        out = {}
        for mode, folder in (("fast", home), ("full", tmp_path / f"full{seed}")):
            monkeypatch.chdir(folder)
            with monkeypatch.context() as m:
                if mode == "full": m.setattr(Logic, "cannot_hold", lambda self, c, facts: False)      # nothing is ever left out
                try: result = change(RuleMerge()).to_dict()
                except PermissionError as e: result = {"status": "refused", "message": str(e), "changes": []}      # a rule only another role may retire
                out[mode] = (result, _state())
        (fast, fast_state), (full, full_state) = out["fast"], out["full"]
        if full["status"] == "conflict": assert fast["status"] == "conflict", f"seed {seed}"
        else: assert out["fast"] == out["full"], f"seed {seed}"
        changed += bool(fast["changes"])
    assert changed > 5, changed                                       # the comparison must have had something to compare


def test_the_clash_search_over_past_checks_is_the_same_when_it_skips_what_cannot_apply(tmp_path, monkeypatch):
    compared = found = 0
    for seed in range(WORLDS):
        home = tmp_path / f"c{seed}"; home.mkdir(); monkeypatch.chdir(home)
        rnd = random.Random(seed); rm, _ = _world(seed)
        r = rm.add_rule("another", "b", _cond(rnd), _then(rnd))
        if r.status != "conflict": continue
        rm = RuleMerge(); rule = rm._find(r.id); everyone = rm._live() + [rule]
        fast = rm._seen(rm._logic(), everyone, r.id, r.rules)
        with monkeypatch.context() as m:
            m.setattr(Logic, "cannot_hold", lambda self, c, facts: False)
            full = rm._seen(rm._logic(), everyone, r.id, r.rules)
        assert [d["id"] for d in fast] == [d["id"] for d in full], f"seed {seed}"
        compared += 1; found += bool(full)
    assert compared > 20 and found > 3, (compared, found)


def test_a_change_replays_only_the_past_checks_its_rule_can_apply_to(rm, monkeypatch):
    for n in range(10): rm.check({"discount": 5}, {"seats": n * 100 + 10, "cancel": False}, ref=f"c{n}")      # seats 10, 110, ..., 910
    rm.check({"discount": 5}, {"cancel": True}, ref="no seats given")                                          # a fact is missing
    calls = []; real = RuleMerge._verdict
    monkeypatch.setattr(RuleMerge, "_verdict", lambda self, *a, **k: calls.append(1) or real(self, *a, **k))
    r = rm.add_rule("max 9 for huge", "u1", {"fact": "seats", "is": "at_least", "value": 800}, {"action": "discount", "is": "at_most", "value": 9})
    assert r.status == "live" and r.changes == []
    assert len(calls) == 2 * 3       # seats 810 and 910 can match, and so can the check with no seats: each replayed before and after
    calls.clear()
    rm.add_rule("max 20 for all", "u1", None, {"action": "discount", "is": "at_most", "value": 20})
    assert len(calls) == 2 * 11      # a rule for everyone touches every check


def test_a_check_the_solver_cannot_place_is_replayed_not_skipped(rm, monkeypatch):
    from rulemerge.logic import CannotDecide
    for n in range(4): rm.check({"discount": 5}, {"seats": n * 100 + 10, "cancel": False}, ref=f"c{n}")
    def give_up(self, c, facts): raise CannotDecide("Z3 ran out of time")
    monkeypatch.setattr(Logic, "cannot_hold", give_up)
    calls = []; real = RuleMerge._verdict
    monkeypatch.setattr(RuleMerge, "_verdict", lambda self, *a, **k: calls.append(1) or real(self, *a, **k))
    rm.add_rule("max 9 for huge", "u1", {"fact": "seats", "is": "at_least", "value": 800}, {"action": "discount", "is": "at_most", "value": 9})
    assert len(calls) == 2 * 4


# ---------------------------------------------------------------- a busy provider is waited for, a wrong key is not

def _flaky(failures, status):
    """A post() that fails `failures` times with `status`, then answers with a refusal. Returns it and the list of calls."""
    from rulemerge import reader
    calls = []
    def post(url, key, body):
        calls.append(1)
        if len(calls) <= failures: raise reader.HTTPFailure(f"{status} from {url}: busy", status)
        return {"choices": [{"message": {"content": '{"why": "ok", "meanings": []}'}}]}
    return post, calls


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_a_busy_provider_is_retried_after_a_wait(rm, monkeypatch, status):
    from rulemerge import reader
    waits = []; monkeypatch.setattr(reader.time, "sleep", waits.append)
    post, calls = _flaky(2, status)
    assert reader.llm_reader(model="m", api_key="k", post=post)("x", rm, "u1")["why"] == "ok"
    assert len(calls) == 3 and waits == [2, 4]


def test_a_provider_that_stays_busy_ends_in_an_error_not_a_rule(rm, monkeypatch):
    from rulemerge import reader
    waits = []; monkeypatch.setattr(reader.time, "sleep", waits.append)
    post, calls = _flaky(99, 503)
    with pytest.raises(reader.HTTPFailure, match="503"): reader.llm_reader(model="m", api_key="k", post=post)("x", rm, "u1")
    assert len(calls) == 4 and waits == [2, 4, 8]


@pytest.mark.parametrize("status", [401, 403, 404])
def test_a_wrong_key_or_address_is_not_retried(rm, monkeypatch, status):
    from rulemerge import reader
    waits = []; monkeypatch.setattr(reader.time, "sleep", waits.append)
    post, calls = _flaky(99, status)
    with pytest.raises(reader.HTTPFailure): reader.llm_reader(model="m", api_key="k", post=post)("x", rm, "u1")
    assert len(calls) == 1 and waits == []


# ---------------------------------------------------------------- models write "yes" and "10" as text

def _draft(rm, value, word="cancel", is_="equals"):
    from rulemerge.reader import to_meanings
    answer = {"why": "", "meanings": [{"label": "a", "when": [[{"word": word, "is": is_, "value": value}]], "then": [{"word": "discount", "is": "at_most", "value": 10}]}]}
    return to_meanings(answer, rm.vocabulary)["meanings"][0]["when"]["value"]


@pytest.mark.parametrize("text, value", [("yes", True), ("Yes", True), ("true", True), ("no", False), ("FALSE", False)])
def test_the_reader_reads_yes_no_text_by_the_type_of_the_word(rm, text, value):
    assert _draft(rm, text) is value


def test_the_reader_reads_whole_number_text_by_the_type_of_the_word(rm):
    assert _draft(rm, "300", "seats", "at_least") == 300 and _draft(rm, "-5", "seats", "at_least") == -5


def test_text_that_is_not_the_type_is_left_for_the_vocabulary_to_refuse(rm):
    assert _draft(rm, "maybe") == "maybe" and _draft(rm, "ten", "seats", "at_least") == "ten" and _draft(rm, "1.5", "seats", "at_least") == "1.5"


def test_a_rule_the_model_writes_with_yes_goes_through(rm):
    from rulemerge import reader
    answer = '{"why": "", "meanings": [{"label": "a", "when": [[{"word": "cancel", "is": "equals", "value": "yes"}]], "then": [{"word": "discount", "is": "at_most", "value": 10}]}]}'
    rm.reader = reader.llm_reader(model="m", api_key="k", post=lambda *a: {"choices": [{"message": {"content": answer}}]})
    assert rm.add_rule("cancelers get at most 10%", "u1").status == "live"
    assert rm.check({"discount": 11}, {"seats": 5, "cancel": True}).status == "block"


# ---------------------------------------------------------------- answers count only once every clash is settled

def _two_clashes(rm, wake_when, other_when):
    """Two separate pairs of rules, one about discount and one about gift, that clash when `wake` rules apply."""
    rm.add_action("gift", "number", owner="finance", min=0, max=100)
    for word in ("discount", "gift"):
        assert rm.add_rule(f"low {word}", "u1", when=wake_when, then={"action": word, "is": "at_most", "value": 10}, id=f"low_{word}").status == "live"
    return {word: {"when": other_when, "then": {"action": word, "is": "at_least", "value": 30}, "id": f"high_{word}"} for word in ("discount", "gift")}


def _rules_on_disk():
    return {r["id"]: r["gives_way_to"] for r in json.loads(Path("rules.json").read_text())}


def _cancelling_case(rm):
    return rm.check({"discount": 20, "gift": 30}, {"seats": 5, "cancel": True}).status


@pytest.fixture
def retiring(rm):
    """Retiring `floor` wakes two rules, and each clashes with another one."""
    cancel = {"fact": "cancel", "is": "equals", "value": True}
    rm.add_action("gift", "number", owner="finance", min=0, max=100)
    at_least_20 = lambda w: {"action": w, "is": "at_least", "value": 20}
    rm.add_rule("floor", "u1", then={"all": [at_least_20("discount"), at_least_20("gift")]}, id="floor")
    for word in ("discount", "gift"):
        rm.add_rule(f"low {word}", "u1", when=cancel, then={"action": word, "is": "at_most", "value": 10}, id=f"low_{word}")
        assert rm.resolve(f"low_{word}", f"low_{word}", "u1").status == "live"
        assert rm.add_rule(f"high {word}", "u1", when=cancel, then={"action": word, "is": "at_least", "value": 30}, id=f"high_{word}").status == "live"
    assert rm.retire_rule("floor", "u1").rules == ["low_discount", "high_discount"]
    return rm


def test_rejecting_a_retirement_drops_the_answers_already_given(retiring):
    before = _rules_on_disk()
    assert _cancelling_case(retiring) == "block"
    assert retiring.resolve("floor", "high_discount", "u1").status == "conflict"   # the second clash
    assert _cancelling_case(retiring) == "block" and _rules_on_disk() == before
    assert retiring.resolve("floor", "reject", "u1").status == "live"
    assert _cancelling_case(retiring) == "block" and _rules_on_disk() == before


def test_the_answers_take_effect_when_the_retirement_goes_through(retiring):
    retiring.resolve("floor", "high_discount", "u1")
    done = retiring.resolve("floor", "high_gift", "u1")
    assert done.status == "retired" and ["low_discount"] in _rules_on_disk()["high_discount"]
    assert retiring.check({"discount": 10, "gift": 10}, {"seats": 5, "cancel": True}).status == "allow"


def test_rejecting_a_new_meaning_drops_the_answers_already_given(rm):
    rm.define("big", {"fact": "seats", "is": "at_least", "value": 1000}, "u1")
    others = _two_clashes(rm, {"definition": "big"}, {"fact": "seats", "is": "less_than", "value": 500})
    for rule in others.values(): assert rm.add_rule("small", "u1", **rule).status == "live"
    before = _rules_on_disk()
    assert rm.define("big", {"fact": "seats", "is": "at_least", "value": 100}, "u1").status == "conflict"
    assert rm.resolve("big", "high_discount", "u1").status == "conflict" and _rules_on_disk() == before
    assert rm.resolve("big", "reject", "u1").status == "rejected" and _rules_on_disk() == before


def test_rejecting_a_new_rule_drops_the_answers_already_given(rm):
    rm.add_action("gift", "number", owner="finance", min=0, max=100)
    for word in ("discount", "gift"): rm.add_rule(f"low {word}", "u1", then={"action": word, "is": "at_most", "value": 10}, id=f"low_{word}")
    before = _rules_on_disk()
    both = {"all": [{"action": w, "is": "at_least", "value": 30} for w in ("discount", "gift")]}
    first = rm.add_rule("high", "u1", then=both, id="high").rules       # either clash may be found first
    assert rm.resolve("high", next(i for i in first if i != "high"), "u1").status == "conflict"
    assert rm.resolve("high", "reject", "u1").status == "rejected"
    assert {i: g for i, g in _rules_on_disk().items() if i != "high"} == before


def test_a_malformed_held_answer_is_an_error_on_load(rm):
    rm.add_rule("cap", "u1", then={"action": "discount", "is": "at_most", "value": 10}, id="cap")
    rules = json.loads(Path("rules.json").read_text())
    Path("rules.json").write_text(json.dumps([{**rules[0], "settled": [["cap"]]}]))
    with pytest.raises(ValueError, match="rules.json: rule 'cap': settled"): RuleMerge()


# ---------------------------------------------------------------- open questions follow the people

def test_a_waiting_rule_is_asked_of_whoever_holds_the_role_now(rm):
    cap = {"action": "discount", "is": "at_most", "value": 15}
    assert rm.add_rule("cap", "u2", then=cap, id="cap").ask == ["u1"]
    rm.add_person("u3", "Meera", "finance")
    assert RuleMerge().rules[0]["question"]["ask"] == ["u1", "u3"]
    rm.remove_person("u1")
    assert RuleMerge().rules[0]["question"]["ask"] == ["u3"]
    assert rm.resolve("cap", "approve", "u3").status == "live"


def test_a_vote_from_someone_who_left_does_not_break_the_next_question(rm):
    rm.define("big", {"fact": "seats", "is": "at_least", "value": 1000}, "u2")
    assert rm.add_rule("low", "u1", when={"definition": "big"}, then={"action": "discount", "is": "at_most", "value": 10}, id="low").status == "live"
    assert rm.add_rule("high", "u1", when={"fact": "seats", "is": "less_than", "value": 500}, then={"action": "discount", "is": "at_least", "value": 30}, id="high").status == "live"
    assert rm.define("big", {"fact": "seats", "is": "at_least", "value": 100}, "u2").ask == ["u1"]
    assert rm.resolve("big", "approve", "u1").status == "conflict"
    rm.add_person("u5", "Sam", "sales"); rm.remove_person("u2")          # the proposer, who had voted
    again = rm.resolve("big", "high", "u1")
    assert again.status == "review" and again.ask == ["u5"]
    assert rm.resolve("big", "approve", "u5").status == "live"


def test_the_only_person_who_can_say_what_they_meant_is_not_removed(rm):
    two = [{"label": x, "when": {"all": []}, "then": {"action": "discount", "is": "at_most", "value": v}} for x, v in (("ten", 10), ("twenty", 20))]
    rm.reader = lambda *a: {"meanings": two}
    rm.add_rule("cap it", "u2", id="vague")
    with pytest.raises(ValueError, match="vague"): rm.remove_person("u2")
    rm.resolve("vague", "reject", "u2"); rm.remove_person("u2")
