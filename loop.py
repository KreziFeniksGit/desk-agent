"""loop: Opus works with almost no context. It asks, Haiku finds, code copies the lines.

Each Opus step is a fresh call that sees only the question, its own notepad and the result of
its last searches. Haiku only points at line ranges; the file text Opus reads is always copied
by code, together with the definitions of the constants in it. Lines Opus keeps are saved as
cards, so Haiku can find them again for a later question.

  python loop.py "question" --root path/to/project
  python loop.py "question" --root path/to/project --strict --session work

--strict: Opus cannot read or search by itself, it only asks Haiku (which searches on its own).
  Haiku then checks the lines for gaps before Opus is called, marks which search matches matter,
  and picks the older notes of the session that Opus needs.
--session: what Opus wrote down is carried from one question to the next.
"""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

import quotegate as q
import scout

WORKER_MODEL = "claude-haiku-5-5"
BOSS_MODEL = "claude-opus-5-6"
MAX_STEPS = 4
MAX_FINDS = 3
LOOK_AHEAD = 20             # lines below a definition that are read to tell what it is
MAX_RANGE = 30              # lines per range Haiku points at, or Opus keeps
MAX_SHOW = 150              # lines per range Opus asks for itself
RESULT_CHARS = 6000         # file text Opus gets per step
NOTE_CHARS = 3000           # size of the notepad
CANDIDATE_CHARS = 30_000    # what Haiku reads to pick lines
MAX_LISTED = 600            # chunks listed for Haiku; a bigger project lists the best matches
STRICT_STEPS = 6            # --strict has no SHOW, so it may need more rounds
LAST_CHARS = 600            # --strict --session: the last question and answer, as Opus sees them
PICKED_CHARS = 600          # and the older notes Haiku picked for it
LISTED_CHARS = 12_000       # the notes Haiku picks from
ADDED_RANGES = 4            # what the helper may add when it checks a result for gaps
MEMORY_CHARS = 2000         # the newest questions of a session, as Opus sees them

BOSS_SYSTEM = """You answer a question about a project. You have not seen the project and you remember nothing between steps: each step you get only the question, your notepad and the result of your last searches. A helper searches for you, and code copies the real lines from the files.

Reply in one of two ways.
To search again, reply only with lines like these:
KEEP: file:start-end   (lines from the current results to keep on your notepad, at most 30)
NOTE: <short note to yourself>
FIND: <what to look for; name the identifiers if you know them>
SHOW: file:start-end   (when you already know where to look; code copies those lines, at most 150)
At most 3 FIND and SHOW lines together.
When you can answer:
ANSWER: <at most 4 sentences>

Anything you do not KEEP or NOTE is gone at the next step. If the project does not contain the answer, say so. Do not guess. If the question assumes something false, say so. Comments can be out of date; when a comment and the code disagree, the code is right."""

WORKER_SYSTEM = (
    "You find lines in a project for another model. You never answer the question and never state "
    "facts. Reply with exactly one line: LINES: file:start-end, file:start-end  (at most 4 ranges, "
    f"most useful first, each at most {MAX_RANGE} lines). Write file names exactly as in the "
    "headers. Reply LINES: none if nothing is relevant."
)

CONSTANT = re.compile(
    r"^\s*(?:#define\s+(\w+)(?:\([^)]*\))?[ \t]+[^\s/]"
    r"|(?:static\s+)?(?:const|constexpr)\s+[\w:<> \*]+?\b(\w+)\s*(?:\[[^\]]*\])?\s*=)")
# Where functions, methods and classes are defined. Missing one makes the tool say that code which
# exists does not, so these lean towards finding too much.
NOT_CODE = {".md", ".txt", ".ini", ".toml", ".yaml", ".yml", ".json", ".css",
            ".scss", ".sass", ".less", ".xml", ".xaml", ".csproj", ".cfg", ".conf", ".properties", ".jsonc",
            ".rst", ".tex", ""}  # "": Makefile, Dockerfile
MODIFIERS = (r"(?:(?:export|default|declare|public|private|protected|internal|static|final|abstract|"
             r"sealed|partial|open|override|virtual|async|unsafe|extern|const|inline|suspend|data|"
             r"typedef|enum|pub(?:\([^)]*\))?|\"C\")\s+)*")
KEYWORD = re.compile(  # def f, class A, func (s *S) f, pub fn f, function f
    rf"^\s*{MODIFIERS}(?:(?:def|func|fn|fun|function\*?|macro_rules!)\s+(?:\([^)]*\)\s*)?(?:self\.)?(\w+)"
    r"|(?:class|struct|enum|union|interface|trait|type|object|module|record|namespace)\s+(\w+)"
    r"(?=\s*(?:$|[:{(<\[=]|//|/\*|extends\b|implements\b|final\b|where\b|struct\b|interface\b|func\b)))")
