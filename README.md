# desk-agent

A coding agent that keeps the strong model's context small, so long work on a project costs less.

You give it a task. It does the work without loading your project into your chat, tells you which
files it changed, and can undo them.

**On six public libraries it passed the same tests as plain Claude Code. It cost 1.8 times less when
Claude Code is used with a claude.ai subscription, and about 1.4 times less when it is used with an
API key, both counted at API prices. It was often slower.**
[Benchmark results and their limits](#benchmark-results).

**Status: early.** Built for and measured in **Claude Code** with Claude Opus and Claude Haiku.
Connections to Codex, opencode, API keys and local models are there but **have never talked to the
real service**. [Test reports are very welcome.](CONTRIBUTING.md)

## How it works

It uses two models, and you choose both:

- the **thinker**, a strong model, decides what to do and writes the code;
- the **searcher**, a cheap model, finds things in the project for the thinker.

The thinker never reads the whole project. Each of its steps is a fresh call that sees only the
task, its own notepad, a list of what was done, the lines of code it asked for (its "desk", of a
fixed size) and the result of its last actions. It writes down what it needs to remember; the
searcher finds the rest. Ordinary code, not a model, copies lines from your files and applies the
edits.

## Benchmark results

Claude Opus + Claude Haiku against plain Claude Code on Opus, in US dollars at API prices.

**What plain Claude Code costs depends on how you sign in.** On a claude.ai subscription it keeps its
cache for one hour; with an API key, for five minutes, which is
[cheaper to store](https://code.claude.com/docs/en/prompt-caching). desk-agent stores nothing in the
cache, so its price is the same either way. All our runs were on a subscription. The API key figures
are those same runs with the price worked out again, not new runs.

On [Commit0](https://github.com/commit-0/commit0), where six public libraries have their function
bodies removed and both sides write them again, three runs each:

| library | desk-agent | plain, subscription | plain, API key | times cheaper | tests passed, both sides |
|---|---:|---:|---:|---:|---|
| `cachetools` | **$0.22** | $0.55 | $0.40 | 2.5 / 1.9 | 215 of 215 |
| `voluptuous` | **$0.83** | $1.76 | $1.42 | 2.1 / 1.7 | 148 of 148 |
| `tinydb` | **$0.61** | $1.13 | $0.90 | 1.9 / 1.5 | 201 of 201 |
| `wcwidth` | **$0.38** | $0.61 | $0.46 | 1.6 / 1.2 | 38 of 38 |
| `simpy` | **$0.75** | $1.08 | $0.85 | 1.4 / 1.1 | 137 of 137 |
| `deprecated` | **$0.28** | $0.39 | $0.28 | 1.4 / 1.0 | 169 of 176 |
| **all six** | **$3.06** | $5.51 | $4.32 | 1.8 / 1.4 | 908 of 915 |

Costs are the mean of three runs. desk-agent took about 30% longer. Both models have very likely seen
these popular libraries in training. [The setup and every run](RESULTS.md).

Our own tasks:

| task | desk-agent | plain Claude Code | times cheaper | how well |
|---|---:|---:|---:|---|
| a small feature with tests | **$0.10** | $0.20 | 2.0 | both passed all tests |
| four small bugs in a 297-file project, total | **$0.66** | $1.76 | 2.7 | both passed every check |
| two new features in the same project | **$0.83** | $2.46 | 3.0 | both passed 32 of 32 checks |
| 17 stages of growing three programs | **$5.03** | $7.72 to $7.78 | 1.5 | 528 against 532 and 533 of 566 final tests |

The two-feature task was run more often: desk-agent cost $0.82 to $1.19 in six runs, plain Claude
Code $2.06 and $2.46 in two.

This table has plain Claude Code at subscription prices. With an API key the gaps are smaller: about
1.5 times on the small feature and 1.3 times on the 17 stages. The $2.06 two-feature run would be
$1.62. The $1.76 and $2.46 figures were not worked out again.

**Read these with care.** The samples are small, and most numbers in the second table are one run.
There the agent was also improved while we were looking at some of the tasks, which flatters it, and
it has changed since. The 297-file project is private, so those two rows cannot be rerun by others.
The last row compares against plain runs made earlier, and earlier versions of the agent ranged there
from 1% dearer to 18% cheaper (16% dearer to 6% cheaper with an API key). It is not cheaper at everything, and the chat you start it from costs
something too. Details are in [RESULTS.md](RESULTS.md).

## Start here

You need Python 3.10 or newer and, for the tested setup, the Claude Code command line tool. No
Python packages to install.

1. Sign in once from a terminal: type `claude`, then `/login`. **The desktop app's sign-in is not
   enough**, because a program started from a chat cannot use it.
2. In this folder, run `python install.py`. It asks where you will use it and which two models, then
   says what is missing, if anything.
3. In your project, type:
   `/desk-agent the total at the bottom of the report is wrong, find out why and fix it`
4. It may ask you a question first. Afterwards you can say "show me the changes" or "undo it".

There is also `/desk-chat`: type it once in a chat set to Haiku, and that chat hands every job to
the agent.

To remove it: `python install.py --remove --harness claude` (or `codex`, `opencode`, `terminal`).

### From a terminal

```
python agent.py "task" --root path/to/project
python agent.py "task" --root path/to/project --test "python -m unittest"
python agent.py --root path/to/project --diff
python agent.py --root path/to/project --undo
```

`--session NAME` carries what it wrote down to the next task, `--max-cost` sets a limit in dollars,
`--plan` makes it show a plan first. `python agent.py --help` lists the rest.

### Several tasks at once

New. Tried with real models on a toy project only: two pairs of tasks, one pair adding to the same
file, merged and passed the tests.

```
python agent.py "add dark mode" --root path/to/project --parallel
python agent.py "fix the login bug" --root path/to/project --parallel
python agent.py --merge --root path/to/project --test "python -m unittest"
```

- A `--parallel` task works in its own copy of the project, under `~/.desk-agent/copies/`
  (`DESK_AGENT_COPIES` changes where). The project does not change until you merge.
- **`--merge`** puts finished tasks into the project, oldest first, or one with `--job ID`. Changes to
  different lines of a file are combined. If two changed the same or neighbouring lines, nothing of
  the later task is merged and it says which file. Where both only added lines at the same place,
  both are kept and it asks you to look at that file. `--diff` shows a task before the merge, `--undo`
  takes it back after, `--discard --job ID` throws it away unmerged.
- **Warnings:** a task is told when a file it is looking at has been changed by another one, so it
  keeps its edits small. It is a note, not a lock: nobody waits and nobody is blocked.
- A merge that succeeds can still be wrong: one task renames a function, another adds a call to the old
  name. Give `--test` with `--merge`.
- The copy has no `.git`, no `node_modules`, virtual environments or build folders, and no linked
  folders, so tests that need them fail there. Other files are copied, `.env` too. A package installed
  in editable mode (`pip install -e`) still points at the project, not the copy. Changes made by
  commands stay in the copy. Projects over 20,000 files or 500 MB are not copied.
- It saves time, not money: each task costs what it costs alone.

## Before you run it

- **It changes your files without asking.** The originals of edited files are copied to
  `.quotegate/backup/` in your project first. Use git as well.
- **It is not a sandbox.** In a terminal, each command is shown and runs only if you type `y`. A
  command you allow runs as you, and may run code the agent has just written.
- **`--test "COMMAND"` runs that command without asking**, as often as the agent wants, on code it
  has just changed. Started from a chat, this is the only command it can run.
- **Parts of your files are sent to the services you choose.** Files named like secrets (`.env`,
  `*.key`, `*password*` and similar) are skipped; secrets written inside source files are not.
- It keeps its notes, job history and backups in `.quotegate/` inside your project. Add that folder
  to your `.gitignore`.
- There is no cost limit unless you give one. On a subscription it comes out of your usage limit.

## Choosing the models

Each model is written `SERVICE:MODEL`, using the model's name as that service spells it:

```
python install.py --harness codex --thinker codex:MODEL --searcher codex:MODEL
python install.py --harness opencode --thinker opencode:PROVIDER/MODEL --searcher ollama:MODEL
python install.py --harness terminal --thinker gemini:MODEL --searcher openrouter:MODEL
```

| SERVICE | What it uses | Tried for real |
| --- | --- | --- |
| `claude` | your Claude Code sign-in | yes |
| `codex` | your Codex sign-in | no |
| `opencode` | a model set up in opencode, written `provider/model` | no |
| `anthropic` | `ANTHROPIC_API_KEY` (needs `pip install anthropic`) | no |
| `openai` | `OPENAI_API_KEY` | no |
| `gemini` | `GEMINI_API_KEY` | no |
| `qwen` | `DASHSCOPE_API_KEY`; also give its address, `--thinker-url` | no |
| `deepseek` | `DEEPSEEK_API_KEY` | no |
| `openrouter` | `OPENROUTER_API_KEY` | no |
| `ollama`, `lmstudio` | a model on this computer, no key | no |
| `api` | any other OpenAI-compatible service: `--thinker-url`, and `--thinker-key-env NAME` if it needs a key | no |

The same options exist for the searcher (`--searcher-url` and so on). Keys stay in your environment
variables: the choice is saved in `models.json` beside the installed code, with the variable's name
only. It is never read from your project. To see the cost in dollars for a service that does not
report it, add `--thinker-price IN,OUT` and `--searcher-price IN,OUT` (per million tokens).

**For Codex**, a reasonable first pair, not yet tried: thinker `gpt-6.3-astra` (or `gpt-6.2-sol` if
your plan does not offer it), searcher `gpt-6-luna`. Model names change; check
[OpenAI's list](https://learn.chatgpt.com/docs/models). Codex adds its own instructions to every
call and can only be asked not to use tools, so it may cost more there.

A weaker thinker or searcher may do much worse, so try your pair on a small task first.

## Known limits

- Measured on small and medium Python programs and a few tasks in one project. Large codebases and
  other languages are not measured.
- It reads text source files up to 20 MB each. A file over 500 KB (usually data, a lock file or a
  bundle) gets few places in a search. Reading a big file the first time takes about a second per MB
  on a desktop PC; after an edit only the changed part is worked out again. Very long lines, as in
  minified code, do not fit in a search result.
- One task at a time in the project folder itself; more only with `--parallel`, which has had one
  small trial with real models.
- Only Windows has been used. The tests also run on macOS and Linux in GitHub Actions, but nobody has
  used the agent there.
- Typing `/desk-agent` has been tried once, from the Claude Code command line on a toy project, not
  in the desktop app.

## Also in here

`quotegate.py` answers questions about a project and only shows claims backed by an exact quote
from a file (`python quotegate.py ask "question" --root path`). `loop.py` answers questions with the
same small-context idea as the agent. Both use Claude.

## Help test it

[CONTRIBUTING.md](CONTRIBUTING.md) says what we would like to know. [bench/](bench/README.md) has a
benchmark that puts the agent next to plain Claude Code or plain Codex on the same tasks.

`python -m unittest discover` runs the tests. They use stand-in models and cost nothing.

## License

[MIT](LICENSE).
