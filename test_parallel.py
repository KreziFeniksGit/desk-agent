"""Offline tests for working in parallel: the models are faked, so these cost nothing."""
import contextlib
import io
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import agent
import parallel
import people
import scout
from test_agent import CODE, Fake, edit, usage

BODY = CODE + "\n\ndef name():\n    return 'app'\n"
TO_12 = edit("LIMIT = 11", "LIMIT = 12")
TO_13 = edit("LIMIT = 11", "LIMIT = 13")
RENAME = edit("    return 'app'", "    return 'desk'")


class MergeLinesTest(unittest.TestCase):
    BASE = b"a\r\nb\r\nc\r\nd\r\ne\r\n"

    def test_changes_at_different_lines_are_both_kept(self):
        theirs, ours = self.BASE.replace(b"a", b"A"), self.BASE.replace(b"e", b"E\r\nE2")
        self.assertEqual(parallel.merge_lines(self.BASE, theirs, ours),
                         (b"A\r\nb\r\nc\r\nd\r\nE\r\nE2\r\n", False))

    def test_the_same_line_changed_twice_is_a_conflict_unless_it_is_the_same_change(self):
        theirs, ours = self.BASE.replace(b"c", b"1"), self.BASE.replace(b"c", b"2")
        self.assertIsNone(parallel.merge_lines(self.BASE, theirs, ours)[0])
        same = self.BASE.replace(b"c", b"1").replace(b"e", b"E")
        self.assertEqual(parallel.merge_lines(self.BASE, theirs, same)[0], same)

    def test_lines_next_to_each_other_are_a_conflict(self):
        theirs, ours = self.BASE.replace(b"b", b"B"), self.BASE.replace(b"c", b"C")
        self.assertIsNone(parallel.merge_lines(self.BASE, theirs, ours)[0])

    def test_two_additions_at_the_end_are_both_kept_and_reported(self):
        self.assertEqual(parallel.merge_lines(self.BASE, self.BASE + b"x\r\n", self.BASE + b"y\r\n"),
                         (self.BASE + b"x\r\ny\r\n", True))


class SideBySideTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "app.py").write_text("".join(f"line{n} = {n}\n" for n in range(1, 41)))

    def tearDown(self):
        self.tmp.cleanup()

    def test_searches_of_one_step_run_at_once_and_are_reported_in_order(self):
        meet, boss = threading.Barrier(3, timeout=10), Fake(
            "FIND: first thing\nFIND: second thing\nFIND: third thing", "DONE: ok")

        def llm(model, system, prompt):
            if system != scout.SYSTEM:
                return boss(model, system, prompt)
            if "NEEDED: x" in prompt:  # the search for the task itself, before the first step
                return "LINES: none", usage()
            meet.wait()  # breaks unless all three searches are waiting for Haiku together
            word = next(word for word in ("first", "second", "third") if f"{word} thing" in prompt)
            time.sleep({"first": 0.2, "second": 0.1, "third": 0}[word])
            line = {"first": 1, "second": 20, "third": 40}[word]
            return f"LINES: app.py:{line}-{line}", usage()

        result = agent.run(self.root, "x", llm=llm, confirm=lambda command: True)
        self.assertTrue(result["finished"])
        seen = boss.prompts[1]
        self.assertNotIn("did not answer", seen)
        places = [seen.index(f"SEARCH: {word} thing") for word in ("first", "second", "third")]
        self.assertEqual(places, sorted(places))
        self.assertEqual(result["usage"]["calls"], 6)


class CopyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve() / "project"
        self.root.mkdir()
        self.app = self.root / "app.py"
        self.original = BODY.replace("\n", "\r\n").encode()
        self.app.write_bytes(self.original)
        self.env = mock.patch.dict(os.environ, {"DESK_AGENT_COPIES": str(Path(self.tmp.name) / "copies")})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def main(self, *args, boss=()):
        """Run the command line with a faked model and nobody at the keyboard."""
        fake, out, real = Fake(*boss), io.StringIO(), agent.run
        stdin = io.StringIO("")
        stdin.isatty = lambda: False
        with mock.patch.object(sys, "argv", ["agent.py", *args, "--root", str(self.root)]), \
                mock.patch.object(sys, "stdin", stdin), contextlib.redirect_stdout(out), \
                mock.patch.object(agent, "run", lambda *a, **kw: real(*a, llm=fake, **kw)):
            self.code = agent.main()
        self.assertEqual(fake.boss, [])
        self.fake = fake
        return out.getvalue()

    def job(self, task):
        return next(job for job in people.jobs(self.root) if job.data["task"] == task)

    def apart(self, task, reply):
        return self.main(task, "--parallel", boss=[reply + "\nDONE: ok"])

    def text(self):
        return self.app.read_bytes().decode().replace("\r\n", "\n")

    # ---- the copy

    def test_a_copy_leaves_out_history_and_packages_but_keeps_other_files(self):
        for name in (".git/HEAD", "node_modules/x/index.js", ".env", "deep/more.py"):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text("x")
        self.assertEqual(parallel.make(self.root, "one"), ["node_modules"])
        copy = parallel.place(self.root, "one")
        self.assertEqual(sorted(path.relative_to(copy).as_posix() for path in copy.rglob("*")
                                if path.is_file()), [".env", "app.py", "deep/more.py"])

    def test_a_project_too_big_to_copy_is_refused_and_leaves_nothing(self):
        with mock.patch.object(parallel, "MAX_COPY_BYTES", 10):
            out = self.main("Raise", "--parallel")
        self.assertEqual(self.code, 1)
        self.assertIn("too big to copy", out)
        self.assertEqual(people.jobs(self.root), [])

    def test_only_folders_of_copies_are_ever_deleted(self):
        parallel.remove(self.root)
        self.assertTrue(self.app.exists())

    # ---- running and merging

    def test_the_project_stays_as_it_was_until_the_merge(self):
        out = self.apart("Raise", TO_12)
        self.assertIn("not yet in the project", out)
        self.assertEqual(self.app.read_bytes(), self.original)
        self.assertIn("finished, not merged", self.main("--status"))
        self.assertIn("+LIMIT = 12", self.main("--diff"))
        self.assertIn("nothing to undo", self.main("--undo"))
        ident = self.job("Raise").data["id"]
        self.assertIn("not in the project yet", self.main("--undo", "--job", ident))
        self.assertIn("Merged: app.py", self.main("--merge"))
        self.assertEqual(self.code, 0)
        self.assertEqual(self.app.read_bytes(), self.original.replace(b"11", b"12"))
        self.assertFalse(parallel.place(self.root, ident).exists())
        self.assertIn("+LIMIT = 12", self.main("--diff"))
        self.main("--undo")
        self.assertEqual(self.app.read_bytes(), self.original)

    def test_two_tasks_in_one_file_are_put_together_and_can_be_taken_back_one_by_one(self):
        self.apart("Raise", TO_12)
        self.apart("Rename", RENAME)
        self.assertIn("OTHER TASKS ARE CHANGING", self.fake.prompts[0])
        self.assertIn('app.py: for the task "Raise"', self.fake.prompts[0])
        out = self.main("--merge")
        self.assertEqual(out.count("Merged: app.py"), 2)
        self.assertEqual(self.text(), BODY.replace("11", "12").replace("'app'", "'desk'"))
        self.main("--undo", "--job", self.job("Rename").data["id"])
        self.assertEqual(self.text(), BODY.replace("11", "12"))

    def test_the_same_line_changed_by_two_tasks_is_not_merged(self):
        self.apart("Twelve", TO_12)
        self.apart("Thirteen", TO_13)
        out = self.main("--merge")
        self.assertEqual(self.code, 1)
        self.assertIn("the same lines were changed", out)
        self.assertEqual(self.text(), BODY.replace("11", "12"))
        self.assertIn("finished, not merged", self.main("--status", "--job", self.job("Thirteen").data["id"]))
        ident = self.job("Thirteen").data["id"]
        self.assertIn("Thrown away", self.main("--discard", "--job", ident))
        self.assertFalse(parallel.place(self.root, ident).exists())
        self.assertIn("discarded", self.main("--status", "--job", ident))

    def test_a_change_you_made_meanwhile_is_kept(self):
        self.apart("Raise", TO_12)
        self.app.write_bytes(self.original.replace(b"'app'", b"'mine'"))
        self.main("--merge")
        self.assertEqual(self.text(), BODY.replace("11", "12").replace("'app'", "'mine'"))
        self.main("--undo")
        self.assertEqual(self.text(), BODY.replace("'app'", "'mine'"))

    def test_new_files_arrive_with_the_merge_and_another_of_that_name_stops_it(self):
        self.apart("Add", "CREATE: lib/new.py\n@@NEW\nX = 1\n@@END")
        self.assertFalse((self.root / "lib").exists())
        (self.root / "lib").mkdir()
        (self.root / "lib" / "new.py").write_text("X = 2\n")
        self.assertIn("another file of that name", self.main("--merge"))
        (self.root / "lib" / "new.py").unlink()
        (self.root / "lib").rmdir()
        self.assertIn("Merged: lib/new.py", self.main("--merge"))
        self.main("--undo")
        self.assertFalse((self.root / "lib").exists())

    def test_a_merge_that_cannot_write_changes_nothing_and_can_be_run_again(self):
        (self.root / "b.py").write_bytes(b"B = 1\n")
        self.apart("Both", TO_12 + "\n" + edit("B = 1", "B = 2", "b.py"))
        self.app.write_bytes(self.original.replace(b"'app'", b"'mine'"))
        real = Path.write_bytes

        def locked(path, data):
            if path == self.root / "b.py" and data == b"B = 2\n":
                raise PermissionError("in use")
            return real(path, data)

        with mock.patch.object(Path, "write_bytes", locked):
            self.assertIn("Nothing of it was merged: in use", self.main("--merge"))
        self.assertEqual(self.text(), BODY.replace("'app'", "'mine'"))
        self.assertEqual((self.root / "b.py").read_bytes(), b"B = 1\n")
        self.assertIn("Merged: app.py, b.py", self.main("--merge"))
        self.assertEqual(self.text(), BODY.replace("11", "12").replace("'app'", "'mine'"))

    def test_the_test_runs_after_merging_and_a_failure_is_said(self):
        self.apart("Raise", TO_12)
        out = self.main("--merge", "--test", f'"{sys.executable}" -c "raise SystemExit(3)"')
        self.assertIn("FAILED", out)
        self.assertEqual(self.code, 1)

    # ---- at the same time

    def test_a_working_task_blocks_a_second_one_in_the_project_but_not_a_parallel_one(self):
        held = people.Job.new(self.root, "long one")
        try:
            self.assertIn("--parallel", self.main("another"))
            self.assertEqual(self.code, 1)
            self.apart("Raise", TO_12)
            self.assertIn("Merge when the agent has finished", self.main("--merge"))
        finally:
            held.release()

    def test_a_parallel_task_does_not_block_and_is_named_when_several_work(self):
        first = people.Job.new(self.root, "one", copy=True)
        second = people.Job.new(self.root, "two", copy=True)
        try:
            self.assertNotEqual(first.data["id"], second.data["id"])
            self.assertIsNone(people.busy(self.root))
            self.assertIn("add --job", self.main("--tell", "hello"))
            self.assertIn("still working", self.main("--discard", "--job", first.data["id"]))
        finally:
            first.release()
            second.release()

    def test_two_tasks_really_run_at_the_same_time(self):
        meet, results = threading.Barrier(2, timeout=10), {}

        def work(task, change, job):
            boss = Fake(change + "\nDONE: ok")

            def llm(model, system, prompt):
                meet.wait()  # breaks unless both are at their first step together
                return boss(model, system, prompt)
            try:
                results[task] = agent.run(self.root, task, llm=llm, confirm=lambda c: True, job=job)
            finally:
                job.release()

        threads = [threading.Thread(target=work, args=(task, change, people.Job.new(self.root, task,
                                                                                    copy=True)))
                   for task, change in (("Raise", TO_12), ("Rename", RENAME))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual([results[task]["finished"] for task in ("Raise", "Rename")], [True, True])
        self.assertTrue(people.merge(self.root)[0])
        self.assertEqual(self.text(), BODY.replace("11", "12").replace("'app'", "'desk'"))

    def test_a_question_in_a_parallel_task_is_answered_in_its_copy(self):
        out = self.main("Raise", "--parallel", boss=["ASK: 12 or 13?"])
        ident = self.job("Raise").data["id"]
        self.assertIn(f'--answer "YOUR ANSWER" --job {ident}', out)
        self.main("--answer", "12", "--job", ident, boss=[TO_12 + "\nDONE: ok"])
        self.assertEqual(self.app.read_bytes(), self.original)
        self.main("--merge")
        self.assertIn("LIMIT = 12", self.text())


if __name__ == "__main__":
    unittest.main()
