# desk-agent

A coding agent that keeps the strong model's context small, so long work on a project costs less.

You give it a task. It does the work without loading your project into your chat, tells you which
files it changed, and can undo them.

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

## Does it save anything?

On 17 stages of growing three programs, with Opus and Haiku, the newest version cost **about 35%
less** than plain Claude Code on Opus (at API prices) and passed slightly fewer tests: 528 against
532 and 533 of 566. That is one run. Earlier versions ranged from about the same price to 18%
cheaper. The full numbers and their limits are in [RESULTS.md](RESULTS.md).

It is not cheaper at everything, and the chat you start it from costs something too.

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

New, and tested with stand-in models only.

```
python agent.py "add dark mode" --root path/to/project --parallel
python agent.py "fix the login bug" --root path/to/project --parallel
python agent.py --merge --root path/to/project --test "python -m unittest"
```

- A `--parallel` task works in its own copy of the project, under `~/.desk-agent/copies/`
  (`DESK_AGENT_COPIES` changes where). The project does not change until you merge.
- **`--merge`** puts finished tasks into the project, oldest first, or one with `--job ID`. Changes to
  different lines of a file are combined. If two changed the same or neighbouring lines, nothing of
  the later task is merged and it says which file. `--diff` shows a task before the merge, `--undo`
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
- It reads text source files up to 100 KB each.
- One task at a time in the project folder itself; more only with `--parallel`, which has not been
  run with real models.
- Only Windows has been used. The tests and the code are meant to work on macOS and Linux, but
  nobody has run them there.
- The steps of `/desk-agent` were followed by hand from a chat; typing the command itself has not
  been tried.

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
