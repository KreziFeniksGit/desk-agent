"""people: what lets a person work with the agent. No model is called here.

Every task the agent does for a person is a Job, kept in .quotegate/runs/ID.json in the project: the
task, what was said since, which files were changed, and where the agent was, so it can go on after
a question or a stop. The originals of edited files are in .quotegate/backup/ID.

A job that runs next to others (--parallel) changes a copy of the project instead. Its record stays
in the project, and --merge brings its changes over.
"""
import difflib
import fnmatch
import hashlib
import json
import os
import re
import time
from pathlib import Path

import parallel
import quotegate as q

RULES_FILE = "desk-rules.md"
RULE_CHARS = 3000           # of the rules, what Opus sees at every step
GUIDES = ("CLAUDE.md", "AGENTS.md")  # what Claude Code and other agents read; the first one found
GUIDE_CHARS = 4000          # of that file, what Opus sees at every step
MAX_ASKS = 3                # questions per task
DIFF_CHARS = 5000           # of the last task's changes, what the next task of a session sees
NEVER = re.compile(r"^[\s>*-]*never\s+(?:touch|change|edit)\s*:\s*(.+)$", re.I | re.M)
ID = re.compile(r"\d{8}-\d{6}(?:-\d+)?")

TALK = """

A person works with you. WHAT WAS SAID SINCE, if it is there, comes after the task: what the user says in it counts like the task, and the newest wins.

Start every reply with this line, which the user sees while you work:
SAY: <what you do now and why, in plain words, at most 12>
"""
QUESTIONS = """
Instead of DONE you can end a reply with one of these. You stop there and go on when the user has answered:
ASK: <one question, with the choices and the one you would take>
PLAN: <what you will change, in at most 8 short lines, and anything you decided for the user>
ASK only when the task can mean things that need different work and nothing in it, the rules or the project settles which. Look first, and ask before you edit. Never ask about what you can look up or about small choices: take the likeliest and name it in DONE.
PLAN only for a big task: many files, or a change that is hard to take back. Nothing in the same reply is changed or run. When the user agrees, do it without another plan; when they want something else, do that; when they ask something, answer it in a new PLAN.
"""
NO_QUESTIONS = "\nNobody can answer questions in this run: take the likeliest meaning and name it in DONE.\n"
REPORT = """
Write the DONE report for the user: plain words, first what they get, and no word about steps, desk or notepad. After it, one line for each file you changed:
- <file>: <what changed in it and why, at most 15 words>
If the project has tests, a change in what the code does comes with a small test of it."""
PLAN_FIRST = "\n\nThe user wants a PLAN first for this task. Nothing is changed or run before they answer it."
APART = """

You work in your own copy of the project, next to other tasks. Only what you change with EDIT and CREATE is brought into the project later, not what a command changes. The copy has no git history{left}: do not use git, and do not treat what is missing as a fault of the project."""
OTHERS = ("OTHER TASKS ARE CHANGING THESE FILES. Their changes and yours are put together later, "
          "so change only the lines your task needs:")


def folder(root):
    return q.card_dir(Path(root).resolve()).parent


def inside(root, rel):
    """The path of a file named in a record, or None if it is not in the project."""
    path = (root / rel).resolve()
    return path if path.is_relative_to(root) and path != root else None


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def read_lines(path):
    if not path.is_file():
        return []
    return path.read_bytes().decode("utf-8-sig", errors="replace").replace("\r\n", "\n").splitlines()


def lock(path):
    """An open file that nobody else can lock, or None. The system lets go of it when the program
    ends, however it ends, so a killed run is never taken for a working one."""
    handle = path.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


# ---- rules -----------------------------------------------------------------------------------

def rules(root):
    """(the rules as Opus sees them, paths that must not be changed, whether the text was cut)"""
    path = Path(root).resolve() / RULES_FILE
    if not path.is_file():
        return "", [], False
    text = path.read_text(encoding="utf-8-sig", errors="replace").strip()
    never = [one.strip(" \t`'\"").rstrip(".").replace("\\", "/").removeprefix("./").strip("/").lower()
             for line in NEVER.findall(text) for one in line.split(",")]
    return text[:RULE_CHARS], [one for one in never if one], len(text) > RULE_CHARS


