# What has been measured

All of it with Claude Opus 5.6 (thinker, medium effort) and Claude Haiku 5.5 (searcher) through
Claude Code, on Windows, in December 2026. Prices are what Claude Code reports, at API prices.
These are small samples: most numbers are one run.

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

## Single tasks

| task | agent | plain | note |
|---|---|---|---|
| a small feature with tests | $0.10 | $0.20 | both passed all tests |
| a bigger feature in a 297-file project | $0.82 | $2.06 | same behaviour checks passed; the agent missed one document. The agent had just been fixed using this very task |

## Questions instead of changes

On 15 linked questions about a project (`loop.py --strict --session`, the same idea without
editing): 15 correct for $0.81, against 15 correct for $1.15 from plain Opus in one chat and 14
correct for $0.03 from plain Haiku. We had set the bar at 70% of plain Opus's price before the run;
it came in at 70.1%.

## Not measured

Other models, other services, macOS and Linux, large codebases, languages other than Python to any
serious extent. [bench/](bench/README.md) is there to change that. It is the public version of the
script behind the first table, not the identical one, and it has only been run with stand-in
models.
