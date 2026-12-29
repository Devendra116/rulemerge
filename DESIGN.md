# Design

## How it works

Four JSON files hold everything: `vocabulary.json` (the words rules may use), `people.json`, `rules.json`, `decisions.json`.
Example: Raj (finance) says "large companies get at most 15% off". The rule is `when seats >= 200, then discount_percent <= 15`.
Priya (sales) says "give 20% to anyone who asks to cancel". Z3, a logic solver, finds a case where no action can follow both rules
(700 seats and asked to cancel: at most 15% and exactly 20% cannot both be true), so the second rule does not go live. The owner of `discount_percent` is asked which rule gives way.
Later `check({"discount_percent": 20}, {"seats": 700, "asked_to_cancel": True})` answers `block` and names the rule.
An answer to a clash is held on the waiting item (`settled`) and takes effect only when every clash is settled.
Every answer and change is appended to `decisions.json`. No model takes part in a check.

## Why it is built this way

| Decision | Chosen, instead of | Cost | Change our mind when |
|---|---|---|---|
| Z3 finds clashes (`logic.py`) | Comparing rules pairwise | Heavier dependency; slow at many rules | Three-way clashes stop mattering (they are why Z3 is here) |
| Four plain JSON files | A database | One process only; whole file rewritten on every save (`core.py:_save`) | Two writers are needed, or `decisions.json` is too big to rewrite |
| Every call reloads the files (`core.py:_reload`) | Keeping state in memory | Extra read and validation per call | Reads are measured as the slow part (not measured) |
| A change replays the past checks it can touch (`core.py:_touching`) | Replaying all of them, or telling owners nothing | Slow when a rule applies to many past checks | Most changes touch most of the log |
| Numbers are whole numbers | Decimals | Store cents or tenths | Someone needs decimals (CLAUDE.md section 10) |
| The model only drafts (`reader.py`) | Letting a model approve | Needs a person for every rule | Never (a promise in CLAUDE.md) |
| Reader uses `urllib`, no SDK | An SDK per provider | Own retry and error code | Providers stop agreeing on `/chat/completions` |
| Z3 limit 5 s, search limit 5,000 rounds | No limit | Hard cases answer `unknown` or `review` | Real use hits them. Reason for these two numbers: unknown |

## Readable code

The rules this code follows, so a stranger can read it:
one statement per line; no line over 100 characters; a function does one job in about 30 lines;
names say what they hold; no dense one-liners; each file opens by saying what it does, with the
main calls first; comments say why.

## What it can handle

Machine: Intel i5-13500H, Linux 6.8, Python 3.10.12, one process. Date: 2026-12-27. Command: `bench.py RULES PAST MODE` (a
script in the session scratchpad, not in the repo). Rules never clash and all use one action. Every past check is a different
case, which is the worst case for the log (repeats of one case count once). Seconds, one run each, so expect a few percent of noise.

`check` does not depend on the log: 0.012 with 10 live rules, 0.094 with 100, 0.465 with 500 and 0.97 to 1.3 with 1,000.
`add_rule` with no past checks: 0.03 (10 rules), 0.21 (100), 1.07 (500), 2.19 (1,000).

`add_rule` with past checks, by how many of them the new rule can apply to:

| Live rules | Past checks | Before (replay all) | Rule matches 10 past checks | Rule matches all | Rule needs a fact the checks lack |
|---|---|---|---|---|---|
| 10 | 100 | 1.94 | 0.38 | 2.80 | not measured |
| 100 | 100 | 18.89 | 2.52 | 25.57 | not measured |
| 1000 | 100 | 203.84 | 29.06 | not measured | not measured |
| 10 | 1000 | 20.23 | 1.47 | 28.83 | not measured |
| 100 | 1000 | 197.93 | 3.65 | not measured | 244.74 |
| 1000 | 1000 | not measured | 27.62 | not measured | not measured |
| 10 | 6000 | 128.78 | 7.35 | 172.65 | not measured |
| 100 | 6000 | not measured | 9.33 | not measured | not measured |
| 1000 | 6000 | not measured | 33.86 | not measured | not measured |

A missing fact might be anything, so every past check stays in and is replayed. I measured that only once (100 rules, 1,000 checks):
it took 244.74 seconds against 197.93 before, so slower, like the rule that matches all.
When a rule applies to everything, the new code is about 35% slower than before (2.80 against 1.94 seconds; 172.65 against
128.78), because it first asks the solver, once per past check, whether the rule can apply.
Tests, Python versions other than 3.10, large vocabularies and parallel writers: not measured.

## Why the log makes changes slow

`add_rule`, `retire_rule` and `define` tell the owner which past answers would change. To do that they run the past checks twice,
before and after the change (`core.py:_touching`, `_differences`). One run is a full `check` (about 1 ms per live rule). A past
check is left out only when the `when` of every changed rule certainly cannot hold for its facts, whatever the action or
approvals are. A missing fact, a solver timeout or any doubt keeps the check in. So the cost is about
2 x (past checks the rule can apply to) x live rules x 1 ms, plus one small solver question per past check.
Retiring a rule also counts the rules that gave way to it. Changing a meaning counts every live rule that uses the word,
under the old and the new meaning. The clash search for a new rule (`_seen`) skips a past check when one of the rules in the
clash cannot apply to it.

**Still slow:** a rule that applies to most of the log (a rule with no `when`, or a fact the checks do not carry) costs the same as
before, plus the overhead above. The next step would be to make each replayed check cheaper (judge only the rules about that
action), or to cap the log. Neither is done.

## Limits

| Limit | What happens | Safe? |
|---|---|---|
| Z3 takes over 5 s, or search passes 5,000 rounds | `check` says `unknown`; a change says `review` and does not take effect | Yes |
| Two writers at once | Shared `.tmp` name (`core.py:_save`), no lock: a crash or a lost change | No. One process only |
| Clashing live rules written into `rules.json` by hand | Loads; every touched check answers `block` | Yes for checks, but the promise "no clashes" is broken |
| Decimals, time, running totals | Cannot be written as rules | Not applicable |
| Reader against a live model | Never run (no valid key) | Unknown |

## What to improve next

1. Cheaper replay for rules that apply to most of the log (above). Trigger: a change takes over 10 s. Fix: judge only the rules about that action.
2. Check for clashes when the files load. Trigger: anyone edits `rules.json`. Fix: run `conflicts` in `validate.py`.
3. Run `tests/live_check.py` with a real key. Trigger: before the company demo.
4. A lock file or one `.tmp` name per process. Trigger: a second writer.
5. `--json` position, and the setters returning results (CLAUDE.md section 11).