def guide(root):
    """The project's own instructions for agents, as Claude Code would follow them."""
    for name in GUIDES:
        path = Path(root).resolve() / name
        if path.is_file():
            text = path.read_text(encoding="utf-8-sig", errors="replace").strip()
            if len(text) > GUIDE_CHARS:
                text = text[:GUIDE_CHARS].rsplit("\n", 1)[0] + f"\n(cut here; SHOW: {name} has the rest)"
            if text:
                return f"\n\nThe project's {name}. Follow it where it fits the task; the user comes first:\n{text}"
    return ""


def add_rule(root, rule):
    rule = " ".join(rule.split())
    if not rule:
        return False, "The rule is empty."
    path = Path(root).resolve() / RULES_FILE
    old = path.read_bytes().decode("utf-8") if path.exists() else "# Rules for the desk agent\n\n"
    path.write_bytes((old + ("" if old.endswith("\n") else "\n") + f"- {rule}\n").encode("utf-8"))
    said = f"Added to {RULES_FILE}: {rule}"
    if rules(root)[2]:
        said += f"\nThe file is longer than {RULE_CHARS} characters, so the agent sees only the start."
    return True, said


def forbidden(rel, never):
    rel = rel.lower()
    return any(rel == one or rel.startswith(one + "/") or fnmatch.fnmatch(rel, one)
               or ("/" not in one and fnmatch.fnmatch(rel.rsplit("/", 1)[-1], one)) for one in never)


# ---- jobs ------------------------------------------------------------------------------------

