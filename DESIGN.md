# Design

## How it works

Four JSON files hold everything: `vocabulary.json` (the words rules may use), `people.json`, `rules.json`, `decisions.json`.
Example: Raj (finance) says "large companies get at most 15% off". The rule is `when seats >= 200, then discount_percent <= 15`.
Priya (sales) says "give 20% to anyone who asks to cancel". Z3, a logic solver, finds a case that breaks both
(700 seats, asked to cancel), so the second rule does not go live. The owner of `discount_percent` is asked which rule gives way.
Later `check({"discount_percent": 20}, {"seats": 700, "asked_to_cancel": True})` answers `block` and names the rule.
Every answer and change is appended to `decisions.json`. No model takes part in a check.

## Why it is built this way

| Decision | Chosen, instead of | Cost | Change our mind when |
|---|---|---|---|
| Z3 finds clashes (`logic.py`) | Comparing rules pairwise | Heavier dependency; slow at many rules | Three-way clashes stop mattering (they are why Z3 is here) |
| Four plain JSON files | A database | One process only; whole file rewritten on every save (`core.py:395`) | Two writers are needed, or `decisions.json` is too big to rewrite |
| Every call reloads the files (`core.py:62`) | Keeping state in memory | Extra read and validation per call | Reads are measured as the slow part (not measured) |
| A change replays every past check (`core.py:350`) | Not telling owners what their change alters | The slowdown below | The log passes about 1,000 past checks |
| Numbers are whole numbers | Decimals | Store cents or tenths | Someone needs decimals (CLAUDE.md section 10) |
| The model only drafts (`reader.py`) | Letting a model approve | Needs a person for every rule | Never (a promise in CLAUDE.md) |
| Reader uses `urllib`, no SDK | An SDK per provider | Own retry and error code | Providers stop agreeing on `/chat/completions` |
| Z3 limit 5 s, search limit 5,000 rounds | No limit | Hard cases answer `unknown` or `review` | Real use hits them. Reason for these two numbers: unknown |

## What it can handle

Machine: Intel i5-13500H, Linux 6.8, Python 3.10.12, one process. Date: 2026-12-27. Command: `bench.py RULES PAST` (a
script in the session scratchpad, not in the repo). Rules never clash, all on one action, and every past check is a different
case, which is the worst case for the log (repeats of one case count once). Seconds.

| Live rules | Past checks | `check` | `add_rule` |
|---|---|---|---|
| 10 | 0 | 0.012 | 0.03 |
| 100 | 0 | 0.094 | 0.21 |
| 500 | 0 | 0.465 | 1.07 |
| 1000 | 0 | 0.971 | 2.19 |
| 10 | 100 | 0.011 | 1.94 |
| 100 | 100 | 0.094 | 18.89 |
| 1000 | 100 | 1.011 | 203.84 |
| 10 | 1000 | 0.011 | 20.23 |
| 100 | 1000 | 0.095 | 197.93 |
| 10 | 6000 | 0.011 | 128.78 |
| 500 | 100, 1000, 6000 | not measured | not measured |
| 1000 | 1000, 6000 | not measured | not measured |
| 100 | 6000 | not measured | not measured |

`check` does not depend on the log. `add_rule` grows with rules times past checks.
Tests, Python versions other than 3.10, large vocabularies and parallel writers: not measured.

## Why the log makes changes slow

`add_rule`, `retire_rule` and `define` tell the owner which past answers would change. To do that they run every past check
twice, before and after the change (`core.py:257`, `core.py:353`). One run is a full `check` (about 1 ms per live rule), so a
change costs about 2 x past checks x live rules x 1 ms. The log only grows, so changes only get slower.

**Simplest fix (not done):** replay only the past checks the changed rule applies to, judging that one rule instead of
all live rules. Cost drops to about past checks x 1 ms. It must keep the exact answers, so it needs a test that compares it
with the full replay. Cutting the log to the latest N checks is simpler still, but then "what would change" is incomplete.

## Limits

| Limit | What happens | Safe? |
|---|---|---|
| Z3 takes over 5 s, or search passes 5,000 rounds | `check` says `unknown`; a change says `review` and does not take effect | Yes |
| Two writers at once | Shared `.tmp` name (`core.py:396`), no lock: a crash or a lost change | No. One process only |
| Clashing live rules written into `rules.json` by hand | Loads; every touched check answers `block` | Yes for checks, but the promise "no clashes" is broken |
| Decimals, time, running totals | Cannot be written as rules | Not applicable |
| Reader against a live model | Never run (no valid key) | Unknown |

## What to improve next

1. Faster replay (above). Trigger: a change takes over 10 s. Fix: judge only the changed rule.
2. Check for clashes when the files load. Trigger: anyone edits `rules.json`. Fix: run `conflicts` in `validate.py`.
3. Run `tests/live_check.py` with a real key. Trigger: before the company demo.
4. A lock file or one `.tmp` name per process. Trigger: a second writer.
5. `--json` position, and the setters returning results (CLAUDE.md section 11).
