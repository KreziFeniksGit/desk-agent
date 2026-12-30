"""scout: Haiku does the searching itself, for a few turns, and hands back line numbers.

The answering model writes down what it still needs. Haiku searches with commands that code runs,
then points at ranges. Code copies those lines; nothing Haiku says reaches the answering model,
except which ranges to show. What it searched for, how much matched and the lines its GREPs
matched all come from code.
"""
import fnmatch
import math
import re
from collections import Counter
from pathlib import PurePosixPath

import quotegate as q

MODEL = "claude-haiku-5-5"
TURNS = 4
MAX_COMMANDS = 4            # per turn
MAX_RANGES = 8              # what it may hand back
MAX_LINES = 60              # per range handed back
SEED_CHARS = 24_000         # keyword search shown before the first turn
RESULT_CHARS = 8000         # per command
LOG_CHARS = 60_000          # everything it is shown in one turn
REPLY_CHARS = 16_000        # what the answering model gets per step when it uses a scout
MATCH_CHARS = 5000          # of that, lines its GREPs matched

SYSTEM = f"""You search a project for another model. You never answer its question and never state facts: you only find the lines it needs to read. Code runs your commands and shows you the results. You remember nothing between turns, but what was found so far is shown again (if it gets too long, the oldest results are left out).

Either search, with up to {MAX_COMMANDS} of these lines:
FIND: <words and identifiers>   (keyword search)
GREP: <regular expression>   (lines that match)
FILES: <glob such as *cache*.py>   (file paths)
OUTLINE: <file path>   (classes and functions with line numbers)
SHOW: file:start-end   (read those lines)
or, when you have what is needed, reply with one line:
LINES: file:start-end, file:start-end

At most {MAX_RANGES} ranges, most useful first, each at most {MAX_LINES} lines, about 150 lines in total. Cover everything in the list, and lines that contradict it. Point only at lines you have been shown or whose numbers a search gave you. Reply LINES: none if nothing is relevant."""

# In --strict mode it also says which single lines matter; the other matches are only counted.
MAX_SINGLES = 12
MARKING_SYSTEM = SYSTEM.replace("Cover everything in the list", """A second line may follow it, for matched lines that matter by themselves (a caller, a setting, a use):
ALSO: file:line, file:line
At most """ + str(MAX_SINGLES) + """ lines there. The other model sees only the lines you name and how many matches each search had, so name every match that bears on what is needed. Cover everything in the list""")

DEFINED = 4                 # a word in a name that a chunk defines counts as this many more
COMMAND = re.compile(r"^(FIND|GREP|FILES|OUTLINE|SHOW):\s*(.+)$", re.M)
DEFINES = re.compile(r"^\s*(?:(?:async\s+)?def|class)\s+\w+")


class Index:
    """BM25 over the chunks. The words of a chunk are counted once and stay with it while its lines do."""

    def __init__(self, chunks):
        self.chunks, self.counts, self.lengths = chunks, [], []
        for chunk in chunks:
            memo = chunk.get("memo", {})
            if "counts" not in memo:
                counts = Counter(q.words(chunk["file"] + "\n" + chunk["text"]))
                memo["length"] = sum(counts.values())
                for word in q.words(" ".join(chunk.get("defines", []))):
                    counts[word] += DEFINED
                memo["counts"] = counts
            self.counts.append(memo["counts"])
            self.lengths.append(memo["length"])
        self.average = sum(self.lengths) / max(1, len(self.lengths))

    def rank(self, query, top):
        scores = Counter()
        for term in set(q.words(query)):
            docs = [(i, counts[term]) for i, counts in enumerate(self.counts) if term in counts]
            if not docs:
                continue
            idf = math.log(1 + (len(self.chunks) - len(docs) + 0.5) / (len(docs) + 0.5))
            for i, tf in docs:
                norm = 1.2 * (0.25 + 0.75 * self.lengths[i] / self.average)
                scores[i] += idf * tf * 2.2 / (tf + norm)
        return q.share((self.chunks[i] for i, _ in scores.most_common()), q.big_chunk, top)


