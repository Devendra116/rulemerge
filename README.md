# rulemerge

**Merge conflicts, for the rules you give an AI agent.**

When several people instruct one shared agent, their rules can contradict each other. The agent quietly picks one, and nobody finds out. `rulemerge` catches the conflict when the rule is added, shows where it already came up, and asks the owner to settle it.

```bash
pip install .
rulemerge demo
```

## Use it

One call, right before your agent acts. These examples run from the `example/` folder of this repo, which holds the four files after the rules below have been added:

```python
from rulemerge import RuleMerge

rm = RuleMerge()          # reads the four files below from the current directory

verdict = rm.check({"discount_percent": 20}, facts={"seats": 700, "asked_to_cancel": True}, ref="cus_ember")

verdict.status    # "block"
verdict.message   # 'rule_c8aa51 says "Large companies never get more than 15% off".'
verdict.rules     # ["rule_c8aa51"]
verdict.ask       # []
```

`status` is one of `allow`, `ask`, `block` or `unknown`. When it is `ask`, `verdict.ask` lists the people who could approve.

It's a plain function: dicts in, JSON out. It doesn't care how your agent or its tools are built.

## Add a rule

Start from a folder that holds only `vocabulary.json` and `people.json`. Say what the agent has already done, then add the first rule:

```python
from rulemerge import RuleMerge

rm = RuleMerge()
rm.check({"discount_percent": 20}, facts={"seats": 700, "asked_to_cancel": True}, ref="cus_ember")   # no rules yet, so this is allowed

result = rm.add_rule(
    "Large companies never get more than 15% off", by="u_101",
    when={"definition": "large_company"},
    then={"action": "discount_percent", "is": "at_most", "value": 15},
)
result.status     # "live"
```

A second person adds a rule that clashes with it:

```python
result = rm.add_rule(
    "Give 20% to anyone who asks to cancel", by="u_102",
    when={"fact": "asked_to_cancel", "is": "equals", "value": True},
    then={"action": "discount_percent", "is": "equals", "value": 20},
)
```

```json
{
  "id": "rule_821c29",
  "status": "conflict",
  "message": "These 2 rules can't all be followed. Which one gives way?",
  "rules": ["rule_c8aa51", "rule_821c29"],
  "seen_in": ["cus_ember"],
  "example": { "seats": 200, "asked_to_cancel": true, "region": "Europe" },
  "ask": ["u_101"],
  "options": ["rule_c8aa51", "rule_821c29", "reject"],
  "changes": []
}
```

`seen_in` lists past decisions where the conflict really came up. The owner answers, and the rule goes live:

```python
result = rm.resolve("rule_821c29", "rule_821c29", by="u_101")   # rule_821c29 gives way where both apply
result.status     # "live"
```

To write rules in plain English, plug in the reader. It drafts `when` and `then` with any model behind an OpenAI-compatible `/chat/completions` API, over plain HTTP with no extra packages. Anything outside your vocabulary is rejected:

```bash
export RULEMERGE_BASE_URL=https://api.anthropic.com/v1   # or https://api.openai.com/v1 (default), OpenRouter, Ollama...
export RULEMERGE_MODEL=claude-haiku-5-5
read -rsp "API key: " RULEMERGE_API_KEY; echo; export RULEMERGE_API_KEY   # hidden prompt; falls back to OPENAI_API_KEY
```

Type the key at the `read` prompt instead of writing it in a command. That keeps it out of your shell history and `ps`, and it lives only in that terminal session. In production, have your secret manager set `RULEMERGE_API_KEY` for the process. Don't put the key in a command, a rules file or a repo.

```python
from rulemerge.reader import llm_reader
rm = RuleMerge(reader=llm_reader())                      # or llm_reader(model=..., base_url=..., api_key=...)
rm.add_rule("Cap it at 12% for the big companies", by="u_101")
```

## Four files

Everything is plain JSON. The library knows nothing about discounts or hiring; the files do.

| File | Holds | Grows with |
|---|---|---|
| `vocabulary.json` | The words rules may use: facts, actions, definitions | `add_fact`, `add_action`, `define` |
| `people.json` | People by id, and which role owns which word | `add_person`, `remove_person` |
| `rules.json` | Every rule, live or waiting | `add_rule`, `resolve`, `retire_rule` |
| `decisions.json` | Every answer given, and why | `check`, and every change |