class Job:
    """One task, from the first step to the end, also when it stops in between."""

    def __init__(self, root, data, questions=True, reader=None):
        self.home, self.data = Path(root).resolve(), data  # home: the project, where records are
        self.path = folder(self.home) / "runs" / f"{data['id']}.json"
        self.inbox = self.path.with_suffix(".inbox")
        self.backup = folder(self.home) / "backup" / data["id"]
        self.questions, self.reader = questions, reader  # reader(kind, text): the answer, or None
        self.rules, self.never, self.cut = rules(self.home)
        self.lock = None

    @property
    def root(self):
        """The files the job changes: the project, or its own copy of it."""
        return parallel.place(self.home, self.data["id"]) if self.data.get("copy") else self.home

    def hold(self):
        """Show that this program works on the job. False if another one does."""
        for wait in (0, 0.05, 0.2):  # somebody may just be looking whether it is held
            time.sleep(wait)
            self.lock = self.lock or lock(self.path.with_suffix(".lock"))
            if self.lock:
                return True
        return False

    def release(self):
        if self.lock:
            self.lock.close()
            self.lock = None
            try:
                self.path.with_suffix(".lock").unlink(missing_ok=True)
            except OSError:
                pass  # somebody is just looking at it

    def works(self):
        """Whether a program is working on it now."""
        if self.data["status"] != "running" or not self.path.with_suffix(".lock").exists():
            return False
        held = self.lock or lock(self.path.with_suffix(".lock"))
        if held and not self.lock:
            held.close()
            return False
        return True

    def standing(self):
        if self.data["undone"]:
            return "discarded" if self.data.get("discarded") else "undone"
        if self.data["status"] == "running" and not self.works():
            return "cut off"
        if self.data["status"] == "finished" and self.data.get("copy"):
            return "finished, not merged"
        return self.data["status"]

    @classmethod
    def new(cls, root, task, session=None, plan=False, follow=False, copy=False, **kw):
        stamp = base = time.strftime("%Y%m%d-%H%M%S")
        n = 1
        # the task this one may correct: the last of the session, or with follow the last of all
        before = pick(root, want=lambda data: follow or (session and data["session"] == session))
        (folder(root) / "runs").mkdir(parents=True, exist_ok=True)
        while True:  # tasks may be started at the same moment, so the name is taken by making the file
            record = folder(root) / "runs" / f"{stamp}.json"
            if not (folder(root) / "backup" / stamp).exists():
                try:
                    record.open("x").close()
                    break
                except FileExistsError:
                    pass
            n += 1
            stamp = f"{base}-{n}"
        left = []
        if copy:
            try:
                left = parallel.make(Path(root).resolve(), stamp)
            except BaseException:
                record.unlink(missing_ok=True)
                raise
        job = cls(root, {"id": stamp, "task": task, "session": session, "status": "running",
                         "before": before.data["id"] if before else None,
                         "plan": plan, "asks": 0, "talk": [], "edited": {}, "created": {},
                         "folders": [], "mixed": [], "progress": [], "read": 0, "cost": 0,
                         "report": "", "state": None, "undone": False,
                         **({"copy": True, "left": left} if copy else {})}, **kw)
        job.write()
        job.hold()
        return job

    def write(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        new = self.path.with_suffix(".new")  # a stop in the middle must not spoil the record
        new.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
        for wait in (0.05, 0.2, 0.5, None):  # Windows refuses while somebody reads it, as --status does
            try:
                new.replace(self.path)
                return
            except PermissionError:
                if wait is None:
                    raise
                time.sleep(wait)

    def look(self):
        """Before the agent changes anything: mark files that somebody else has changed, for undo."""
        for rel, was in {**self.data["edited"], **self.data["created"]}.items():
            if digest(self.root / rel) != was and rel not in self.data["mixed"]:
                self.data["mixed"].append(rel)

    def changed(self, files):
        """Right after the agent changed something: take in the files as they are now."""
        self.data["edited"] = {rel: digest(self.root / rel) for rel in files.edited}
        # a file that was edited, deleted by a command and made again has an original to go back to
        self.data["created"] = {rel: digest(self.root / rel) for rel in files.created
                                if rel not in files.edited}
        self.data["folders"] = files.folders
        self.write()

    def by_command(self, before, after):
        """A command has run: note the project files that changed meanwhile and are not the agent's own
        edits, which undo does not cover. Returns what to tell Opus."""
        names = sorted(rel for rel in {**before, **after} if before.get(rel) != after.get(rel))
        others = self.data.setdefault("others", [])
        others += [rel for rel in names if rel not in others]
        self.write()
        told = "\nProject files that changed while it ran: " + ", ".join(names[:20]) if names else ""
        if len(names) > 20:
            told += f" and {len(names) - 20} more"
        kept = [rel for rel in names if forbidden(rel, self.never)]
        if kept:
            told += "\nThe user said never to touch these. Tell them: " + ", ".join(kept[:20])
        return told

    def resume(self, text):
        """Go on with the user's answer. False if a program is already working on it."""
        if not self.hold():
            return False
        self.look()
        self.take()  # a stop that came too late for the last run must not stop this one
        self.answered(text)
        self.data["status"] = "running"
        self.write()
        return True

    def answered(self, text):
        self.data["talk"].append(["user", text])
        if self.data.pop("waiting", None) == "PLAN":
            self.data["plan"] = False

    def ask(self, kind, text):
        """The question is put. True if it was answered on the spot."""
        self.data["talk"].append(["your question" if kind == "ASK" else "your plan", text])
        self.data["asks"] += kind == "ASK"
        self.data["waiting"] = kind
        answer = self.reader(kind, text) if self.reader else None
        if answer:
            self.answered(answer)
        return bool(answer)

    def unread(self):
        """(what the user wrote since the last look, whether they said stop)"""
        lines = self.inbox.read_text(encoding="utf-8").splitlines() if self.inbox.exists() else []
        found = [json.loads(line) for line in lines[self.data["read"]:]]
        return [one["text"] for one in found if one.get("text")], any(one.get("stop") for one in found), \
            len(lines)

    def take(self):
        """Add new messages to what was said. Returns whether to stop."""
        texts, stop, self.data["read"] = self.unread()
        self.data["talk"] += [["user", text] for text in texts]
        return stop

    def talk(self):
        return "\n".join(f"{who.capitalize()}: {text}" for who, text in self.data["talk"])

    def user_said(self):
        return [text for who, text in self.data["talk"] if who == "user"]

    def say(self, text):
        self.data["progress"] = (self.data["progress"] + [text])[-40:]
        self.write()  # --status reads it while the agent works

    def system(self):
        text = TALK + (QUESTIONS if self.questions else NO_QUESTIONS) + REPORT
        if self.data.get("copy"):
            left = self.data.get("left", [])[:8]
            text += APART.format(left=f", and not the folders {', '.join(left)}" if left else "")
        if self.data["plan"] and self.questions:
            text += PLAN_FIRST
        return text + self.system_rules(said_apart=True)

    def system_rules(self, said_apart=False):
        """The project's instructions and the user's rules, which a subagent gets too."""
        text = guide(self.root)
        if self.data.get("copy") and not said_apart:
            text = "\n\nThe project folder is a copy without git history: do not use git." + text
        if self.rules:
            text += f"\n\nThe user's rules for this project. Keep them in everything you do:\n{self.rules}"
        return text


def jobs(root):
    """Every job of the project, newest first."""
    found = []
    for path in (folder(root) / "runs").glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if ID.fullmatch(path.stem) and data["id"] == path.stem:
                found.append(Job(root, data))
        except (ValueError, KeyError, TypeError):
            continue
    # -10 comes after -9, so the number behind the time is compared as a number
    return sorted(found, key=lambda job: (job.data["id"][:15], int(job.data["id"][16:] or 1)), reverse=True)


def pick(root, name=None, want=lambda data: True):
    return next((job for job in jobs(root) if (job.data["id"] == name if name else want(job.data))), None)


def working(root):
    """The jobs a program is working on now."""
    return [job for job in jobs(root) if job.works()]


def busy(root):
    """The job a program is working on in the project itself, or None."""
    return next((job for job in working(root) if not job.data.get("copy")), None)


def others(root, me, seen):
    """What to tell a job about the files in `seen` that other jobs are changing, or ""."""
    lines = {}
    for job in jobs(root):
        if job.data["id"] == me or job.data["undone"] or not (job.data.get("copy") or job.works()):
            continue
        for rel in sorted(set(job.data["edited"]) | set(job.data["created"])):
            if rel in seen:
                lines.setdefault(rel, []).append(" ".join(job.data["task"].split())[:60])
    if not lines:
        return ""
    quoted = '", "'  # not inside the f-string: a backslash there needs Python 3.12
    return "\n".join([OTHERS] + [f'- {rel}: for the task "{quoted.join(tasks)}"'
                                 for rel, tasks in sorted(lines.items())[:10]])


def merge_job(job):
    """(done, what to say) for one job that worked in its own copy."""
    home, data = job.home, job.data
    head = f"Job {data['id']}: {data['task'][:100]}"
    copy, never = job.root, rules(home)[1]
    if not copy.is_dir():
        return False, f"{head}\nIts copy is gone, so there is nothing to merge: {copy}"
    writes, both, stuck = {}, [], []
    # what the job started from, kept aside: a merge that was cut off and is run again must compare
    # with this, not with the originals for undo, which are replaced below
    start = job.backup.with_name(data["id"] + "-start")
    for rel in [*data["edited"], *data["created"]]:
        ours, theirs = inside(copy, rel), inside(home, rel)
        if not ours or not theirs or forbidden(rel, never):
            stuck.append(f"{rel} (your rules or its place do not allow it)")
        elif not ours.is_file():
            continue  # a command removed it again
        elif rel in data["created"]:
            if not theirs.exists():
                writes[rel] = ours.read_bytes()
            elif not theirs.is_file() or theirs.read_bytes() != ours.read_bytes():
                stuck.append(f"{rel} (the project got another file of that name)")
        elif not theirs.is_file() or not (job.backup / rel).is_file():
            stuck.append(f"{rel} (it, or its original, is gone)")
        else:
            base = start / rel if (start / rel).is_file() else job.backup / rel
            merged, added = parallel.merge_lines(base.read_bytes(), theirs.read_bytes(), ours.read_bytes())
            if merged is None:
                stuck.append(f"{rel} (the same lines were changed)")
            elif merged != theirs.read_bytes():
                writes[rel] = merged
                both += [rel] if added else []
    if stuck:
        return False, (f"{head}\nNothing of it was merged, because of: {'; '.join(stuck)}\n"
                       f"See it with --diff --job {data['id']}. Give the task again so that it starts from "
                       f"the project as it is now, and --discard --job {data['id']} this one.")
    new = [rel for rel in writes if not (home / rel).exists()]
    edited = [rel for rel in writes if rel not in new]
    folders = [one.relative_to(home).as_posix() for rel in new for one in (home / rel).parents
               if one.is_relative_to(home) and one != home and not one.exists()]
    before = {rel: (home / rel).read_bytes() for rel in edited}
    for rel in edited:
        if not (start / rel).is_file():
            (start / rel).parent.mkdir(parents=True, exist_ok=True)
            (start / rel).write_bytes((job.backup / rel).read_bytes())
    begun = []
    try:
        for rel, content in writes.items():
            (home / rel).parent.mkdir(parents=True, exist_ok=True)
            begun.append(rel)
            (home / rel).write_bytes(content)
    except OSError as error:  # all of a job or nothing of it
        for rel in begun:
            try:
                if rel in before:
                    (home / rel).write_bytes(before[rel])
                else:
                    (home / rel).unlink(missing_ok=True)
            except OSError:
                pass
        return False, f"{head}\nNothing of it was merged: {error}"
    for rel in edited:  # from now on the originals are what the project had before the merge, for undo
        (job.backup / rel).write_bytes(before[rel])
    others_changed = [rel for rel in data.get("others", [])
                      if rel not in data["edited"] and rel not in data["created"]]
    parallel.remove(copy)
    del data["copy"]
    data.update(edited={rel: digest(home / rel) for rel in edited},
                created={rel: digest(home / rel) for rel in new},
                folders=list(dict.fromkeys(folders)), mixed=[], others=[], merged=True)
    if data["status"] != "finished":
        data["status"] = "stopped"
    job.write()
    said = [head, ("Merged: " + ", ".join(writes)) if writes else "The project already had all of it."]
    if both:
        said.append(f"Both added lines at the same place, so look at: {', '.join(both)}")
    if others_changed:
        said.append(f"Changed by commands in the copy and not brought over: {', '.join(others_changed[:20])}")
    if writes:
        said.append(f"To see or to take back: --diff --job {data['id']}, --undo --job {data['id']}")
    return True, "\n".join(said)


def merge(root, name=None):
    """Bring the changes of finished parallel jobs into the project, oldest first; or of one job."""
    root = Path(root).resolve()
    now = busy(root)
    if now:
        return False, f"Merge when the agent has finished in the project itself: {now.data['task'][:100]}"
    apart = [job for job in jobs(root)[::-1] if job.data.get("copy") and not job.data["undone"]]
    if name:
        chosen = [job for job in apart if job.data["id"] == name]
        if not chosen:
            return False, "No job of that id has changes waiting in a copy."
        if chosen[0].works():
            return False, "The agent is still working on that job."
    else:
        chosen = [job for job in apart if job.data["status"] == "finished"]
    if not chosen:
        rest = [f"- {job.data['id']} ({job.standing()}): {job.data['task'][:80]}" for job in apart]
        return False, "\n".join(["No finished job waits to be merged."] + rest)
    holder = lock(folder(root) / "merge.lock")
    if not holder:
        return False, "Another merge is running."
    try:
        results = [merge_job(job) for job in chosen]
    finally:
        holder.close()
    return all(done for done, _ in results), "\n\n".join(said for _, said in results)


def discard(root, name):
    """Throw away the copy of a job, and with it what was not merged."""
    job = pick(root, name) if name else None
    if not job or not job.data.get("copy") or job.data["undone"]:
        return False, "Name a job whose changes wait in a copy: --discard --job ID (see --status)."
    if job.works():
        return False, "The agent is still working on that job. Stop it first with --stop."
    parallel.remove(job.root)
    job.data.update(undone=True, discarded=True, state=None)
    if job.data["status"] == "running":
        job.data["status"] = "stopped"
    job.write()
    return True, f"Thrown away, and the project is as it was: {job.data['task'][:200]}"


def send(root, text=None, stop=False, name=None):
    """Leave a message for the agent while it works."""
    now = [] if name else working(root)
    if len(now) > 1:
        return False, "Several tasks are running, so add --job ID:\n" + "\n".join(
            f"- {one.data['id']}: {one.data['task'][:80]}" for one in now)
    job = pick(root, name) if name else next(iter(now), None)
    if not job or not job.works():
        return False, "The agent is not working on anything here, so nobody would read that."
    with job.inbox.open("a", encoding="utf-8") as out:
        out.write(json.dumps({"stop": True} if stop else {"text": text}, ensure_ascii=False) + "\n")
    return True, ("It stops before its next step." if stop else "It reads that before its next step.")


# ---- what changed, and undo --------------------------------------------------------------------

def changes(job):
    """(file, "edited" or "created", its diff lines from before the job to now)"""
    found = []
    for kind in ("edited", "created"):
        for rel in job.data[kind]:
            path = inside(job.root, rel)
            if not path:
                continue
            old = read_lines(job.backup / rel) if kind == "edited" else []
            found.append((rel, kind, list(difflib.unified_diff(
                old, read_lines(path), f"before/{rel}", f"now/{rel}", lineterm=""))))
    return found


def diff_text(job):
    return "\n".join("\n".join(lines) for _, _, lines in changes(job) if lines)


def show_diff(root, name=None):
    job = pick(root, name, lambda data: data["edited"] or data["created"])
    if not job:
        return False, "There is no job here that changed files."
    if job.data["undone"]:
        return True, f"That job was {job.standing()}, so nothing of it is left to show."
    head = f"Job {job.data['id']}: {job.data['task'][:200]}"
    if job.data.get("copy"):
        head += "\nThese changes are in a separate copy, not yet in the project."
    since = [rel for rel, was in {**job.data["edited"], **job.data["created"]}.items()
             if rel in job.data["mixed"] or digest(job.root / rel) != was]
    if since:
        head += f"\nAlso changed by something else, which is in here too: {', '.join(since)}"
    return True, head + "\n\n" + (diff_text(job) or "The files are the same as before the job.")


def split_report(report, names):
    """(the report without its lines about single files, {file: that line})"""
    why, rest = {}, []
    for line in report.split("\n"):
        found = re.match(r"^\s*[-*]\s+[`*]*(.+?)[`*]*:[`*]*\s+(.+)$", line)
        name = found and found.group(1).strip().replace("\\", "/")
        if name in names:
            why[name] = found.group(2).strip()
        else:
            rest.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(rest)).strip(), why


