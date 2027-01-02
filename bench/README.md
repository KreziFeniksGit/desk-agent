# Benchmark: the desk agent against a plain coding agent

Both sides build the same three programs stage by stage (17 stages in all), each in its own folder.
After every stage the tests of all stages so far run on a copy. Neither side sees the tests.

The run on real bug fixes has its own script: see
[SWE-bench Verified](#swe-bench-verified-real-bug-fixes) below.

## Read this first

- **This runs code written by a model, and tests downloaded from the internet, on your computer,
  with nobody watching.** The plain side may run `python`, the agent only Python and text piped into
  it, but Python can do anything you can. Use a spare computer, a virtual machine or a container if
  you can, with nothing on it you would miss.
- **It uses your plan or your money.** Start with one problem (`--only xjq`, 5 stages). In one of our
  runs with Claude that took about 10 minutes and, at API prices, $1.36 for the agent and $2.33 for
  plain. All 17
  stages took about half an hour and $5 to $8 per side.
- **The Codex side has never run against real Codex.** Expect to fix something on the first try,
  and please tell us what.

## Set up

Python 3.10 or newer. From the project folder:

```
python -m venv bench-env
```

Activate it (`bench-env\Scripts\activate` on Windows, `source bench-env/bin/activate` elsewhere),
then:

```
python -m pip install pytest httpx lxml pyyaml
python bench/benchmark.py fetch
```

`fetch` downloads the task texts and tests of the three problems from
[SlopCodeBench](https://github.com/gabeorlanski/scb-problems) (Apache-2.0) at a fixed commit, into
`bench/data/`. It leaves out the reference solutions.

## Claude Code

Sign in from a terminal (`claude`, then `/login`), then:

```
python bench/benchmark.py run --name claude --only xjq
```

## Codex

Install the Codex command line tool and run `codex login`, then:

```
python bench/benchmark.py run --name codex --only xjq --thinker codex:gpt-6.3-astra --searcher codex:gpt-6-luna
```

The plain side is the thinker's model unless you give `--plain`. If your plan does not offer
`gpt-6.3-astra`, use `gpt-6.2-sol`. Check the names on
[OpenAI's list](https://learn.chatgpt.com/docs/models).

Codex reports tokens, not a price. To get a price, add each model's rates per million tokens, taken
from the [pricing page](https://learn.chatgpt.com/codex/pricing), as input, cached input, output:

```
--price gpt-6.3-astra=IN,CACHED,OUT --price gpt-6-luna=IN,CACHED,OUT
```

(Rates in credits work too; read the `$` as credits.) You can add prices afterwards with `report`,
which calls no model:

```
python bench/benchmark.py report --name codex --price ...
```

We do not know whether Codex counts the tokens of a resumed thread per turn or from the start of the
thread. The report shows the plain side both ways. If you can tell which is right, please say.

## While it runs

- It prints one line per side per stage.
- If it stops (a usage limit, a network error), run the same command again; finished stages are
  kept.
- `--cap 3` starts no new stage once $3 is spent. It only counts calls with a known price.
- `--sides agent` runs the agent alone.
- The programs are built in your temp folder, under `desk-agent-bench/NAME`. If that folder is
  deleted halfway, start again under another `--name`.
- To run all 17 stages, leave out `--only`.

## Sending results

Send `bench/results/NAME.json`, the printed table, your operating system, and the version of Claude
Code or Codex (`claude --version`, `codex --version`). Look through the file first: it holds the end
of each side's reports, which may mention folders on your computer.

One run per setup is noisy. Two or three tell much more.

## SWE-bench Verified: real bug fixes

`swebench.py` is a cleaned copy of the script behind the SWE-bench figures in
[RESULTS.md](../RESULTS.md). It gives the desk agent and plain Claude Code the same bug reports from
six Python projects. A fix counts when the tests that came with the real one pass and the old tests
still do.

**Read this first.**

- It runs code written by a model, the code of the six projects and packages from PyPI on your
  computer, with nobody watching. Use a spare computer, a virtual machine or a container if you can.
- The list of tasks, which holds the real fixes, is in `bench/data/` while the models work. They work
  in your temp folder and are not told where it is, but nothing stops a program from reading it.
- It is expensive. Our run of both sides cost about $48 at API prices and 12 hours of work, less by
  the clock with `--parallel`. Start with `--limit 1`.
- We ran it on Windows, and 20 tasks on Linux. The macOS path is untested.

You need Python 3.12 or newer, `git`, Claude Code signed in, and `uv`
(`python -m pip install uv`). From the project folder:

```
python bench/swebench.py fetch
python bench/swebench.py setup --parallel 3
python bench/swebench.py run --name main --limit 1
python bench/swebench.py report --name main
```

- `fetch` downloads the task list from Hugging Face and clones the six projects (about 800 MB).
- `setup` calls no model. It builds an environment for each project version, which takes more disk
  space, and keeps the tasks where the real fix passes on your computer.
- `run` without `--limit` does all of them. Run the same command again to go on after a stop; finished
  tasks are kept. To stop, make a file `bench/results/swebench/stop`, and delete it before going on.
- `grade --name main` applies the saved fixes again and reruns the tests, calling no model.

Plain Sonnet, Sonnet in the thinker's place, and all three in one table:

```
python bench/swebench.py run --name sonnet --sides plain --plain claude-sonnet-5-6
python bench/swebench.py run --name sonnet-thinker --sides agent --thinker claude-sonnet-5-6
python bench/swebench.py report --name main,sonnet,sonnet-thinker
```

The `5-min` column is the price had the cache been kept for five minutes, as with an API key. The
script runs the agent that is in this folder; our figures came from the agent as it was at commit
`251f07f`.

Before you send results, look through `bench/results/swebench/`: reports and test logs name folders on
your computer.