By default they're read from the current directory (the `example/` folder here). To use other names, rename the files first, then pass the new names:

```python
from rulemerge import RuleMerge

rm = RuleMerge(rules="sales-rules.json", decisions="logs/decisions.json")   # after renaming rules.json and decisions.json to these
```

If none of the four files exist yet, they start empty, and the first check or change creates all four. If some exist and a file you named doesn't, or `rules.json` goes missing after the setup has been used, rulemerge stops with an error. A lost rules file is never read as "no rules".

Ids are yours: use your own for people and cases. Rule ids are generated, or pass `id=`.

## What you can count on

- **It searches the situations your vocabulary allows**, not just the ones you've seen. [Z3](https://github.com/Z3Prover/z3), a logic solver, looks for any case where no action satisfies all the rules, including three-way clashes where every pair is fine, and gives an example when it finds one.
- **A search that can't finish is never a yes.** Z3 gets 5 seconds for each question, and a search stops after 5,000 rounds. If either limit is hit, a check answers `unknown`, and a change (a new rule, a retirement, a new meaning) answers `review` and does not take effect.
- **Same rules, same answer.** No model takes part in a check.
- **Only owners decide.** A rule about discounts goes live only when whoever owns discounts approves it. Text in a message can't approve anything; approvals come from the people you pass in. When people are added or removed, open questions are asked of whoever holds the role now.
- **Missing facts are never a yes.** You get `unknown` and the list of what's missing.
- **Changes are checked for clashes.** A new rule, a retired rule and a new meaning for a word are each checked against the live rules. If one would leave rules that can't all be followed, the owner settles it first and the old state stays in force until then. With several clashes, no answer takes effect until all are settled, and `reject` drops the ones already given. For a new meaning, the people whose rules it touches also see which past decisions would change.

The tests compare the solver with trying every possibility by hand on 300 random rule sets.

## Limits

- It checks things you can state exactly. "Be warm" is out of scope.
- It trusts the ids you pass in. Take them from your own login.
- Adding and removing people is not checked against anyone. Whoever can call `add_person` can give themselves any role, so keep it away from your users and your agent.
- Numbers are whole numbers only, so there are no decimals yet. Store cents or tenths instead: `1999` for $19.99, `5` for 0.5 mg.
- No time or running totals yet: "ask Dana after two days" or "at most $5k a month" can't be written as rules. Pass a total in as a fact.
- **One process only.** The four files are plain JSON. Two writers at once can crash or lose a change, and nothing locks them. Several writers need a database.
- **Hand-edited clashes load without a warning.** The files are checked for shape when they load, not for clashes. If you write two clashing live rules into `rules.json` yourself, it loads, and every check that touches them answers `block`. Change rules through rulemerge, not by editing the file.
- **A large `decisions.json` slows changes down.** Adding a rule, retiring one or changing a meaning re-runs the past checks it could touch, twice, to show which answers changed. A past check is left out only when the rule certainly cannot apply to it. A rule that matches few past checks is quick: with 100 live rules and 6,000 past checks, 9 seconds. A rule that applies to all of them is slow: with 10 live rules it took 3 seconds at 100 past checks, 29 at 1,000 and 173 at 6,000. More live rules make it slower still (see `DESIGN.md`). `check` itself stays fast: 0.01 seconds with 10 live rules and 1 second with 1,000.

## Example data

The `example/` folder holds the four files after two rules and one settled conflict. From a clone of this repo:

```bash
cd example
rulemerge list
```

```text
live      rule_c8aa51  u_101  Large companies never get more than 15% off
live      rule_821c29  u_102  Give 20% to anyone who asks to cancel
```

```bash
rulemerge check discount_percent=20 --facts seats=700 asked_to_cancel=yes --ref cus_ember
```

```text
  BLOCK     dec_f69bfe  rule_c8aa51 says "Large companies never get more than 15% off".
```

Values are read by their type in `vocabulary.json`: whole numbers, `yes` or `no`, or the text itself. Any file can have another name:

```bash
cp rules.json team-rules.json
rulemerge --rules team-rules.json list
```

```text
live      rule_c8aa51  u_101  Large companies never get more than 15% off
live      rule_821c29  u_102  Give 20% to anyone who asks to cancel
```

`--json` goes before the command and prints what the library returns: `rulemerge --json check discount_percent=20 --facts seats=700`.

## License

MIT. See [LICENSE](LICENSE).