ASSIGNED = re.compile(  # const f = (a) =>, f = async function, f: a =>
    rf"^\s*{MODIFIERS}(?:(?:const|let|var)\s+)?(?:[\w.]+\.)?(\w+)\s*(?::[^=]+)?[=:]\s*"
    r"(?:async\s*)?(?:function\b|(?:<[^>]*>\s*)?\([^;]*$|\w+\s*=>)")
TYPED = re.compile(  # int f(, void A::f(, public List<String> f(
    r"^\s*(?!(?:if|for|while|switch|else|return|new|throw|case|do|delete|await|yield)\b)"
    r"[A-Za-z_@][\w \t\*:<>,&\[\]?.]*?[ \t\*&](?:\w+::)*~?(\w+)\s*\(")
METHOD = re.compile(  # f(a) { in a JavaScript or TypeScript class
    r"^\s*(?:(?:async|static|get|set|public|private|protected|override)\s+)*[*#]?"
    r"(?!(?:if|for|while|switch|catch|with|return|function)\b)(\w+)\s*(?:<[^>]*>)?\(")
SCRIPT = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts",
          ".html", ".vue", ".svelte", ".astro"}  # the last four hold scripts
C_FAMILY = {".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx", ".ino"}
TYPED_LANGUAGES = {*C_FAMILY, ".java", ".cs", *SCRIPT}
UPPER = re.compile(  # MAX = 11 in Python, const MAX = 11, pub const MAX: u32 = 11
    rf"^\s*{MODIFIERS}(?:(?:const|let|var|val|final|static)\s+)*(?!(?:return|case)\b)"
    r"(?:[\w<>\[\]]+\s+)?([A-Z][A-Z0-9_]{2,})\s*(?::[^=]+)?=(?![=>])")
# A path may hold spaces and brackets, so what is in front of the colon is matched to real files.
RANGE = re.compile(r"([^\s,;:|][^,;:|\n]*):(\d+)(?:\s*-\s*(\d+))?"
                   r"((?:\s*,\s*\d+(?:\s*-\s*\d+)?(?![\w.:/\\-]))*)")


FIND_LINE = "FIND: <what to look for; name the identifiers if you know them>"
SCOUT_LINE = ("FIND: <everything you still need to see, as one list on one line>   (the helper "
              "searches on its own for several rounds, then code copies the lines it picks. Your "
              "steps cost far more than its work, so ask for everything at once)")


STRICT_SYSTEM = "\n".join(
    line for line in BOSS_SYSTEM.replace(
        FIND_LINE, SCOUT_LINE + "\nThis is your only way to see code: you cannot search or read "
        "files yourself. Ask for code by name, or by file and line numbers.")
    .replace("At most 3 FIND and SHOW lines together.", "At most 3 FIND lines.").split("\n")
    if not line.startswith("SHOW:"))

SESSION_SYSTEM = """

This is one of several linked questions. EARLIER IN THIS SESSION holds your last answers and notes; older ones come back with a search when they match it. Use them to see what the question refers to and what you already know. They are not re-checked, so look at the code again when the answer depends on it. Put NOTE: lines with facts and their file:line, worth having for later questions, before ANSWER."""


MARKED_SESSION_SYSTEM = SESSION_SYSTEM.replace(
    "holds your last answers and notes; older ones come back with a search when they match it.",
    "holds your last answer, cut short, and those of your older notes and answers that the helper "
    "thinks matter here; it may have missed one.")

CHECK_SYSTEM = """You help another model that answers a question about a project. You never answer the question and never state facts. You are shown the lines found for it so far, and what it wrote down for earlier questions. Reply with exactly two lines:
MISSING: <what it still has to see before it can answer, as one list on one line, or none>
MEMORY: <numbers of the earlier notes that matter for this question, most useful first, such as M3, M7, or none>

Under MISSING ask only for what the answer depends on and what is not shown: the body of a function whose effect decides the answer, the code that calls it or sets a value, a default value, the exact text of a message. Name files and identifiers. Another round costs little for you but much for the other model, so do not leave such a gap; if the lines are enough, write none, because lines that are not needed cost money too. If the question points back at something said before, include the note that explains it."""