def clean_path(text):
    text = text.strip().strip("`'\"").replace("\\", "/")
    return text[2:] if text.startswith("./") else text


def blocks(project, index, query, top, budget):
    """The best matching chunks for some words, with line numbers."""
    chosen = q.take_within_budget(project.chunks, [c["id"] for c in index.rank(query, top)], budget)
    return "\n\n".join(f"=== {c['file']} ===\n{project.numbered(c['file'], c['start'], c['end'])}"
                       for c in chosen)


def code_search(project, kind, argument):
    """(lines found, how many matched) for GREP, FILES and OUTLINE. No model involved."""
    if kind == "GREP":
        try:
            pattern = re.compile(argument.strip("`"))
        except re.error:
            pattern = re.compile(re.escape(argument))
        hits = [(rel, n, line) for rel, lines in project.files.items()
                for n, line in enumerate(lines, 1) if pattern.search(line)]
        total, limit = len(hits), 60
        found = [f"{rel}:{n}| {line.strip()[:160]}"
                 for rel, n, line in q.share(hits, lambda hit: project.big_file(hit[0]), limit)]
    elif kind == "FILES":
        glob = clean_path(argument)
        found = [rel for rel in project.files
                 if fnmatch.fnmatch(rel, glob) or fnmatch.fnmatch(PurePosixPath(rel).name, glob)]
        total, limit = len(found), 80
    else:  # OUTLINE
        rel = project.real_path(argument)
        found = [f"{n}| {line.rstrip()[:120]}" for n, line in enumerate(project.files.get(rel, []), 1)
                 if DEFINES.match(line)]
        total = limit = len(found)
    shown = found[:limit] + (["(more matches not shown)"] if total > limit else [])
    return shown, total


def run(project, index, kind, argument):
    """(text for Haiku, (note, matched lines) for the record) of one of its commands."""
    argument = argument.strip()
    if kind == "FIND":
        return blocks(project, index, argument, 8, RESULT_CHARS), None
    if kind == "SHOW":
        return project.show_all(argument)[1], None
    found, count = code_search(project, kind, argument)
    note = f"{kind} {argument} ({count or 'no'} matches)"
    return "\n".join(found), (note, found if kind == "GREP" else [])


def cut(text, budget):
    """Cut at a line end, and say so."""
    if len(text) <= budget:
        return text
    return text[:budget].rsplit("\n", 1)[0] + "\n(cut off here: the rest did not fit)"


def recent(log, budget):
    """The log in order. If it is too long, the oldest entries go, never the newest."""
    kept, left = [], budget
    for entry in reversed(log):
        if kept and len(entry) > left:
            break
        kept.append(cut(entry, left))
        left -= len(kept[-1]) + 2
    missing = len(log) - len(kept)
    note = [f"({missing} older result(s) left out: they no longer fit)"] if missing else []
    return "\n\n".join(note + kept[::-1])


def scout(project, index, task, need, llm, used, kept=(), singles=None):
    """(ranges, searched): the lines Haiku chose, and the searches code saw it run.

    With a list as `singles`, Haiku also names single lines that matter, which are put in it."""
    log = [f"KEYWORD SEARCH for the words in NEEDED:\n{blocks(project, index, need, 8, SEED_CHARS)}"]
    if kept:
        log.append("Lines that were useful for earlier questions:\n" + "\n".join(kept))
    searched = []
    system = SYSTEM if singles is None else MARKING_SYSTEM
    for turn in range(1, TURNS + 1):
        shown = recent(log, LOG_CHARS)
        last = " Reply with LINES now." if turn == TURNS else ""
        reply, usage = llm(MODEL, system, f"TASK (only so you know what matters):\n{task}\n\n"
                                          f"{shown}\n\nNEEDED: {need}\n\nTurn {turn} of {TURNS}.{last}")
        used.append(("worker", usage))
        chosen = re.search(r"^LINES:(.*?)(?=^ALSO:|\Z)", reply, re.M | re.S)
        if chosen:
            ranges = []
            for rel, start, end in project.ranges(chosen.group(1)):
                span = project.clip(rel, start, end, MAX_LINES)
                if span and span not in ranges:
                    ranges.append(span)
            also = re.search(r"^ALSO:(.*)", reply, re.M | re.S)
            if singles is not None and also:
                for rel, start, _ in project.ranges(also.group(1)):
                    span = project.clip(rel, start, start)
                    if span and span not in singles:
                        singles.append(span)
                del singles[MAX_SINGLES:]
            return ranges[:MAX_RANGES], searched
        commands = COMMAND.findall(reply)[:MAX_COMMANDS]
        if not commands:
            break
        for kind, argument in commands:
            text, note = run(project, index, kind, argument)
            log.append(f"{kind}: {argument.strip()}\n{cut(text, RESULT_CHARS) or 'Nothing found.'}")
            if note:
                searched.append(note)
    return [], searched