def summary(job, why):
    """One line for each file: counted by code, explained by the agent."""
    out = []
    for rel, kind, lines in changes(job):
        plus = sum(line.startswith("+") for line in lines[2:])
        minus = sum(line.startswith("-") for line in lines[2:])
        if kind == "edited" and not lines:
            out.append(f"- {rel}: back to what it was")
        else:
            out.append(f"- {rel} ({'new, ' if kind == 'created' else ''}+{plus} -{minus})"
                       + (f": {why[rel]}" if rel in why else ""))
    return "\n".join(out)


def other_changes(job):
    """What the user must know about files that changed while a command ran, or ""."""
    names = [rel for rel in job.data.get("others", [])
             if rel not in job.data["edited"] and rel not in job.data["created"]]
    if not names:
        return ""
    more = f" and {len(names) - 20} more" if len(names) > 20 else ""
    kept = [rel for rel in names if forbidden(rel, job.never)]
    after = ("--merge does not bring these over" if job.data.get("copy")
             else "--undo leaves these as they are")
    return (f"Also changed while a command ran, by the command or by somebody else; {after}: "
            f"{', '.join(names[:20])}{more}"
            + (f"\nYour rules say never to touch: {', '.join(kept[:20])}" if kept else ""))


def undo(root, name=None, force=False):
    """Put back every file of a job. All or nothing, unless a file cannot be written."""
    job = pick(root, name, lambda data: not data["undone"] and not data.get("copy")
               and (data["edited"] or data["created"]))
    if job and job.data.get("copy") and not job.data["undone"]:
        return False, ("Its changes are not in the project yet, so there is nothing to undo. "
                       f"--discard --job {job.data['id']} throws them away.")
    if not job or job.data["undone"] or not (job.data["edited"] or job.data["created"]):
        return False, "There is nothing to undo."
    data, root = job.data, job.root
    if job.works():
        return False, "The agent is still working on that job. Stop it first with --stop."
    named = {**data["edited"], **data["created"]}
    if any(not inside(root, rel) or not inside(job.backup.resolve(), rel) for rel in named):
        return False, "The record names files outside the project, so nothing was undone."
    lost = [rel for rel in data["edited"] if not (job.backup / rel).is_file()]
    if lost:
        return False, f"Nothing was undone: the originals are missing for {', '.join(lost)}"
    since = [rel for rel, was in named.items()
             if (rel in data["mixed"] or digest(root / rel) != was)
             and not (rel in data["created"] and not (root / rel).exists())]
    if since and not force:
        return False, ("Nothing was undone. These files were changed after the agent changed them, and "
                       f"undo would remove that too: {', '.join(since)}\nTo undo anyway, add --force. "
                       "The versions of now are kept in .quotegate/backup.")
    kept = job.backup.with_name(f"{data['id']}-before-undo")
    for rel in named:  # first a copy of everything, so that undo can be undone by hand
        if (root / rel).is_file():
            (kept / rel).parent.mkdir(parents=True, exist_ok=True)
            (kept / rel).write_bytes((root / rel).read_bytes())
    for rel in data["edited"]:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes((job.backup / rel).read_bytes())
    for rel in data["created"]:
        (root / rel).unlink(missing_ok=True)
    for rel in sorted(data["folders"], key=len, reverse=True):
        path = inside(root, rel)
        if path and path.is_dir() and not any(path.iterdir()):
            path.rmdir()
    data["undone"] = True
    data["status"] = "stopped" if data["status"] == "running" else data["status"]
    job.write()
    said = [f"Undone: {data['task'][:200]}"]
    said += [f"- put back {rel}" for rel in data["edited"]] + [f"- removed {rel}" for rel in data["created"]]
    said.append(other_changes(job) or
                "Files that a command changed, and not the agent itself, are not put back.")
    said.append(f"The versions from before the undo are in {kept}")
    return True, "\n".join(said)


