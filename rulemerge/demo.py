"""rulemerge demo: the whole idea in one run. Everything printed comes from the real engine."""
import json
import tempfile
from pathlib import Path

from .core import RuleMerge


def fact(word, comparison, value):
    return {"fact": word, "is": comparison, "value": value}


def act(word, comparison, value):
    return {"action": word, "is": comparison, "value": value}


def approval(role, comparison):
    return {"approval": role, "is": comparison}


def show(result):
    """Print a Result or a Verdict. The command line uses this too."""
    print(f"  {result.status.upper():<9} {result.id}  {result.message}")
    if getattr(result, "seen_in", None):
        print(f"            already came up in: {', '.join(result.seen_in)}")
    for change in getattr(result, "changes", []):
        print(f"            {change['case']}: {json.dumps(change['action'])} "
              f"was {change['was']}, now {change['now']}")
    if result.ask:
        line = f"            ask: {', '.join(result.ask)}"
        if getattr(result, "options", None):
            line += f"   options: {', '.join(result.options)}"
        print(line)
    return result


def title(text):
    print(f"\n{text}\n{'-' * len(text)}")


def _files(folder, subject):
    return {name: folder / subject / f"{name}.json"
            for name in ("vocabulary", "people", "rules", "decisions")}


def run():
    folder = Path(tempfile.mkdtemp(prefix="rulemerge-"))
    _sales(RuleMerge(**_files(folder, "sales")))
    _hiring(RuleMerge(**_files(folder, "hiring")))
    print(f"\nThe four files are in {folder}/sales")


# Each customer the agent is talking to
ACME = {"seats": 300, "tokens_per_month": 2_000_000, "asked_to_cancel": False}
COBALT = {"seats": 12, "tokens_per_month": 40_000_000, "asked_to_cancel": True}
EMBER = {"seats": 700, "tokens_per_month": 3_000_000, "asked_to_cancel": True}


def _sales(rm):
    """The story, one numbered step at a time."""
    _set_up_sales(rm)
    _rules_and_first_clash(rm)
    _three_rules_clash(rm)
    _new_meaning(rm)


def _set_up_sales(rm):
    rm.add_person("u_101", "Raj", "finance_lead")
    rm.add_person("u_102", "Priya", "sales_lead")
    rm.add_person("u_103", "Dana", "operations_lead")
    rm.add_fact("seats", "number", min=1, max=5000)
    rm.add_fact("tokens_per_month", "number", min=0, max=10**9)
    rm.add_fact("asked_to_cancel", "yes_no")
    rm.add_action("discount_percent", "number", owner="finance_lead", min=0, max=100)
    rm.define("large_company", fact("seats", "at_least", 200), by="u_102")


def _add(rm, text, by, when, then):
    print(f"\n  {by}: \"{text}\"")
    return show(rm.add_rule(text, by, when, then))


def _check(rm, heading, percent, facts, ref):
    print(f"\n  {heading}")
    show(rm.check({"discount_percent": percent}, facts, ref=ref))


def _rules_and_first_clash(rm):
    title("1. The agent works for a while. No rules yet.")
    for ref, facts, percent in (("cus_acme", ACME, 10), ("cus_cobalt", COBALT, 20),
                                ("cus_ember", EMBER, 20)):
        _check(rm, f"check {percent}% for {ref}", percent, facts, ref)

    title("2. Two people give it rules that both make sense")
    _add(rm, "Large companies never get more than 15% off", "u_101",
         {"definition": "large_company"}, act("discount_percent", "at_most", 15))
    save = _add(rm, "Give 20% to anyone who asks to cancel", "u_102",
                fact("asked_to_cancel", "equals", True), act("discount_percent", "equals", 20))

    title("3. Only the owner can settle it")
    print(f"\n  u_102 answers {save.id} gives way")
    try:
        rm.resolve(save.id, save.id, by="u_102")
    except PermissionError as error:
        print(f"  REFUSED   {error}")
    print(f"\n  u_101 answers {save.id} gives way")
    show(rm.resolve(save.id, save.id, by="u_101"))

    title("4. The agent asks before it acts")
    _check(rm, "check 20% for cus_cobalt", 20, COBALT, "cus_cobalt")
    _check(rm, "check 20% for cus_ember", 20, EMBER, "cus_ember")
    _check(rm, "check 5%, but we only know the seats", 5, {"seats": 12}, "cus_new")


def _three_rules_clash(rm):
    title("5. Any two rules are fine. All three are not.")
    _add(rm, "No discount without finance saying yes", "u_101",
         act("discount_percent", "more_than", 0), approval("finance_lead", "required"))
    _check(rm, "check 20% for cus_cobalt", 20, COBALT, "cus_cobalt")
    quiet = _add(rm, "Don't bother finance about accounts under 50 seats", "u_103",
                 fact("seats", "less_than", 50), approval("finance_lead", "skipped"))
    for rule_id in quiet.rules:
        print(f"            {rule_id}  {rm._find(rule_id)['text']}")
    print("\n  u_101 rejects it")
    show(rm.resolve(quiet.id, "reject", by="u_101"))


def _new_meaning(rm):
    title("6. Someone changes what a word means")
    print("\n  u_102: \"A large company is now one using over 10 million tokens a month\"")
    show(rm.define("large_company", fact("tokens_per_month", "more_than", 10_000_000), by="u_102"))
    print("\n  u_101 approves")
    show(rm.resolve("large_company", "approve", by="u_101"))


def _hiring(rm):
    """The same engine with completely different words."""
    title("7. Same engine, different subject: hiring")
    rm.add_person("emp_7", "Lena", "recruiting")
    rm.add_person("emp_12", "Omar", "engineering_manager")
    rm.add_fact("years_experience", "number", min=0, max=50)
    rm.add_fact("source", "choice", choices=["referral", "job_board", "agency"])
    rm.add_action("interviews", "number", owner="recruiting", min=0, max=8)

    text = "Referrals get at most 2 interviews"
    print(f"\n  emp_7: \"{text}\"")
    show(rm.add_rule(text, "emp_7", fact("source", "equals", "referral"),
                     act("interviews", "at_most", 2)))

    text = "Anyone with under 3 years needs at least 3 interviews"
    print(f"\n  emp_12: \"{text}\"")
    result = show(rm.add_rule(text, "emp_12", fact("years_experience", "less_than", 3),
                              act("interviews", "at_least", 3)))
    print(f"            breaks on: {json.dumps(result.example)}")