def matched(ranges, searched):
    """Lines the searches matched that are not already in the ranges, within MATCH_CHARS."""
    def shown(line):
        hit = re.match(r"(.+?):(\d+)\| ", line)
        return hit and any(hit[1] == rel and start <= int(hit[2]) <= end for rel, start, end in ranges)

    groups = [[line for line in lines if not shown(line)] for _, lines in searched]
    groups = sorted((g for g in groups if g), key=lambda g: sum(map(len, g)))  # short ones first
    out, left = [], MATCH_CHARS
    for n, group in enumerate(groups):
        allowed = left // (len(groups) - n)
        for i, line in enumerate(group):
            if len(line) + 1 > allowed:
                out.append(f"({len(group) - i} more matching lines not shown)")
                break
            allowed -= len(line) + 1
            left -= len(line) + 1
            if line not in out:
                out.append(line)
    return out


def result(project, ranges, searched):
    """What the answering model reads. It may be cut at the end, so the chosen lines come first."""
    parts = ["The helper searched: " + "; ".join(note for note, _ in searched)] if searched else []
    parts += [f"=== {rel} ===\n{project.numbered(rel, s, e)}" for rel, s, e in ranges]
    if not ranges:
        parts.append("The helper found no matching lines.")
    lines = matched(ranges, searched)
    if lines:
        parts += ["Other lines its searches matched:"] + lines
    return "\n".join(parts)


def places(note, lines):
    """A search and how many of its matches are in which file."""
    counts = Counter(hit[1] for hit in (re.match(r"(.+?):\d+\| ", line) for line in lines) if hit)
    if not counts:
        return note
    named = ", ".join(f"{rel} {n}" for rel, n in counts.most_common(6))
    more = f", {len(counts) - 6} more files" if len(counts) > 6 else ""
    first = " among the first matches" if lines[-1].startswith("(more matches") else ""
    return f"{note}{first}: {named}{more}"


def marked_result(project, ranges, singles, searched, seen):
    """Like result(), but with only the matches Haiku marked and without lines Opus already has.

    `seen` is a set of (file, line) in front of Opus; what is shown here is added to it."""
    parts, repeated = [], []
    for rel, start, end in ranges:
        new = [n for n in range(start, end + 1) if (rel, n) not in seen]
        if len(new) < end - start + 1:
            repeated.append(f"{rel}:{start}-{end}")
        seen.update((rel, n) for n in new)
        if new:
            parts.append(f"=== {rel} ===\n" + "\n".join(f"{n}| {project.files[rel][n - 1]}" for n in new))
    for rel, n, _ in singles:
        if (rel, n) not in seen:
            seen.add((rel, n))
            parts.append(f"{rel}:{n}| {project.files[rel][n - 1].strip()[:300]}")
    if repeated:
        parts.append("(already on your notepad or in these results, so not repeated in full: "
                     + ", ".join(repeated) + ")")
    if not ranges and not singles:
        parts.append("The helper found no matching lines.")
    if searched:
        parts.append("The helper searched: " + "; ".join(places(*one) for one in searched))
    return "\n".join(parts)
