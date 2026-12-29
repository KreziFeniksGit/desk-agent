---
name: desk-agent
description: Hand a coding task to the desk agent (Opus with a small context, Haiku doing the reading) instead of doing it in this chat.
disable-model-invocation: true
---

Give this task to the desk agent. Don't read through the project yourself first: not paying
for that is the reason to use it.

Task: $ARGUMENTS

1. Find the command that runs the project's tests (README, package.json, a tests folder). Unless the
   user already named it, show them the exact command and ask if the agent may run it on its own.
   It will run without asking again, on code the agent has just changed. If there are no tests or
   they say no, leave out `--test` below.

2. From the project folder, run it in the background (it can take over 10 minutes):

       python "${CLAUDE_SKILL_DIR}/agent.py" "THE TASK" --root . --test "THE TEST COMMAND"

   Use the user's words. The agent sees nothing of this chat, so add any fact from it that the
   files don't hold. Quote the task so the shell expands nothing inside it. If the task corrects or
   builds on the agent's last one ("no, make it blue"), add `--follow`: it then sees that task and
   what it changed.

3. The agent changes files directly and prints where it saved the originals. Started this way it can
   run only the `--test` command. If its last line for that command under "What was actually done"
   says "exit code 0" and no EDIT or CREATE comes after it, the tests passed: don't run them again.
   Otherwise run them yourself.

4. If a test fails, fix a small thing yourself. Otherwise run the agent again with the failing
   output in the task.

5. Tell the user what they got, in words someone who does not program can follow: what now works
   differently and how to see it for themselves. Then give the "Files changed" lines, what you
   tested, and the cost line it printed. The program's "What was actually done" list is the record if the two disagree. Mention
   once that they can ask to see every line or to undo it.

If it says a program is missing or not signed in, or that an API key is missing, tell the user how
to fix that, in its words, and wait. Don't do the task yourself instead.

While it works and after it, always from the project folder. `AGENT` stands for
`python "${CLAUDE_SKILL_DIR}/agent.py"`:

- **It asks or shows a plan** ("A QUESTION FOR YOU", "THE PLAN, WAITING FOR YOUR OK"): show that to
  the user word for word and wait. Never answer it yourself. Then run, in the background:
  `AGENT --answer "THEIR WORDS" --root . --test "..."`. It goes on from where it was.
- **The user adds or changes something while it works**: `AGENT --tell "THEIR WORDS" --root .`
  It reads that before its next step. If it says nobody would read it, the job has ended: give it
  as a new task.
- **The user wants it to stop**: `AGENT --stop --root .`, not killing it. It ends after the step it is
  in, and `--answer "go on"` continues it.
- **A second task while it works**: a plain one is refused. Ask the user: wait, or run it next to the
  first? Next to it: the command of step 2 with `--parallel` added. It works in its own copy of the
  project, and nothing of it is in the project until it is merged. Several may run this way.
  With more than one working, `--tell` and `--stop` need `--job ID`, and so do `--answer` for any
  parallel task (the program prints the id).
- **A parallel task has finished**: say its changes are not in the project yet, and merge when the user
  wants them and no plain task is working: `AGENT --merge --root . --test "THE TEST COMMAND"`. It runs
  the tests after merging. If it says the same lines were changed, nothing of that task was merged:
  `AGENT --discard --job ID --root .` and give the task again, if the user agrees.
- **It was killed** (status "cut off"): `--answer "go on"` continues it, or `--undo` puts its files back.
- **How is it going**: `AGENT --status --root .`, and say it in a sentence. After the end it
  shows the report again, and the ids of older jobs.
- **Show me the changes**: `AGENT --diff --root .`
- **Undo, put it back**: `AGENT --undo --root .` It undoes the last job. If it warns that files were
  changed since, show the user that and add `--force` only if they say so.
- **"Always", "never", "from now on"**: `AGENT --rule "THE RULE" --root .` Every later task sees it.
  Folders and files to leave alone go in as `never touch: PATH, PATH`, which code enforces for its edits.
- **The user wants to see a plan first**: add `--plan` to the task.
