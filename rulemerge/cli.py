import argparse
import json
import sys

from .core import RuleMerge


def pairs(rm, items):
    """name=value, each value read by the type the vocabulary gives that name."""
    out = {}
    for item in items:
        word, equals, text = item.partition("=")
        if not equals: raise ValueError(f"'{item}' should look like name=value")
        out[word] = rm.read_value(word, text)
    return out


def main():
    p = argparse.ArgumentParser(prog="rulemerge", description="Merge conflicts, for the rules you give an AI agent.")
    for f in ("vocabulary", "people", "rules", "decisions"): p.add_argument(f"--{f}", metavar="FILE", help=f"default: {f}.json")
    p.add_argument("--json", action="store_true", help="print raw JSON")
    s = p.add_subparsers(dest="cmd", required=True)
    s.add_parser("demo", help="see the whole idea in one run")
    c = s.add_parser("check", help="may the agent do this?"); c.add_argument("action", nargs="+", metavar="name=value")
    c.add_argument("--facts", nargs="*", default=[], metavar="name=value"); c.add_argument("--ref"); c.add_argument("--approved-by", nargs="*", default=[])
    r = s.add_parser("add-rule"); r.add_argument("text"); r.add_argument("--by", required=True); r.add_argument("--id")
    r.add_argument("--when", type=json.loads, help="JSON condition"); r.add_argument("--then", type=json.loads, help="JSON condition")
    r = s.add_parser("resolve"); r.add_argument("id"); r.add_argument("answer"); r.add_argument("--by", required=True)
    r = s.add_parser("define", help="name a condition, or change what a name means"); r.add_argument("name"); r.add_argument("--by", required=True)
    r.add_argument("--means", type=json.loads, required=True, help="JSON condition"); r.add_argument("--owner", help="role that owns the name (default: the role of --by)")
    r = s.add_parser("retire-rule", help="switch a rule off"); r.add_argument("id"); r.add_argument("--by", required=True)
    r = s.add_parser("remove-person"); r.add_argument("id")
    a = s.add_parser("add-person"); a.add_argument("id"); a.add_argument("name"); a.add_argument("role")
    for kind in ("fact", "action"):
        a = s.add_parser(f"add-{kind}"); a.add_argument("name"); a.add_argument("type", choices=["number", "yes_no", "choice"])
        a.add_argument("--min", type=int); a.add_argument("--max", type=int); a.add_argument("--choices", nargs="+")
        if kind == "action": a.add_argument("--owner", required=True, nargs="+", help="role(s) that approve rules about it")
    s.add_parser("list", help="every rule and its status")
    o = p.parse_args()
    if o.cmd == "demo":
        from .demo import run
        run(); return 0
    try:
        reader = None
        if o.cmd == "add-rule" and not o.then:
            from .reader import llm_reader
            reader = llm_reader()
        rm = RuleMerge(o.vocabulary, o.people, o.rules, o.decisions, reader)
        limits = {k: v for k in ("min", "max", "choices") if (v := getattr(o, k, None)) is not None}
        if o.cmd == "list":
            for x in rm.rules: print(f"{x['status']:<9} {x['id']}  {x['by']}  {x['text']}")
            return 0
        if o.cmd == "remove-person": rm.remove_person(o.id); print(f"removed   {o.id}"); return 0
        if o.cmd == "add-person": rm.add_person(o.id, o.name, o.role); print(f"added     {o.id}"); return 0
        if o.cmd == "add-fact": rm.add_fact(o.name, o.type, **limits); print(f"added     {o.name}"); return 0
        if o.cmd == "add-action": rm.add_action(o.name, o.type, o.owner, **limits); print(f"added     {o.name}"); return 0
        if o.cmd == "check": out = rm.check(pairs(rm, o.action), pairs(rm, o.facts), o.approved_by, o.ref)
        elif o.cmd == "add-rule": out = rm.add_rule(o.text, o.by, o.when, o.then, o.id)
        elif o.cmd == "define": out = rm.define(o.name, o.means, o.by, o.owner)
        elif o.cmd == "retire-rule": out = rm.retire_rule(o.id, o.by)
        else: out = rm.resolve(o.id, o.answer, o.by)
    except (PermissionError, ValueError, FileNotFoundError) as e: print(f"refused   {e}"); return 2
    except Exception as e:
        if isinstance(e, ConnectionError) and o.cmd == "add-rule":
            print(f"refused   The AI reader isn't available ({e}). Check RULEMERGE_BASE_URL, RULEMERGE_API_KEY and RULEMERGE_MODEL, or pass --when and --then."); return 2
        print(f"error     {type(e).__name__}: {e}"); return 2         # exit code 2 means refused or an error
    if o.json: print(json.dumps(out.to_dict(), indent=2))
    else:
        from .demo import show
        show(out)
    return 0 if out.status in ("live", "allow", "retired") else 1


if __name__ == "__main__": sys.exit(main())
