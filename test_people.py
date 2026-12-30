"""Offline tests for working with a person: the models are faked, so these cost nothing."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agent
import people
from test_agent import CODE, Fake, edit

TO_12 = edit("LIMIT = 11", "LIMIT = 12")


class PeopleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "project"
        self.root.mkdir()
        self.app = self.root / "app.py"
        self.original = CODE.replace("\n", "\r\n").encode()
        self.app.write_bytes(self.original)

    def tearDown(self):
        self.tmp.cleanup()

    def main(self, *args, boss=(), tty=None):
        """Run the command line. tty: what a person types, or None if nobody is there."""
        fake, out, real = Fake(*boss), io.StringIO(), agent.run
        stdin = io.StringIO("" if tty is None else tty)
        stdin.isatty = lambda: tty is not None
        with mock.patch.object(sys, "argv", ["agent.py", *args, "--root", str(self.root)]), \
                mock.patch.object(sys, "stdin", stdin), contextlib.redirect_stdout(out), \
                mock.patch.object(agent, "run", lambda *a, **kw: real(*a, llm=fake, **kw)):
            self.code = agent.main()
        self.assertEqual(fake.boss, [])
        self.fake = fake
        return out.getvalue()

    def job(self):
        return people.pick(self.root)

    # ---- undo and what changed

    def test_undo_puts_everything_back(self):
        out = self.main("Make it 12", boss=[
            "SAY: raising the limit\n" + TO_12 + "\nCREATE: docs/new/a.md\n@@NEW\nhi\n@@END\n"
            "DONE: The limit is 12.\n- app.py: raised the limit, as asked\n- docs/new/a.md: explains it"])
        self.assertIn("Step 1: raising the limit", out)
        self.assertIn("- app.py (+1 -1): raised the limit, as asked", out)
        self.assertIn("- docs/new/a.md (new, +1 -0): explains it", out)
        self.assertEqual(out.count("raised the limit, as asked"), 1)
        self.assertIn("+LIMIT = 12", self.main("--diff"))
        self.assertIn("put back app.py", self.main("--undo"))
        self.assertEqual(self.app.read_bytes(), self.original)
        self.assertFalse((self.root / "docs").exists())
        self.assertIn("nothing to undo", self.main("--undo"))
        self.assertEqual(self.code, 1)

    def test_undo_warns_about_changes_made_since(self):
        self.main("x", boss=[TO_12 + "\nDONE: ok"])
        mine = self.app.read_bytes() + b"mine = 1\r\n"
        self.app.write_bytes(mine)
        self.assertIn("changed after the agent changed them", self.main("--undo"))
        self.assertEqual(self.app.read_bytes(), mine)
        self.main("--undo", "--force")
        self.assertEqual(self.app.read_bytes(), self.original)
        kept = self.job().backup.with_name(self.job().data["id"] + "-before-undo")
        self.assertEqual((kept / "app.py").read_bytes(), mine)

    def test_undo_warns_about_changes_the_user_made_while_it_worked(self):
        fake = Fake(TO_12, edit("LIMIT = 12", "LIMIT = 13"), "DONE: ok")

        def llm(model, system, prompt):
            if len(fake.boss) == 2:
                self.app.write_bytes(self.app.read_bytes() + b"mine = 1\r\n")
            return fake(model, system, prompt)
        agent.run(self.root, "x", llm=llm, job=people.Job.new(self.root, "x"))
        self.assertIn("mine", self.app.read_text())
        self.assertFalse(people.undo(self.root)[0])

    def test_undo_brings_back_a_file_that_was_deleted_and_made_again(self):
        script = "CHECK: python\n@@NEW\nimport os\nos.remove(r'%s')\n@@END" % self.app
        job = people.Job.new(self.root, "x")
        agent.run(self.root, "x", confirm=lambda c: True, job=job, llm=Fake(
            TO_12, script, "CREATE: app.py\n@@NEW\nnew\n@@END", "DONE: ok"))
        self.assertEqual(self.app.read_text(), "new\n")
        ok, said = people.undo(self.root)
        self.assertTrue(ok, said)
        self.assertEqual(self.app.read_bytes(), self.original)

    def test_files_that_a_command_changes_are_named(self):
        (self.root / "old.md").write_text("old\n")
        self.main("--rule", "never touch: old.md")
        script = "CHECK: python\n@@NEW\nopen('old.md', 'w').write('new')\nopen('made.md', 'w').write('x')\n@@END"
        job = people.Job.new(self.root, "x")
        fake = Fake(script, TO_12, "DONE: ok")
        agent.run(self.root, "x", confirm=lambda c: True, job=job, llm=fake)
        self.assertIn("changed while it ran: made.md, old.md", fake.prompts[1])
        self.assertIn("never to touch these. Tell them: old.md", fake.prompts[1])
        for said in (people.other_changes(job), people.undo(self.root)[1]):
            self.assertIn("as they are: made.md, old.md", said)
            self.assertIn("never to touch: old.md", said)

    def test_a_command_that_changes_nothing_is_not_mentioned(self):
        job = people.Job.new(self.root, "x")
        fake = Fake(TO_12 + "\nCHECK: python\n@@NEW\nprint(1)\n@@END", "DONE: ok")
        agent.run(self.root, "x", confirm=lambda c: True, job=job, llm=fake)
        self.assertNotIn("changed while it ran", fake.prompts[1])
        self.assertEqual(people.other_changes(job), "")

    def test_undo_twice_goes_back_two_jobs(self):
        self.main("one", boss=[TO_12 + "\nDONE: ok"])
        self.main("two", boss=[edit("LIMIT = 12", "LIMIT = 13") + "\nDONE: ok"])
        self.main("--undo")
        self.assertIn(b"LIMIT = 12", self.app.read_bytes())
        self.main("--undo")
        self.assertEqual(self.app.read_bytes(), self.original)

    def test_a_record_that_names_a_file_outside_the_project_is_not_followed(self):
        self.main("x", boss=[TO_12 + "\nDONE: ok"])
        outside = self.root.parent / "outside.txt"
        outside.write_text("keep")
        job = self.job()
        job.data["created"]["../outside.txt"] = people.digest(outside)
        job.write()
        self.assertFalse(people.undo(self.root, force=True)[0])
        self.assertTrue(outside.exists())

    # ---- questions and plans

    def test_a_question_waits_and_goes_on_from_where_it_was(self):
        out = self.main("Change the limit", "--test", "python -m unittest", boss=[
            "SAY: looking\nNOTE: limit is in app.py:1\nASK: To 12 or 13? I would take 12."])
        self.assertIn("A QUESTION FOR YOU:\nTo 12 or 13?", out)
        self.assertIn('--answer "YOUR ANSWER" --test "python -m unittest"', out)
        self.assertEqual(self.job().data["status"], "waiting")
        self.assertIn("To 12 or 13?", self.main("--status"))
        out = self.main("--answer", "12", boss=[TO_12 + "\nDONE: ok"])
        prompt = self.fake.prompts[0]
        for part in ("TASK: Change the limit", "To 12 or 13?", "User: 12", "limit is in app.py:1", "LIMIT = 11"):
            self.assertIn(part, prompt)
        self.assertIn("Step 2", out)
        self.assertIn("for the whole job", out)
        self.assertEqual(self.job().data["status"], "finished")
        self.main("--answer", "again")
        self.assertEqual(self.code, 1)

    def test_an_empty_input_is_nobody(self):
        with open(os.devnull) as nothing, mock.patch.object(sys, "stdin", nothing):
            self.assertFalse(agent.someone_there())

    def test_a_person_at_the_terminal_answers_at_once(self):
        self.main("Change it", boss=["ASK: 12 or 13?", TO_12 + "\nDONE: ok"], tty="12\n")
        self.assertIn("User: 12", self.fake.prompts[1])
        self.assertIn(b"LIMIT = 12", self.app.read_bytes())

    def test_nothing_is_changed_or_run_before_a_plan_is_agreed(self):
        out = self.main("Big", "--plan", boss=[TO_12, TO_12 + "\nPLAN: 1. raise the limit"])
        self.assertIn("THE PLAN, WAITING FOR YOUR OK:\n1. raise the limit", out)
        self.assertEqual(self.app.read_bytes(), self.original)
        self.assertIn("agree to a PLAN first", self.fake.prompts[1])
        self.main("--answer", "ok", boss=[TO_12 + "\nDONE: ok"])
        self.assertIn(b"LIMIT = 12", self.app.read_bytes())

    def test_questions_can_be_turned_off_and_are_limited(self):
        self.main("x", "--no-questions", boss=["ASK: which?", "DONE: took 12"])
        self.assertIn("take the likeliest", self.fake.prompts[1])
        self.main("y", boss=["ASK: a?", "ASK: b?", "ASK: c?", "ASK: d?", "DONE: ok"], tty="1\n2\n3\n4\n")
        self.assertIn("ASK was not put to the user", self.fake.prompts[4])

    def test_the_words_for_people_mean_nothing_without_a_job(self):
        result = agent.run(self.root, "x", llm=Fake("ASK: which one?"))
        self.assertEqual(result["report"], "ASK: which one?")
        self.assertFalse((self.root / ".quotegate" / "runs").exists())

    # ---- follow-ups

    def test_a_follow_up_knows_what_was_changed(self):
        for how in (("--session", "s"), ("--follow",)):
            with self.subTest(how):
                self.app.write_bytes(self.original)
                self.main("Raise the limit", "--session", "s", boss=[TO_12 + "\nDONE: ok"])
                self.main("no, 13 instead", *how, boss=["DONE: ok"])
                self.assertIn("Raise the limit", self.fake.prompts[0])
                self.assertIn("+LIMIT = 12", self.fake.prompts[0])

    def test_a_new_task_knows_nothing_of_the_last(self):
        self.main("Raise the limit", boss=[TO_12 + "\nDONE: ok"])
        self.main("other", boss=["DONE: ok"])
        self.assertNotIn("Raise the limit", self.fake.prompts[0])

    def test_a_follow_up_knows_of_an_undo(self):
        self.main("Raise the limit", boss=[TO_12 + "\nDONE: ok"])
        self.main("--undo")
        self.main("try again", "--follow", boss=["DONE: ok"])
        self.assertIn("The user undid its changes", self.fake.prompts[0])
        self.assertNotIn("+LIMIT = 12", self.fake.prompts[0])

    # ---- rules

    def test_rules_are_seen_and_never_touch_is_enforced(self):
        (self.root / ".github").mkdir()
        (self.root / ".github" / "a.yml").write_text("a: 1\n")
        self.main("--rule", "keep comments short")
        self.main("--rule", "never touch: app.py, .github/, *.sql")
        systems, fake = [], Fake(
            TO_12 + "\n" + edit("a: 1", "a: 2", ".github/a.yml") + "\nCREATE: db/x.SQL\n@@NEW\nx\n@@END\n"
            + edit("short", "long", "desk-rules.md"), "DONE: no")

        def llm(model, system, prompt):
            systems.append(system)
            return fake(model, system, prompt)
        result = agent.run(self.root, "x", llm=llm, job=people.Job.new(self.root, "x"))
        self.assertTrue(any("keep comments short" in system for system in systems))
        self.assertEqual(sum("refused" in line for line in result["log"]), 4, result["log"])
        self.assertEqual(self.app.read_bytes(), self.original)
        self.assertFalse((self.root / "db").exists())

    def test_the_guide_of_the_project_is_followed(self):
        (self.root / "AGENTS.md").write_text("Use tabs.\n")
        self.assertIn("Use tabs.", people.Job.new(self.root, "x").system())
        (self.root / "CLAUDE.md").write_text("Use spaces.\n" + "a long line\n" * 1000)
        system = people.Job.new(self.root, "x").system()
        self.assertIn("Use spaces.", system)
        self.assertNotIn("Use tabs.", system)
        self.assertIn("SHOW: CLAUDE.md has the rest", system)
        self.assertLess(len(system), 9000)

    # ---- steering, and going on after a stop

    def steer(self, *replies, **message):
        """Send a message during the first step."""
        job, fake = people.Job.new(self.root, "x"), Fake(*replies)

        def llm(model, system, prompt):
            answer = fake(model, system, prompt)
            if len(fake.prompts) == 1 and not job.inbox.exists():
                self.assertTrue(people.send(self.root, **message)[0])
            return answer
        return agent.run(self.root, "x", llm=llm, job=job), fake

    def test_a_message_is_read_before_it_finishes(self):
        result, fake = self.steer(TO_12 + "\nDONE: ok", "DONE: both", text="also do Y")
        self.assertIn("User: also do Y", fake.prompts[1])
        self.assertTrue(result["report"].startswith("both\n\nNoted by the program: "))

    def test_a_stop_keeps_the_work_and_it_can_go_on(self):
        result, fake = self.steer(TO_12 + "\nNOTE: half way", stop=True)
        self.assertFalse(result["finished"])
        self.assertEqual(self.job().data["status"], "stopped")
        self.main("--answer", "go on", boss=["DONE: ok"])
        self.assertIn("half way", self.fake.prompts[0])
        self.assertIn("LIMIT = 12", self.fake.prompts[0])
        self.assertIn("put back app.py", self.main("--undo"))
        self.assertEqual(self.app.read_bytes(), self.original)

    def test_a_stop_that_came_too_late_does_not_stop_the_next_run(self):
        self.steer("ASK: which?", stop=True)
        self.main("--answer", "that one", boss=["DONE: ok"])
        self.assertEqual(self.job().data["status"], "finished")

    def test_a_message_to_nobody_is_not_lost_in_silence(self):
        self.assertIn("nobody would read", self.main("--tell", "hello"))
        self.assertEqual(self.code, 1)

    def test_a_failed_step_can_go_on(self):
        def broken(model, system, prompt):
            if prompt.startswith("TASK"):
                raise RuntimeError("limit reached")
            return Fake()(model, system, prompt)
        result = agent.run(self.root, "x", llm=broken, job=people.Job.new(self.root, "x"))
        self.assertIn("limit reached", result["report"])
        self.main("--answer", "go on", boss=["DONE: ok"])
        self.assertIn("cut off", self.fake.prompts[0])

    def test_a_working_run_and_a_killed_one_are_told_apart(self):
        self.main("x", boss=[TO_12, "ASK: which?"])
        code = ("import sys, time; sys.dont_write_bytecode = True; import people\n"
                "job = people.pick(sys.argv[1]); print(job.resume('12'), flush=True); time.sleep(60)")
        other = subprocess.Popen([sys.executable, "-c", code, str(self.root)], stdout=subprocess.PIPE,
                                 cwd=Path(people.__file__).parent)
        try:
            self.assertEqual(other.stdout.readline().strip(), b"True")
            self.assertIn("(running)", self.main("--status"))
            self.assertIn("still working", self.main("--undo", "--force"))
            for args in (("--answer", "13"), ("another task",)):
                self.assertIn("already working in this project on: x", self.main(*args))
                self.assertEqual(self.code, 1)
            self.assertIn("reads that", self.main("--tell", "and Y"))
        finally:
            other.kill()
            other.communicate()
        self.assertIn("(cut off)", self.main("--status"))
        self.assertIn("nobody would read", self.main("--tell", "hello"))
        self.main("--answer", "go on", boss=["DONE: ok"])
        self.assertIn("User: and Y", self.fake.prompts[0])
        self.assertEqual(self.job().data["status"], "finished")
        self.assertEqual(list(people.folder(self.root).glob("runs/*.lock")), [])

    def test_a_job_killed_before_its_first_step_starts_over(self):
        people.Job.new(self.root, "x").lock.close()
        self.main("--answer", "go on", boss=["DONE: ok"])
        self.assertIn("TASK: x", self.fake.prompts[0])

    def test_the_report_can_be_read_again_and_older_jobs_are_listed(self):
        self.main("first task", boss=["DONE: one"])
        first = self.job().data["id"]
        self.main("second task", boss=[TO_12 + "\nDONE: The limit is 12."])
        out = self.main("--status")
        self.assertIn("Its report:\nThe limit is 12.", out)
        self.assertIn("Files it changed: app.py", out)
        self.assertIn(f"- {first} (finished): first task", out)
        out = self.main("--status", "--job", first)
        self.assertIn("Its report:\none", out)
        self.assertNotIn("second task", out)

    def test_an_unfinished_job_tells_what_it_noted(self):
        out = self.main("x", "--steps", "1", boss=["NOTE: the limit is in app.py\n" + TO_12])
        self.assertIn("Not finished: the 1 steps ran out.\nThe agent's last notes:\n- the limit is in app.py", out)
        self.assertIn('To go on: --answer "go on"', out)

    def test_a_broken_record_is_passed_over(self):
        self.main("x", boss=["DONE: ok"])
        (people.folder(self.root) / "runs" / "20990101-000000.json").write_text("{")
        self.assertIn("finished", self.main("--status"))
        json.loads(self.job().path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
