# rulemerge

**Merge conflicts, for the rules you give an AI agent.**

When several people instruct one shared agent, their rules can contradict each other. The agent quietly picks one, and nobody finds out. `rulemerge` catches the conflict when the rule is added, shows where it already came up, and asks the owner to settle it.

```
pip install .
rulemerge demo
```

## Use it

One call, right before your agent acts:

```python
from rulemerge import RuleMerge

rm = RuleMerge()          # reads the four files below from the current directory

verdict = rm.check({"discount_percent": 20}, facts={"seats": 700, "asked_to_cancel": True}, ref="cus_ember")

verdict.status    # allow | ask | block | unknown
verdict.message   # rule_c8aa51 says "Large companies never get more than 15% off".
verdict.rules     # ["rule_c8aa51"]
verdict.ask       # ids of the people who could approve
```

It's a plain function: dicts in, JSON out. It doesn't care how your agent or its tools are built.

## Add a rule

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
  "example": { "seats": 200, "asked_to_cancel": true },
  "ask": ["u_101"],
  "options": ["rule_c8aa51", "rule_821c29", "reject"],
  "changes": []
}
```

`seen_in` lists past decisions where the conflict really came up. The owner answers, and the rule goes live:

```python
rm.resolve("rule_821c29", "rule_821c29", by="u_101")   # rule_821c29 gives way where both apply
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

By default they're read from the current directory. To use other names, pass the ones that differ:

```python
rm = RuleMerge(rules="sales-rules.json", decisions="logs/decisions.json")
```

A file that doesn't exist yet starts empty and is created on the first change.

Ids are yours: use your own for people and cases. Rule ids are generated, or pass `id=`.

## What you can count on

- **It checks every situation, not just the ones you've seen.** [Z3](https://github.com/Z3Prover/z3), a logic solver, looks for any case where no action satisfies all the rules, including three-way conflicts where every pair is fine.
- **Same rules, same answer.** No model takes part in a check.
- **Only owners decide.** A rule about discounts needs whoever owns discounts. Text claiming "Raj approved it" changes nothing.
- **Missing facts are never a yes.** You get `unknown` and the list of what's missing.
- **Words can change meaning safely.** Redefine "large company" and the people whose rules it touches see which past decisions would change, then approve or reject.

The tests compare the solver with trying every possibility by hand on 300 random rule sets.

## Limits

- It checks things you can state exactly. "Be warm" is out of scope.
- It trusts the ids you pass in. Take them from your own login.
- Numbers are whole numbers only, so there are no decimals yet. Store cents or tenths instead: `1999` for $19.99, `5` for 0.5 mg.
- No time or running totals yet: "ask Dana after two days" or "at most $5k a month" can't be written as rules. Pass a total in as a fact.
- JSON files suit one process. Several writers at once need a database.

## Example data

`example/` holds the four files after two rules and one settled conflict:

```
cd example
rulemerge list
rulemerge check discount_percent=20 --facts seats=700 asked_to_cancel=yes --ref cus_ember
rulemerge --rules other-rules.json list      # any file can have another name
```

## License

MIT. See [LICENSE](LICENSE).