class Memory:
    """What the answering model wrote down, kept from one question to the next."""

    def __init__(self, path=None):
        self.path = Path(path) if path else None
        found = self.path and self.path.exists()
        self.entries = json.loads(self.path.read_text(encoding="utf-8")) if found else []

    @staticmethod
    def text(entry):
        lines = [f"Q: {entry['question'][:300]}", f"A: {entry['answer'][:500]}"]
        lines += [f"note: {note[:200]}" for note in entry["notes"][:5]]
        if entry["lines"]:
            lines.append("lines: " + ", ".join(entry["lines"][:6]))
        return "\n".join(lines)

    def recent(self, budget=MEMORY_CHARS):
        """(the newest entries that fit, in order; how many older ones are left out)"""
        shown, left = [], budget
        for entry in reversed(self.entries):
            text = self.text(entry)
            if shown and len(text) > left:
                break
            shown.append(text[:left])
            left -= len(shown[-1]) + 2
        return "\n\n".join(shown[::-1]), len(self.entries) - len(shown)

    def recall(self, query, older, top=2):
        """Those of the `older` first entries that share the most words with a search."""
        words = set(q.words(query))
        scored = [(len(words & set(q.words(self.text(e)))), i)
                  for i, e in enumerate(self.entries[:older])]
        return [self.text(self.entries[i])[:700]
                for score, i in sorted(scored, reverse=True)[:top] if score > 1]

    def last(self):
        """The last question and answer, which a follow-up question may point at."""
        if not self.entries:
            return ""
        entry = self.entries[-1]
        head = f"Q: {entry['question'][:200]}"
        return f"{head}\nA: {entry['answer']}"[:LAST_CHARS]

    def items(self, query, budget=LISTED_CHARS):
        """{number: text} of single notes and answers for Haiku to pick from, in order.

        If they do not fit, those that share the most words with the query and the newest stay."""
        texts = []
        for entry in self.entries:
            texts.append(f"\"{entry['question'][:120]}\" -> {entry['answer'][:300]}")
            texts += [f"note: {note[:250]}" for note in entry["notes"]]
            if entry["lines"]:
                texts.append(f"lines kept for \"{entry['question'][:80]}\": {', '.join(entry['lines'][:6])}")
        words = set(q.words(query))
        order = sorted(range(len(texts)), key=lambda i: (len(words & set(q.words(texts[i]))), i),
                       reverse=True)
        chosen = []
        for i in order:
            if len(texts[i]) <= budget:
                chosen.append(i)
                budget -= len(texts[i])
        return {i + 1: texts[i] for i in sorted(chosen)}

    def add(self, question, answer, notes, lines):
        if self.path and self.path.exists():  # a task that ran next to this one may have written
            self.entries = json.loads(self.path.read_text(encoding="utf-8"))
        self.entries.append({"question": question, "answer": answer, "notes": list(dict.fromkeys(notes)),
                             "lines": list(dict.fromkeys(lines))})
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.entries, indent=2, ensure_ascii=False),
                                 encoding="utf-8")


