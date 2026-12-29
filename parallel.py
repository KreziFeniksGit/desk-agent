"""parallel: the files behind tasks that run next to each other. No model is called here.

Such a task works in its own copy of the project, outside it. What it changed is put into the
project later, line by line, and only if the project did not change the same lines meanwhile.
"""
import difflib
import hashlib
import os
import shutil
from pathlib import Path

import quotegate as q

LEFT_OUT = q.SKIP_DIRS          # history, installed packages and build output are not copied
MAX_COPY_FILES = 20_000
MAX_COPY_BYTES = 500_000_000


def copies():
    return Path(os.environ.get("DESK_AGENT_COPIES") or Path.home() / ".desk-agent" / "copies").resolve()


def place(root, ident):
    """Where the copy of a task is. Worked out, never read from a record that a project could bring."""
    name = os.path.normcase(str(root)).encode("utf-8")
    return copies() / f"{root.name}-{hashlib.sha256(name).hexdigest()[:8]}" / ident


def make(root, ident):
    """Copy the project. Returns the folders that were left out. ValueError if it cannot be copied."""
    target = place(root, ident)
    if target.is_relative_to(root) or root.is_relative_to(copies()):
        raise ValueError(f"The copies would be inside the project: {copies()}")
    folders, files, left, size = [], [], [], 0
    for folder, names, found in os.walk(root):
        rel = Path(folder).relative_to(root)
        folders.append(rel)
        for name in list(names):
            if name in LEFT_OUT or os.path.islink(os.path.join(folder, name)):
                names.remove(name)
                if name not in (".git", q.STATE_DIR, "__pycache__"):
                    left.append((rel / name).as_posix())
        for name in found:
            path = Path(folder) / name
            if name == ".git" or not path.is_file():  # as a file, .git points back at the project
                continue
            size += path.stat().st_size
            files.append(rel / name)
            if len(files) > MAX_COPY_FILES or size > MAX_COPY_BYTES:
                raise ValueError(f"The project is too big to copy (over {MAX_COPY_FILES} files or "
                                 f"{MAX_COPY_BYTES // 1_000_000} MB), so run this task after the other one.")
    try:
        for rel in folders:
            (target / rel).mkdir(parents=True, exist_ok=True)
        for rel in files:
            shutil.copy2(root / rel, target / rel)
    except BaseException:  # also when stopped by hand: no half a copy
        remove(target)
        raise
    return sorted(left)


def remove(path):
    """Delete a copy, and nothing that is not one."""
    path = Path(path).resolve()
    if path != copies() and path.is_relative_to(copies()):
        shutil.rmtree(path, ignore_errors=True)


def merge_lines(base, theirs, ours):
    """(both changes in one, whether both had added at the same place) or (None, False) if they
    changed the same lines. All three are the bytes of a file; base is what both started from."""
    if theirs == base or theirs == ours:
        return ours, False
    if ours == base:
        return theirs, False
    old = base.split(b"\n")

    def changes(data):
        new = data.split(b"\n")
        opcodes = difflib.SequenceMatcher(None, old, new, False).get_opcodes()
        return [(i1, i2, new[j1:j2]) for tag, i1, i2, j1, j2 in opcodes if tag != "equal"]

    kept, both = [], False
    # theirs comes first where both add at one place, and sorting keeps that order
    for start, end, lines in sorted(changes(theirs) + changes(ours), key=lambda one: one[:2]):
        if kept and start <= kept[-1][1]:
            first, last, added = kept[-1]
            if (start, end, lines) == (first, last, added):
                continue
            if not (start == end == first == last):
                return None, False
            kept[-1], both = (first, last, added + lines), True
        else:
            kept.append((start, end, lines))
    for start, end, lines in reversed(kept):
        old[start:end] = lines
    return b"\n".join(old), both
