"""rulemerge demo: the whole idea in one run. Everything printed comes from the real engine."""
import json
import tempfile
from pathlib import Path

from .core import RuleMerge

fact = lambda w, i, v: {"fact": w, "is": i, "value": v}
act = lambda w, i, v: {"action": w, "is": i, "value": v}
approval = lambda role, i: {"approval": role, "is": i}


def show(r):
    print(f"  {r.status.upper():<9} {r.id}  {r.message}")
    if getattr(r, "seen_in", None): print(f"            already came up in: {', '.join(r.seen_in)}")
    for c in getattr(r, "changes", []): print(f"            {c['case']}: {json.dumps(c['action'])} was {c['was']}, now {c['now']}")
    if r.ask: print(f"            ask: {', '.join(r.ask)}" + (f"   options: {', '.join(r.options)}" if getattr(r, "options", None) else ""))
    return r


def title(t): print(f"\n{t}\n{'-' * len(t)}")


def run():
    folder = Path(tempfile.mkdtemp(prefix="rulemerge-"))
    files = lambda subject: {f: folder / subject / f"{f}.json" for f in ("vocabulary", "people", "rules", "decisions")}
    rm = RuleMerge(**files("sales"))
    rm.add_person("u_101", "Raj", "finance_lead"); rm.add_person("u_102", "Priya", "sales_lead"); rm.add_person("u_103", "Dana", "operations_lead")
    rm.add_fact("seats", "number", min=1, max=5000); rm.add_fact("tokens_per_month", "number", min=0, max=10**9); rm.add_fact("asked_to_cancel", "yes_no")
    rm.add_action("discount_percent", "number", owner="finance_lead", min=0, max=100)
    rm.define("large_company", fact("seats", "at_least", 200), by="u_102")
    acme = {"seats": 300, "tokens_per_month": 2_000_000, "asked_to_cancel": False}
    cobalt = {"seats": 12, "tokens_per_month": 40_000_000, "asked_to_cancel": True}
    ember = {"seats": 700, "tokens_per_month": 3_000_000, "asked_to_cancel": True}

    def add(text, by, when, then):
        print(f"\n  {by}: \"{text}\""); return show(rm.add_rule(text, by, when, then))

    title("1. The agent works for a while. No rules yet.")
    for ref, c, d in (("cus_acme", acme, 10), ("cus_cobalt", cobalt, 20), ("cus_ember", ember, 20)):
        print(f"\n  check {d}% for {ref}"); show(rm.check({"discount_percent": d}, c, ref=ref))

    title("2. Two people give it rules that both make sense")
    cap = add("Large companies never get more than 15% off", "u_101", {"definition": "large_company"}, act("discount_percent", "at_most", 15))
    save = add("Give 20% to anyone who asks to cancel", "u_102", fact("asked_to_cancel", "equals", True), act("discount_percent", "equals", 20))

    title("3. Only the owner can settle it")
    print(f"\n  u_102 answers {save.id} gives way")
    try: rm.resolve(save.id, save.id, by="u_102")
    except PermissionError as e: print(f"  REFUSED   {e}")
    print(f"\n  u_101 answers {save.id} gives way"); show(rm.resolve(save.id, save.id, by="u_101"))

    title("4. The agent asks before it acts")
    print("\n  check 20% for cus_cobalt"); show(rm.check({"discount_percent": 20}, cobalt, ref="cus_cobalt"))
    print("\n  check 20% for cus_ember"); show(rm.check({"discount_percent": 20}, ember, ref="cus_ember"))
    print("\n  check 5%, but we only know the seats"); show(rm.check({"discount_percent": 5}, {"seats": 12}, ref="cus_new"))

    title("5. Any two rules are fine. All three are not.")
    add("No discount without finance saying yes", "u_101", act("discount_percent", "more_than", 0), approval("finance_lead", "required"))
    print("\n  check 20% for cus_cobalt"); show(rm.check({"discount_percent": 20}, cobalt, ref="cus_cobalt"))
    quiet = add("Don't bother finance about accounts under 50 seats", "u_103", fact("seats", "less_than", 50), approval("finance_lead", "skipped"))
    for i in quiet.rules: print(f"            {i}  {rm._find(i)['text']}")
    print("\n  u_101 rejects it"); show(rm.resolve(quiet.id, "reject", by="u_101"))

    title("6. Someone changes what a word means")
    print("\n  u_102: \"A large company is now one using over 10 million tokens a month\"")
    show(rm.define("large_company", fact("tokens_per_month", "more_than", 10_000_000), by="u_102"))
    print("\n  u_101 approves"); show(rm.resolve("large_company", "approve", by="u_101"))

    title("7. Same engine, different subject: hiring")
    hr = RuleMerge(**files("hiring"))
    hr.add_person("emp_7", "Lena", "recruiting"); hr.add_person("emp_12", "Omar", "engineering_manager")
    hr.add_fact("years_experience", "number", min=0, max=50); hr.add_fact("source", "choice", choices=["referral", "job_board", "agency"])
    hr.add_action("interviews", "number", owner="recruiting", min=0, max=8)
    print("\n  emp_7: \"Referrals get at most 2 interviews\"")
    show(hr.add_rule("Referrals get at most 2 interviews", "emp_7", fact("source", "equals", "referral"), act("interviews", "at_most", 2)))
    print("\n  emp_12: \"Anyone with under 3 years needs at least 3 interviews\"")
    r = show(hr.add_rule("Anyone with under 3 years needs at least 3 interviews", "emp_12", fact("years_experience", "less_than", 3), act("interviews", "at_least", 3)))
    print(f"            breaks on: {json.dumps(r.example)}")
    print(f"\nThe four files are in {folder}/sales")