# ---- follow-ups and status -----------------------------------------------------------------------

def last_job(root, name):
    """The task before in detail, so that "make it blue instead" can be understood."""
    job = pick(root, name) if name else None
    if not job:
        return ""
    data = job.data
    parts = ["THE TASK BEFORE THIS ONE, which this one may correct or build on:", data["task"][:1500]]
    if data["talk"]:
        parts.append(job.talk()[-1500:])
    parts.append(f"How it ended: {job.standing()}. {data['report'][:800]}")
    if data["undone"]:
        parts.append("The user threw its changes away: they never reached the files." if data.get("discarded")
                     else "The user undid its changes: they are no longer in the files.")
    elif data.get("copy"):
        parts.append("Its changes are in a separate copy, NOT in these files: they are not merged yet.")
    else:
        diff = diff_text(job)
        if diff:
            parts += ["What it changed, with the files as they are now:", diff[:DIFF_CHARS]]
        if len(diff) > DIFF_CHARS:
            parts.append("(the rest of the changes is not shown)")
    return "\n".join(parts)


def status(root, name=None):
    job = pick(root, name)
    if not job:
        return False, "The agent has not worked in this project yet."
    data = job.data
    parts = [f"Job {data['id']} ({job.standing()}): {data['task'][:200]}"]
    parts += data["progress"][-12:]
    if data.get("copy") and not data["undone"]:
        parts.append("It works in a separate copy. --merge brings its changes into the project.")
    also = [f"- {one.data['id']}: {' '.join(one.data['task'].split())[:80]}"
            for one in working(root) if one.data["id"] != data["id"]]
    if also and not name:
        parts.append("Also working now:\n" + "\n".join(also))
    if job.standing() == "cut off":
        parts.append('It was killed in the middle. --answer "go on" continues it, --undo puts its files back.')
    if data["status"] == "waiting":
        parts.append("It waits for your answer to:\n" + data["talk"][-1][1])
    elif data["status"] != "running" and data["report"]:
        parts.append("\nIts report:\n" + data["report"])
        if data["edited"] or data["created"]:
            parts.append("\nFiles it changed: " + ", ".join([*data["edited"], *data["created"]]))
    if not name:
        before = [f"- {one.data['id']} ({one.standing()}): {' '.join(one.data['task'].split())[:80]}"
                  for one in jobs(root) if one.data["id"] != data["id"]][:5]
        if before:
            parts.append("\nJobs before it (--job ID with --status, --diff or --undo):\n" + "\n".join(before))
    return True, "\n".join(parts)
