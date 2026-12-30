# What has been measured

All of it with Claude Opus 5.6 (thinker, medium effort) and Claude Haiku 5.5 (searcher) through
Claude Code, on Windows, in December 2026. Prices are what Claude Code reports, at API prices.
These are small samples: apart from the first table, most numbers are one run.

**Which cache price.** All runs were on a claude.ai subscription, where plain Claude Code keeps its
cache for one hour. With an API key it
[keeps it for five minutes](https://code.claude.com/docs/en/prompt-caching), and storing text is then
cheaper: $5 instead of $8 per million tokens on Opus 5.6
([prices](https://platform.claude.com/docs/en/about-claude/pricing)). Plain's figures below are at the
one-hour price unless they say otherwise. The five-minute figures come from the token counts of the
same runs, not from new runs. desk-agent stores nothing in the cache, so its figures do not change.

## Commit0: six public libraries, three runs each

[Commit0](https://github.com/commit-0/commit0) takes real Python libraries, empties the bodies of
their functions and asks for them to be written again. The library's own tests say how well it went.
Each side got a fresh copy of the `commit0_combined` branch without its git history, so without the
original code, and the same prompt:

> This is the Python library NAME. The bodies of many of its functions have been removed (they are
> `pass` or empty). Implement them so that the library works as its documentation and tests describe.
> Do not change the tests or the test settings. Run the tests with: `python -m pytest TESTS -q -o
> addopts= -p no:cacheprovider` . Do not install packages.

Scored: how many of the tests that the original library passes here also pass with the written code,
with the original tests put back. Plain Claude Code ran as `claude -p --safe-mode` on Opus 5.6, medium
effort, with Read, Edit, Write, Grep, Glob and Bash; only Python commands were allowed for both sides.

| library (commit) | desk-agent, three runs | plain Claude Code, three runs | tests passed, every run |
|---|---|---|---|
| `cachetools` (a0a7e2b) | $0.19, $0.20, $0.26 | $0.61, $0.50, $0.53 | 215 of 215 |
| `deprecated` (b7e2114) | $0.34, $0.24, $0.26 | $0.37, $0.43, $0.36 | 169 of 176 |
| `simpy` (2549671) | $0.71, $0.84, $0.69 | $1.10, $0.87, $1.26 | 137 of 137 |
| `tinydb` (ed761a7) | $0.58, $0.63, $0.61 | $1.10, $0.99, $1.31 | 201 of 201 |
| `voluptuous` (d98e0a0) | $0.93, $0.79, $0.77 | $1.81, $1.74, $1.72 | 148 of 148 |
| `wcwidth` (0d00541) | $0.49, $0.27, $0.39 | $0.61, $0.67, $0.54 | 38 of 38 |
| **all six, per run** | **$3.24, $2.96, $2.99** | **$5.61, $5.20, $5.73** | **908 of 915** |

The same runs at the five-minute price, means of three:

| library | desk-agent | plain, one hour | plain, five minutes | times cheaper |
|---|---:|---:|---:|---:|
| `cachetools` | $0.22 | $0.55 | $0.40 | 1.9 |
| `deprecated` | $0.28 | $0.39 | $0.28 | 1.0 |
| `simpy` | $0.75 | $1.08 | $0.85 | 1.1 |
| `tinydb` | $0.61 | $1.13 | $0.90 | 1.5 |
| `voluptuous` | $0.83 | $1.76 | $1.42 | 1.7 |
| `wcwidth` | $0.38 | $0.61 | $0.46 | 1.2 |
| **all six** | $3.06 | $5.51 | $4.32 | 1.4 |

- Both sides passed exactly the same number of tests on every library in every run. The seven
  `deprecated` tests that both miss pass with the original code.
- desk-agent was slower: 51 minutes for its eighteen runs against 39.
- Plain Claude Code had 1 to 6 commands per run refused by the permission rules, desk-agent at most
  one. That probably cost the plain side something.
- These are popular libraries, so both models have very likely seen the original code in training.
  This measures the cost of writing it again, not of solving something new.
- One test of `simpy` that fails at random is left out of the score.
- The six were chosen before the first run, all are shown, and the agent's code was not changed for
  them.

## Long work: 17 stages, three programs

Three problems from [SlopCodeBench](https://github.com/gabeorlanski/scb-problems) (`xjq`,
`cfgpipe`, `textdrop`). Each is built in stages; every stage adds requirements to the program from
the stages before. After each stage the tests of all stages so far are run. Neither side sees them.

Plain is Claude Code with Opus, one chat resumed from stage to stage. The agent is `agent.py` with
`--session`. We ran them with our own script on our own machine, so **these numbers cannot be
compared with the SlopCodeBench leaderboard**.

| run | agent | plain | final tests: agent / plain (of 566) | minutes: agent / plain |
|---|---|---|---|---|
| 1, earlier version | $6.39 | $7.78 | 537 / 532 | 31 / 36 |
| 2, earlier version | $7.79 | $7.72 | 533 / 533 | 38 / 36 |
| 4, newest version | $5.03 | (not rerun) | 528 / - | 27 / - |

(Run 3 is left out: a fault in our script stopped the agent from running its checks.)

So the newest agent cost about 35% less than the plain runs recorded before it, and passed 4 to 5
fewer final tests. Counting the tests after every stage: 1,730 of 1,846 against 1,739 and 1,740.

At the five-minute price the two plain runs would be about $6.80 and $6.73. The newest agent is then
about 25% cheaper, and runs 1 and 2 go from 6% cheaper to 16% dearer.

**What this does not show.** The newest version was run once, and against plain runs made earlier,
not side by side. The agent was also improved while we were looking at these three problems, so
they flatter it.

### Is it only the long chat that is expensive?

We also ran plain with a new chat for every stage, on 13 of the stages:

| | price | tests after every stage (of 1,305) |
|---|---|---|
| plain, new chat each stage | $7.35 | 1,228 |
| plain, one chat (two runs) | $5.87, $5.93 | 1,215 |
| agent | $3.74 | 1,209 |

Starting fresh was not cheaper: each new chat has to read the project again.

### Pauses

The runs above were back to back, so plain's chat stayed in the service's cache. With more than an
hour between stages the history has to be paid for again. We have not measured a whole run that
way; one resume after the cache had expired rewrote 109,382 tokens ($0.88).

With an API key that happens after five minutes instead of an hour. The five-minute figures in this
file count no such pause, so a user who stops to read or think would pay plain more than they show.

## Single tasks

| task | agent | plain | note |
|---|---|---|---|
| a small feature with tests | $0.10 | $0.20 | both passed all tests |
| four small planted bugs in a 297-file project | $0.05, $0.08, $0.13, $0.40 | $0.26, $0.50, $0.43, $0.58 | both passed all 5 checks of each |
| two new features in the same project | $0.82 to $1.19 (six runs) | $2.06, $2.46 (two runs) | side by side once at $0.83 and $2.46, both 32 of 32 |

The limits of these:

- The agent was fixed using the two-feature task: before that it ran out of its cost limit on it. So
  that task is not an independent test. In the first run made after the fix, both passed the same
  behaviour checks and the agent missed one document.
- A later prompt change made the four small bugs cheaper still ($0.27 in total, mean of three runs),
  but it was chosen by looking at two of them, so the table has the figures from before it.
- The 297-file project is private.
- Plain Claude Code had a few commands refused by the test's permission rules (1 to 6 a task), which
  may have added turns.
- At the five-minute price, plain's $0.20 in the first task would be $0.15 and the $2.06 run would be
  $1.62. Its other figures in this table were not worked out again.

### The four small bugs again, before and after the unreleased changes

The version before the changes and the one after them ran side by side on fresh copies. Three rounds
were planned; the cost limit stopped them after 11 runs before and 10 after. All 21 passed all 5
checks. In the 10 pairs where both ran:

| bug | pairs | before | after |
|---|---|---|---|
| 1 | 3 | $0.21 | $0.23 |
| 2 | 3 | $0.34 | $0.32 |
| 3 | 2 | $0.30 | $0.18 |
| 4 | 2 | $0.32 | $0.59 |
| all | 10 | $1.17 | $1.32 |

So the changes did not make these tasks cheaper: 13% dearer in total, and with so few runs that can
be chance. The extra cost is all in bug 4. There Haiku's first search came back empty in both runs
after the changes, so Opus read whole files. Repeating only that search for two of the bugs, 10 times
with each version, gave one empty answer for each bug with each version. So it was not new. In 3 of
those 4 Haiku had named the right lines but left the folder out of the path, and the program threw
them away. That is fixed now: the same 3 answers give their lines. The four tasks were not run again
with that fix, so its effect on cost is not measured.

### The task's own words in messages

One sentence was added to the thinker's instructions: error messages, output and names use the words
of the task. We wrote three small tasks for it (a rota, an account book, a package list), each with
five kinds of error that the task names, and fixed the expected words before running anything. Two
runs of each, before and after:

| | before | after |
|---|---|---|
| errors called what the task calls them | 13 of 30 | 30 of 30 |
| right result or refusal | 36 of 36 | 36 of 36 |
| price of the six runs | $0.40 | $0.41 |

**It did not help on the long task that gave us the idea.** We ran `cfgpipe` (six stages) once with
each version. All stages together, of 752 tests: 682 with the last release, 674 with the unreleased
changes, 680 with this sentence as well. Prices: $1.62, $1.54, $1.55. One run each cannot separate
these numbers. Several of its tests look for a word that the task uses only at a later stage, when
the message already exists.

## Questions instead of changes

On 15 linked questions about a project (`loop.py --strict --session`, the same idea without
editing): 15 correct for $0.81, against 15 correct for $1.15 from plain Opus in one chat and 14
correct for $0.03 from plain Haiku. We had set the bar at 70% of plain Opus's price before the run;
it came in at 70.1%. At the five-minute price plain Opus would be about $0.88, which puts the agent at
about 92% of it.

## Not measured

Other models, other services, macOS and Linux, large codebases, languages other than Python to any
serious extent. [bench/](bench/README.md) is there to change that. It is the public version of the
script behind the first table, not the identical one, and it has only been run with stand-in
models.
