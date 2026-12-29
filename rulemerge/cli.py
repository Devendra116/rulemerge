"""The command line. Every library call has a command; there is no logic of its own here.

Exit code: 0 for live, retired or allow. 1 for any other answer. 2 for refused or an error.
"""
import argparse
import json
import sys

from .core import RuleMerge

FILES = ("vocabulary", "people", "rules", "decisions")


def main():
    args = _parser().parse_args()
    if args.cmd == "demo":
        from .demo import run
        run()
        return 0
    try:
        return _run(args)
    except (PermissionError, ValueError, FileNotFoundError) as error:
        print(f"refused   {error}")
        return 2
    except Exception as error:
        if isinstance(error, ConnectionError) and args.cmd == "add-rule":
            print(f"refused   The AI reader isn't available ({error}). Check RULEMERGE_BASE_URL, "
                  "RULEMERGE_API_KEY and RULEMERGE_MODEL, or pass --when and --then.")
        else:
            print(f"error     {type(error).__name__}: {error}")
        return 2


def _run(args):
    reader = None
    if args.cmd == "add-rule" and not args.then:        # plain English needs the model
        from .reader import llm_reader
        reader = llm_reader()
    rm = RuleMerge(args.vocabulary, args.people, args.rules, args.decisions, reader)

    if args.cmd in ("list", "remove-person", "add-person", "add-fact", "add-action"):
        _simple(rm, args)
        return 0
    result = _call(rm, args)
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        from .demo import show
        show(result)
    return 0 if result.status in ("live", "allow", "retired") else 1


def _simple(rm, args):
    """The commands that have nothing to return: they print what they did."""
    if args.cmd == "list":
        for rule in rm.rules:
            print(f"{rule['status']:<9} {rule['id']}  {rule['by']}  {rule['text']}")
    elif args.cmd == "remove-person":
        rm.remove_person(args.id)
        print(f"removed   {args.id}")
    elif args.cmd == "add-person":
        rm.add_person(args.id, args.name, args.role)
        print(f"added     {args.id}")
    else:
        _add_word(rm, args)
        print(f"added     {args.name}")


def _add_word(rm, args):
    limits = {key: value for key in ("min", "max", "choices")
              if (value := getattr(args, key)) is not None}
    if args.cmd == "add-fact":
        rm.add_fact(args.name, args.type, **limits)
    else:
        rm.add_action(args.name, args.type, args.owner, **limits)


def _call(rm, args):
    """The commands that return a Result or a Verdict."""
    if args.cmd == "check":
        return rm.check(_pairs(rm, args.action), _pairs(rm, args.facts),
                        args.approved_by, args.ref)
    if args.cmd == "add-rule":
        return rm.add_rule(args.text, args.by, args.when, args.then, args.id)
    if args.cmd == "define":
        return rm.define(args.name, args.means, args.by, args.owner)
    if args.cmd == "retire-rule":
        return rm.retire_rule(args.id, args.by)
    return rm.resolve(args.id, args.answer, args.by)


def _pairs(rm, items):
    """name=value, each value read by the type the vocabulary gives that name."""
    pairs = {}
    for item in items:
        word, equals, text = item.partition("=")
        if not equals:
            raise ValueError(f"'{item}' should look like name=value")
        pairs[word] = rm.read_value(word, text)
    return pairs


def _parser():
    parser = argparse.ArgumentParser(
        prog="rulemerge", description="Merge conflicts, for the rules you give an AI agent.")
    for name in FILES:
        parser.add_argument(f"--{name}", metavar="FILE", help=f"default: {name}.json")
    parser.add_argument("--json", action="store_true", help="print raw JSON")
    commands = parser.add_subparsers(dest="cmd", required=True)

    # the order here is the order `--help` lists them in
    commands.add_parser("demo", help="see the whole idea in one run")
    _check_command(commands)
    _rule_commands(commands)
    _people_commands(commands)
    _word_commands(commands)
    commands.add_parser("list", help="every rule and its status")
    return parser


def _check_command(commands):
    check = commands.add_parser("check", help="may the agent do this?")
    check.add_argument("action", nargs="+", metavar="name=value")
    check.add_argument("--facts", nargs="*", default=[], metavar="name=value")
    check.add_argument("--ref")
    check.add_argument("--approved-by", nargs="*", default=[])


def _rule_commands(commands):
    add_rule = commands.add_parser("add-rule")
    add_rule.add_argument("text")
    add_rule.add_argument("--by", required=True)
    add_rule.add_argument("--id")
    add_rule.add_argument("--when", type=json.loads, help="JSON condition")
    add_rule.add_argument("--then", type=json.loads, help="JSON condition")

    resolve = commands.add_parser("resolve")
    resolve.add_argument("id")
    resolve.add_argument("answer")
    resolve.add_argument("--by", required=True)

    define = commands.add_parser("define", help="name a condition, or change what a name means")
    define.add_argument("name")
    define.add_argument("--by", required=True)
    define.add_argument("--means", type=json.loads, required=True, help="JSON condition")
    define.add_argument("--owner", help="role that owns the name (default: the role of --by)")

    retire = commands.add_parser("retire-rule", help="switch a rule off")
    retire.add_argument("id")
    retire.add_argument("--by", required=True)


def _people_commands(commands):
    remove = commands.add_parser("remove-person")
    remove.add_argument("id")

    person = commands.add_parser("add-person")
    person.add_argument("id")
    person.add_argument("name")
    person.add_argument("role")


def _word_commands(commands):
    for kind in ("fact", "action"):
        word = commands.add_parser(f"add-{kind}")
        word.add_argument("name")
        word.add_argument("type", choices=["number", "yes_no", "choice"])
        word.add_argument("--min", type=int)
        word.add_argument("--max", type=int)
        word.add_argument("--choices", nargs="+")
        if kind == "action":
            word.add_argument("--owner", required=True, nargs="+",
                              help="role(s) that approve rules about it")


if __name__ == "__main__":
    sys.exit(main())