class Project:
    """The files, with an index of where constants and functions are defined."""

    def __init__(self, root, before=None):
        """before: this project as it was a moment ago. What has not changed since is taken from it."""
        self.root = Path(root).resolve()
        old = before.kept if before and before.root == self.root else {}
        self.kept, self.files, self.chunks = {}, {}, []
        self.constants, self.functions, self.skipped, self._index = {}, {}, None, None
        self.big = set()         # files over q.BIG_FILE_BYTES
        self.hidden = []         # files left out because their names look like secrets
        for rel, path in q.project_files(self.root, self.hidden):
            raw = path.read_bytes()
            digest, known = hashlib.sha256(raw).digest(), old.get(rel)
            if not known or known["digest"] != digest:  # the content decides, not the file's time
                known = self.read(rel, raw, digest, known)
            self.kept[rel], self.files[rel] = known, known["lines"]
            big = {"big": True} if len(raw) > q.BIG_FILE_BYTES else {}
            if big:
                self.big.add(rel)
            for start, piece in known["pieces"]:
                chunk = piece["chunk"]
                self.chunks.append(dict(chunk, id=len(self.chunks) + 1, start=start + 1,
                                        end=start + chunk["end"] - chunk["start"] + 1, **big))
                for kind, name, at in piece["defines"]:
                    table = self.constants if kind == "constant" else self.functions
                    table.setdefault(name, []).append((rel, start + at + 1))

    def big_file(self, rel):
        return rel if rel in self.big else None

    @classmethod
    def read(cls, rel, raw, digest, known):
        """What is kept of one file. A piece whose lines are as before is not worked out again."""
        lines = q.decode(raw).split("\n")
        before = {piece["key"]: piece for _, piece in known["pieces"]} if known else {}
        spans, pieces = q.cuts(lines, len(raw) > q.BIG_FILE_BYTES), []
        for i, (start, end) in enumerate(spans):
            # the lines no later piece has; to tell whether one starts a function, code looks further
            own = (spans[i + 1][0] if i + 1 < len(spans) else len(lines)) - start
            seen = lines[start:max(end, start + own + LOOK_AHEAD)]
            key = (hashlib.sha256("\n".join(seen).encode("utf-8")).digest(), end - start, own)
            piece = before.get(key)
            if not piece:
                chunk = dict(q.chunk(rel, seen, 0, end - start), memo={})
                piece = {"key": key, "chunk": chunk, "defines": cls.defines(rel, seen, own)}
                chunk["defines"] = [name for _, name, _ in piece["defines"]]
            pieces.append((start, piece))
        return {"digest": digest, "lines": lines, "pieces": pieces}

    @classmethod
    def defines(cls, rel, lines, own):
        """(constant or function, name, line from 0) for the definitions in the first `own` lines."""
        suffix, found = Path(rel).suffix.lower(), []
        for at in range(own):
            constant = CONSTANT.match(lines[at])
            if not constant and suffix not in NOT_CODE | C_FAMILY:
                constant = UPPER.match(lines[at])
            if constant:
                found.append(("constant", next(filter(None, constant.groups())), at))
                continue
            name = cls.defined_name(suffix, lines, at)
            if name:
                found.append(("function", name, at))
        return found

    @classmethod
    def defined_name(cls, suffix, lines, at):
        """The function, method or class whose definition starts on this line, or None."""
        line = lines[at]
        if suffix in NOT_CODE or "(" not in line and not KEYWORD.match(line) and "=>" not in line \
                and "function" not in line:
            return None
        found = KEYWORD.match(line)
        if found:
            return found.group(1) or found.group(2)
        if suffix in SCRIPT:
            found = ASSIGNED.match(line)
            if found and ("function" in line or "=>" in "\n".join(lines[at:at + 20]).split(";")[0]):
                return found.group(1)
        if suffix in TYPED_LANGUAGES:
            for pattern in (TYPED, METHOD) if suffix in SCRIPT else (TYPED,):
                found = pattern.match(line)
                if found and cls.has_body(lines, at, found.end()):
                    return found.group(1)
        return None

    @staticmethod
    def has_body(lines, at, inside):
        """True if a { follows the closing bracket of the parameters that start at `inside`."""
        head = lines[at][inside:] + "\n" + "\n".join(lines[at + 1:at + 20])
        depth = 1
        for i, char in enumerate(head):
            depth += (char == "(") - (char == ")")
            if depth == 0:
                rest = re.sub(r"//.*|/\*.*?\*/", "", head[i + 1:])
                return bool(re.match(r"[^;={)]*\{|\s*(?:const|noexcept)?\s*:[^;{]*\{", rest))
        return False

    def not_searched(self):
        """How many code files were left out: too large, or named like a secret."""
        if self.skipped is None:
            self.skipped = sum(
                1 for path in q.walk(self.root)
                if path.suffix.lower() in q.EXTENSIONS - NOT_CODE and path.is_file()
                and path.relative_to(self.root).as_posix() not in self.files)
        return self.skipped

    @property
    def index(self):
        if self._index is None:
            self._index = scout.Index(self.chunks)
        return self._index

    def ranges(self, text):
        """(file, start, end) for each range written in a model's text. Unknown files stay in."""
        out = []
        for path, start, end, more in RANGE.findall(text):
            rel = self.real_path(path)
            out.append((rel, int(start), int(end or start)))
            for a, b in re.findall(r"(\d+)(?:\s*-\s*(\d+))?", more):  # file:3-9, 20-30
                out.append((rel, int(a), int(b or a)))
        return out

    def real_path(self, text):
        """The project file that the text ends with, or its last word if there is none.

        A path without its first folders counts if only one file ends with it."""
        text = scout.clean_path(text)
        for at in [0] + [m.end() for m in re.finditer(r"[\s(\[`'\"]+", text)]:
            if scout.clean_path(text[at:]) in self.files:
                return scout.clean_path(text[at:])
        name = scout.clean_path(text.split()[-1]) if text.split() else text
        same = [rel for rel in self.files if rel.endswith("/" + name)] if name else []
        return same[0] if len(same) == 1 else name

    def numbered(self, rel, start, end):
        return "\n".join(f"{n}| {self.files[rel][n - 1]}" for n in range(start, end + 1))

    def clip(self, rel, start, end, limit=MAX_RANGE):
        """A valid (file, start, end) from a model's range, or None."""
        rel = rel.replace("\\", "/")
        if rel not in self.files or not 1 <= start <= len(self.files[rel]):
            return None
        end = max(start, min(end, start + limit - 1, len(self.files[rel])))
        return rel, start, end

    def show(self, rel, start, end):
        """(range, text) for lines Opus asked for itself, saying so if not all of them came."""
        span = self.clip(rel, start, end, MAX_SHOW)
        if not span:
            return None
        rel, start, last = span
        text = f"=== {rel} ===\n{self.numbered(rel, start, last)}"
        wanted = min(end, len(self.files[rel]))
        if last < wanted:
            text += (f"\n(cut off at line {last}: one SHOW gives at most {MAX_SHOW} lines; "
                     f"the rest is {rel}:{last + 1}-{wanted})")
        return span, text

    def show_all(self, text):
        """(ranges, text) for a SHOW. What cannot be shown is said, with the reason."""
        ranges, parts = [], []
        for rel, start, end in self.ranges(text):
            shown = self.show(rel, start, end)
            if shown:
                ranges.append(shown[0])
                parts.append(shown[1])
            else:
                parts.append(f"({rel}:{start}-{end}: {self.why_not(rel)})")
        return ranges, "\n".join(parts) or "(SHOW needs file:start-end)"

    def why_not(self, rel):
        if rel in self.files:
            return f"the file has only {len(self.files[rel])} lines"
        path = (self.root / rel).resolve()
        if path.is_relative_to(self.root) and path.is_file():
            return "this file is not searched: too large, named like a secret, or not a known type"
        name = rel.rsplit("/", 1)[-1]
        similar = [f for f in self.files if f.rsplit("/", 1)[-1] == name][:3]
        return "no such file" + (f"; did you mean {', '.join(similar)}?" if similar else "")

    def keep(self, notepad, text, room, seen=None):
        """Put the ranges on the notepad. Returns (ranges kept, what was not kept and why)."""
        kept, problems = [], []
        for rel, start, end in self.ranges(text):
            span = self.clip(rel, start, end)
            asked = f"{rel}:{start}-{end}"
            if not span:
                problems.append(f"{asked}: {self.why_not(rel)}")
                continue
            block = f"--- {span[0]}\n{self.numbered(*span)}"
            if block in notepad:
                continue
            if isinstance(seen, set):
                unseen = any((span[0], n) not in seen for n in range(span[1], span[2] + 1))
            else:
                unseen = seen is not None and self.numbered(*span) not in seen
            if unseen:
                problems.append(f"{asked}: those lines were not in front of you as one piece")
            elif len("\n".join(notepad)) + len(block) > room:
                problems.append(f"{asked}: the notepad is full ({room} characters at most)")
            else:
                notepad.append(block)
                kept.append(span)
                if span[2] < min(end, len(self.files[rel])):
                    problems.append(f"{rel}:{span[2] + 1}-{end}: one KEEP range holds at most "
                                    f"{MAX_RANGE} lines")
        return kept, problems

    @staticmethod
    def note(notepad, notes, room):
        """Add notes to the notepad. Returns what did not fit."""
        problems = []
        for note in notes:
            if len("\n".join(notepad)) + len(note) <= room:
                notepad.append(f"note: {note}")
            else:
                problems.append(f"note \"{note[:60]}\": the notepad is full ({room} characters at most)")
        return problems

    def uses(self, name, limit=6):
        pattern = re.compile(rf"\b{re.escape(name)}\b")
        found = [f"{rel}:{n}" for rel, lines in self.files.items()
                 for n, line in enumerate(lines, 1) if pattern.search(line)]
        return found[:limit]

    def about_names(self, query):
        """What code alone can say about the identifiers named in a search."""
        notes = []
        for name in dict.fromkeys(re.findall(r"[A-Za-z_]\w*", query)):
            if name in self.constants:
                notes += [f"- {name}: {rel}:{n}| {self.files[rel][n - 1].strip()}"
                          for rel, n in self.constants[name][:3]]
                if len(self.constants[name]) > 3:
                    notes.append(f"- {name}: defined in {len(self.constants[name]) - 3} more places")
            elif name in self.functions:
                places = ", ".join(f"{rel}:{n}" for rel, n in self.functions[name][:3])
                notes.append(f"- {name}: defined at {places}")
            elif re.search(rf"(?<!\w){name}\(\)", query) or self.called(name):
                used = self.uses(name)
                if used:  # patterns miss some definitions, so never say that it is not there
                    unread = (f"; {self.skipped} code file(s) could not be searched (too large, or "
                              f"named like a secret)" if self.not_searched() else "")
                    notes.append(f"- {name}: code found no definition of it, but it may still exist "
                                 f"(this check can miss some){unread}; it appears at {', '.join(used)}")
        return notes

    def called(self, name):
        """True if the name is used like a function: variables and words are left out."""
        if len(name) < 4 or not ("_" in name or re.search(r"[a-z][A-Z]", name)):
            return False
        pattern = re.compile(rf"\b{re.escape(name)}\s*\(")
        return any(pattern.search(line) for lines in self.files.values() for line in lines)

    def definitions_for(self, ranges, limit=20):
        """Definition lines of the constants used in the given ranges."""
        out = {}
        for rel, start, end in ranges:
            for at, line in enumerate(self.files[rel][start - 1:end], start):
                for name in re.findall(r"[A-Za-z_]\w*", line):
                    for where, n in self.meant(name, rel, at):
                        inside = any(r == where and s <= n <= e for r, s, e in ranges)
                        if not inside:
                            out[(where, n)] = f"{where}:{n}| {self.files[where][n - 1].strip()}"
        return list(out.values())[:limit]


    def meant(self, name, rel, at):
        """Where the constant used on line `at` of a file is defined: a local one, or up to 3."""
        places = self.constants.get(name, [])
        local = [p for p in places if self.is_local(*p)]
        here = [p for p in local if p[0] == rel and p[1] <= at]
        if here:
            return here[-1:]  # the nearest one above
        shared = [p for p in places if p not in local]
        return sorted(shared, key=lambda p: p[0] != rel)[:3]

    def is_local(self, rel, n):
        """An indented C const that is not static, outside a header: it only counts in its file."""
        line = self.files[rel][n - 1]
        return (Path(rel).suffix.lower() in C_FAMILY - {".h", ".hpp"} and line[:1].isspace()
                and not line.lstrip().startswith(("#", "static")))


def lookup(project, query, cards, llm, used):
    """Haiku picks chunks, then line ranges inside them. Returns valid ranges."""
    listed = project.chunks
    if len(listed) > MAX_LISTED:
        listed = sorted(project.index.rank(query, MAX_LISTED), key=lambda c: c["id"])
    reply, usage = llm(WORKER_MODEL, q.SELECTOR_SYSTEM,
                       q.selector_prompt(query, listed, cards, set()))
    used.append(("worker", usage))
    picks = q.parse_picks(reply)
    wanted = [int(p) for p in picks if not p.startswith("C")]
    wanted += [c["id"] for c in q.rank(listed, query, 4)]
    chosen = q.take_within_budget(project.chunks, wanted, CANDIDATE_CHARS)
    spans = [(c["file"], c["start"], c["end"]) for c in chosen]
    for p in picks:  # lines kept while answering an earlier question
        if p.startswith("C") and 0 < int(p[1:]) <= len(cards):
            for quote in cards[int(p[1:]) - 1]["quotes"]:
                start = quote["line"]
                spans.append((quote["file"], start, start + quote["quote"].count("\n")))
    if not spans:
        return []
    shown = "\n\n".join(f"=== {rel} ===\n{project.numbered(rel, s, e)}" for rel, s, e in spans)
    reply, usage = llm(WORKER_MODEL, WORKER_SYSTEM, f"{shown}\n\nLOOKING FOR: {query}")
    used.append(("worker", usage))
    ranges = []
    for rel, start, end in project.ranges(reply)[:4]:
        span = project.clip(rel, start, end)
        if span and span not in ranges:
            ranges.append(span)
    return ranges


def fit(text, budget):
    """Cut at a line end, never silently."""
    if len(text) <= budget:
        return text
    cut = text[:budget].rsplit("\n", 1)[0]
    return cut + "\n(cut off here: the rest did not fit; ask for what is still missing)"


def share(sizes, total):
    """A budget for each result: what a short one does not use goes to the longer ones."""
    budgets, left = [0] * len(sizes), total
    for count, i in enumerate(sorted(range(len(sizes)), key=lambda i: sizes[i])):
        budgets[i] = min(sizes[i], left // (len(sizes) - count))
        left -= budgets[i]
    return budgets


def search_report(project, query, ranges, body, budget):
    parts = [f"SEARCH: {query}", fit(body, budget) if body else "The helper found no matching lines."]
    definitions = project.definitions_for(ranges)
    if definitions:
        parts += ["Definitions of constants used above:"] + definitions
    about = project.about_names(query)
    if about:
        parts += ["About the names in this search:"] + about
    return "\n".join(parts)


def visible(text):
    """{(file, line)} of the project lines in a prompt: what is really there after any cutting."""
    found, rel = set(), None
    for line in text.split("\n"):
        header = re.match(r"(?:=== (.+) ===|--- (.+))$", line)
        number = re.match(r"(\d+)\| ?", line)
        single = re.match(r"(?:- \w+: )?([^|]+?):(\d+)\| ?", line)
        if header:
            rel = header[1] or header[2]
        elif number and rel:
            found.add((rel, int(number[1])))
        elif single:
            found.add((single[1], int(single[2])))
    return found


def check(question, notepad, bodies, items, llm, used):
    """Haiku looks for gaps before Opus is called. Returns (what is missing or None, note numbers).

    The numbers are None if it did not say, so that the caller can fall back on words."""
    prompt = f"QUESTION: {question}\n\nLINES FOUND SO FAR:\n" + "\n\n".join(notepad + bodies)
    if items:
        prompt += "\n\nWRITTEN DOWN EARLIER:\n" + "\n".join(f"M{n}. {t}" for n, t in items.items())
    reply, usage = llm(WORKER_MODEL, CHECK_SYSTEM, prompt)
    used.append(("worker", usage))
    missing = re.search(r"^MISSING:[ \t]*(.+)$", reply, re.M)
    missing = missing.group(1).strip() if missing else ""
    picks = re.search(r"^MEMORY:(.*)$", reply, re.M)
    numbers = [int(n) for n in re.findall(r"\bM?(\d+)\b", picks.group(1))] if picks else None
    return (None if re.match(r"(?:none\b|nothing\b|$)", missing, re.I) else missing), numbers


def pick(items, numbers, query, before=()):
    """The notes Haiku chose, after those from an earlier step, within PICKED_CHARS."""
    if numbers is None:  # no usable reply: the notes sharing the most words with the question
        words = set(q.words(query))
        shared = {n: len(words & set(q.words(text))) for n, text in items.items()}
        numbers = sorted((n for n in items if shared[n] > 1), key=lambda n: -shared[n])[:2]
    out, left = [], PICKED_CHARS
    for text in dict.fromkeys(list(before) + [items[n] for n in numbers if n in items]):
        if len(text) <= left:
            out.append(text)
            left -= len(text)
    return out


def parse_step(reply):
    answer = re.search(r"^ANSWER:\s*(.*)", reply, re.M | re.S)
    finds = [f.strip() if kind == "FIND" else f"SHOW {f.strip()}"
             for kind, f in re.findall(r"^(FIND|SHOW):\s*(.+)$", reply, re.M)][:MAX_FINDS]
    keeps = re.findall(r"^KEEP:(.*)$", reply, re.M)
    notes = [n.strip() for n in re.findall(r"^NOTE:\s*(.+)$", reply, re.M)]
    return (answer.group(1).strip() if answer else None), finds, keeps, notes


def step_prompt(question, notepad, searched, results, last, problems=(), earlier=""):
    parts = ["EARLIER IN THIS SESSION:", earlier, ""] if earlier else []
    parts += [f"QUESTION: {question}", "", "YOUR NOTEPAD:", "\n".join(notepad) or "(empty)"]
    if problems:
        parts += ["", "NOT KEPT: " + "; ".join(problems)]
    if searched:
        parts += ["", "SEARCHED ALREADY: " + "; ".join(searched)]
    parts += ["", "RESULTS:", results]
    if last:
        parts += ["", "This is your last step. Reply with ANSWER."]
    return "\n".join(parts)


def ask(root, question, llm=q.call_claude, memory=True, model=BOSS_MODEL, steps=None,
        scouting=False, strict=False, session=None):
    project = Project(root)
    scouting = scouting or strict
    steps = steps or (STRICT_STEPS if strict else MAX_STEPS)
    system = BOSS_SYSTEM.replace(FIND_LINE, SCOUT_LINE) if scouting else BOSS_SYSTEM
    if strict:
        system = STRICT_SYSTEM
    earlier, older = "", 0
    if session is not None:
        system += MARKED_SESSION_SYSTEM if strict else SESSION_SYSTEM
        earlier, older = session.recent()
    # The helper needs to know what "it" in a follow-up question means.
    task = f"{question}\n\nEarlier in this session:\n{earlier}" if earlier else question
    written = []
    cards = q.load_cards(project.root)[0] if memory else []
    used, notepad, searched, kept, trace = [], [], [], [], []
    finds, answer, problems = [question], None, []
    picked = []

    for step in range(1, steps + 1):
        found = []  # (query, ranges, text of the lines)
        seen, asked, added = visible("\n".join(notepad)), finds, None

        def look(query, most=None):
            """Haiku searches, code copies what is not in front of Opus yet. For --strict."""
            singles = []
            ranges, ran = scout.scout(project, project.index, task, query, llm, used,
                                      [c["claim"] for c in cards], singles)
            ranges = ranges[:most]
            found.append((query, ranges, scout.marked_result(project, ranges, singles, ran, seen)))

        for query in finds:
            if strict and query.startswith("SHOW "):
                ranges, body = [], "Not available. Ask for it with FIND."
            elif query.startswith("SHOW "):  # exact lines: code copies them, no helper needed
                ranges, body = project.show_all(query[5:])
            elif strict:
                look(query)
                continue
            elif scouting:
                ranges, ran = scout.scout(project, project.index, task, query, llm, used,
                                          [c["claim"] for c in cards])
                body = scout.result(project, ranges, ran)
            else:
                ranges = lookup(project, query, cards, llm, used)
                body = "\n".join(f"=== {rel} ===\n{project.numbered(rel, s, e)}" for rel, s, e in ranges)
            found.append((query, ranges, body))
        if strict:
            wanted = " ".join([question, *finds])
            items = session.items(wanted) if session is not None else {}
            added, numbers = check(task, notepad, [f"SEARCH: {one}\n{body}" for one, _, body in found],
                                   items, llm, used)
            if added:
                look(added, ADDED_RANGES)
            if session is not None:
                picked = pick(items, numbers, wanted, picked)
                earlier = "\n\n".join(filter(None, [session.last(), "\n".join(picked)]))
        budgets = share([len(body) for _, _, body in found],
                        scout.REPLY_CHARS if scouting else RESULT_CHARS)
        reports = [search_report(project, *one, budget) for one, budget in zip(found, budgets)]
        results = "\n\n".join(reports)
        recalled = [] if session is None or strict else list(dict.fromkeys(
            text for query, _, _ in found for text in session.recall(query, older)))
        if recalled:
            results += "\n\nFrom what you wrote down earlier (not re-checked):\n" + "\n\n".join(recalled)
        prompt = step_prompt(question, notepad, searched, results, step == steps, problems, earlier)
        reply, usage = llm(model, system, prompt)
        used.append(("boss", usage))
        trace.append({"finds": asked, "added": added, "prompt": prompt, "reply": reply})
        searched += [f for f in finds if f != question]

        answer, finds, keeps, notes = parse_step(reply)
        written += notes
        problems = []
        shown = visible("\n".join(notepad) + "\n" + results) if strict else None
        for text in keeps:
            spans, failed = project.keep(notepad, text, NOTE_CHARS, shown)
            kept += spans
            problems += failed
        if answer is not None:
            break
        if not finds:  # it replied in plain words
            answer = reply.strip()
            break
        problems += project.note(notepad, notes, NOTE_CHARS)

    if memory:
        for rel, start, end in kept:
            text = "\n".join(project.files[rel][start - 1:end])
            q.save_card(project.root, {"claim": f"{rel}:{start}-{end}, kept for: {question}",
                                       "quotes": [{"file": rel, "quote": text, "line": start}]})

    if session is not None:
        session.add(question, answer or "No answer.", written,
                    [f"{rel}:{start}-{end}" for rel, start, end in kept])

    total, boss, worker = {}, {}, {}
    for role, one in used:
        q.add_usage(total, one)
        q.add_usage(boss if role == "boss" else worker, one)
    boss["max_input"] = max((one.get("input", 0) for role, one in used if role == "boss"), default=0)
    return {"answer": answer or "No answer.", "steps": len(trace), "usage": total,
            "boss": boss, "worker": worker, "kept": len(kept), "trace": trace,
            "notepad": notepad}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question")
    parser.add_argument("--root", default=".", help="project folder")
    parser.add_argument("--no-memory", action="store_true", help="do not read or save cards")
    parser.add_argument("--scout", action="store_true", help="the helper searches on its own")
    parser.add_argument("--model", default=BOSS_MODEL, help="the model that asks and answers")
    parser.add_argument("--strict", action="store_true",
                        help="the model cannot search or read by itself, only ask the helper")
    parser.add_argument("--session", help="a name: what was written down carries to the next question")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    session = None
    if args.session:
        folder = q.card_dir(Path(args.root).resolve()).parent
        session = Memory(folder / f"session-{re.sub(r'[^0-9A-Za-z_-]', '_', args.session)}.json")
    result = ask(args.root, args.question, memory=not args.no_memory, model=args.model,
                 scouting=args.scout, strict=args.strict, session=session)
    print(result["answer"])
    if result["answer"] == "No answer." and result["notepad"]:
        print("It ran out of steps. What it had collected:\n" + "\n".join(result["notepad"]))
    print(f"\n({result['steps']} steps, largest context for the answering model "
          f"{result['boss']['max_input']:,} tokens, about ${result['usage'].get('cost', 0):.3f} "
          f"at API prices)")


if __name__ == "__main__":
    main()
