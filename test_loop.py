"""Offline tests: the models are faked, so these cost nothing."""
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agent
import loop
import quotegate as q
import scout

HEADER = "#define SLOTS 11\nstatic const int LPF_MAX = 640;\nint convert(int i, float f);\n"
CODE = """#include "a.h"
// SLOTS = 8
bool saveSlot(int slot)
{
  if (slot < 1 || slot > SLOTS) return false;
  convert(slot, 1.0f);
  return true;
}
"""


def usage(tokens=100):
    return {"calls": 1, "turns": 1, "cost": 0.001, "input": tokens, "output": 10}


class Fake:
    def __init__(self, boss, lines="LINES: b.cpp:2-5"):
        self.boss, self.lines, self.prompts = list(boss), lines, []

    def __call__(self, model, system, prompt, talk=None):
        if system == q.SELECTOR_SYSTEM:
            return "PICK: 1, 2", usage()
        if system == loop.WORKER_SYSTEM:
            return self.lines, usage()
        self.prompts.append(prompt)
        return self.boss.pop(0), usage(500 * len(self.prompts))


class Scout:
    """Fake Haiku that searches, then points; fake Opus that records what it reads."""

    def __init__(self, boss, helper, checks=()):
        self.boss, self.helper, self.prompts, self.seen, self.systems = list(boss), list(helper), [], [], []
        self.checks, self.checked = list(checks), []

    def __call__(self, model, system, prompt, talk=None):
        if system == loop.CHECK_SYSTEM:
            self.checked.append(prompt)
            return self.checks.pop(0) if self.checks else "MISSING: none\nMEMORY: none", usage()
        if system in (scout.SYSTEM, scout.MARKING_SYSTEM):
            self.seen.append(prompt)
            return self.helper.pop(0), usage()
        self.systems.append(system)
        self.prompts.append(prompt)
        return self.boss.pop(0), usage()


class LoopTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "a.h").write_text(HEADER, encoding="utf-8")
        (self.root / "b.cpp").write_text(CODE, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_index_finds_definitions_not_declarations(self):
        project = loop.Project(self.root)
        self.assertEqual(project.constants["SLOTS"], [("a.h", 1)])
        self.assertEqual(project.constants["LPF_MAX"], [("a.h", 2)])
        self.assertIn("saveSlot", project.functions)
        self.assertNotIn("convert", project.functions)

    def test_old_comment_arrives_with_the_real_definition(self):
        fake = Fake(["ANSWER: 11"])
        loop.ask(self.root, "How many slots?", llm=fake, memory=False)
        self.assertIn("2| // SLOTS = 8", fake.prompts[0])
        self.assertIn("a.h:1| #define SLOTS 11", fake.prompts[0])

    def test_missing_function_is_reported_by_code(self):
        fake = Fake(["ANSWER: no body"])
        loop.ask(self.root, "What does convert() do?", llm=fake, memory=False)
        self.assertIn("convert: code found no definition of it", fake.prompts[0])

    def test_code_that_exists_is_never_called_missing(self):
        sources = {
            "a.py": "class A:\n    async def saveSlot(self):\n        pass\n",
            "b.py": "class saveSlot(Base):\n    pass\n",
            "A.java": "class A {\n  @Override public List<String> saveSlot(int a) throws E {\n  }\n}\n",
            "a.cs": "class A {\n  public async Task<int> saveSlot(int a)\n  {\n  }\n}\n",
            "a.ts": "class A {\n  async saveSlot(a: number): Promise<void> {\n  }\n}\n",
            "b.ts": "export const saveSlot = async (a: number) => {\n}\n",
            "a.js": "module.exports.saveSlot = function (a) {\n}\n",
            "a.go": "func (s *S) saveSlot(a int) error {\n}\n",
            "a.rs": "impl A {\n    pub(crate) async fn saveSlot(&self) {\n    }\n}\n",
            "a.cpp": "bool A::saveSlot(\n" + "  int a,\n" * 9 + "  int b)\n{\n}\n",
            "a.hpp": "struct A {\n  int saveSlot(int a) const {\n  }\n};\n",
            "a.html": "<script>\nfunction saveSlot(a) {\n}\n</script>\n",
            "b.html": "<script>\n  const saveSlot = async (a) => {\n  };\n</script>\n",
        }
        for name, source in sources.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                (Path(folder) / name).write_text(source, encoding="utf-8")
                line = 1 + source[:source.index("saveSlot")].count("\n")
                self.assertEqual(loop.Project(folder).about_names("saveSlot"),
                                 [f"- saveSlot: defined at {name}:{line}"])

    def test_calls_and_declarations_are_not_definitions(self):
        sources = {"a.cpp": "int saveSlot(int a);\nvoid f() {\n  if (saveSlot(1)) {\n  }\n  return saveSlot(2);\n}\n",
                   "a.ts": "saveSlot('x', () => {\n});\nconst y = saveSlot(1);\n",
                   "a.py": "x = saveSlot(1)\n# class saveSlot is gone\n"}
        for name, source in sources.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                (Path(folder) / name).write_text(source, encoding="utf-8")
                self.assertIn("code found no definition", loop.Project(folder).about_names("saveSlot")[0])

    def test_unsearched_files_make_the_missing_note_careful(self):
        (self.root / "password_policy.py").write_text("def convert():\n    pass\n", encoding="utf-8")
        note = loop.Project(self.root).about_names("convert()")[0]
        self.assertIn("1 code file(s) could not be searched", note)

    def test_missing_note_never_claims_certainty(self):
        note = loop.Project(self.root).about_names("convert()")[0]
        self.assertIn("may still exist", note)
        self.assertNotIn("do not search", note)

    def test_part_of_a_name_is_not_a_name(self):
        (self.root / "c.cpp").write_text("void f() {\n  do {\n  } while (0);\n}\n", encoding="utf-8")
        self.assertEqual(loop.Project(self.root).about_names("do performRedo()"), [])

    def test_strict_mode_has_no_show_and_keeps_only_what_it_saw(self):
        fake = Scout(["SHOW: a.h:1-1\nKEEP: a.h:1-1", "ANSWER: done"], ["LINES: none"])
        result = loop.ask(self.root, "How many slots?", llm=fake, memory=False, strict=True)
        self.assertNotIn("\nSHOW:", loop.STRICT_SYSTEM)
        self.assertIn("Not available. Ask for it with FIND.", fake.prompts[1])
        self.assertEqual(result["answer"], "done")

    def strict(self, fake, question="How many slots?", session=None):
        return loop.ask(self.root, question, llm=fake, memory=False, strict=True, session=session)

    def test_strict_shows_marked_matches_and_counts_the_rest(self):
        fake = Scout(["ANSWER: 11"], ["GREP: SLOTS|convert", "LINES: a.h:1-1\nALSO: b.cpp:5, b.cpp:999"])
        self.strict(fake)
        self.assertIn("1| #define SLOTS 11", fake.prompts[0])
        self.assertIn("b.cpp:5| if (slot < 1", fake.prompts[0])
        self.assertNotIn("convert(slot, 1.0f)", fake.prompts[0])
        self.assertIn("GREP SLOTS|convert (5 matches): b.cpp 3, a.h 2", fake.prompts[0])

    def test_a_gap_is_filled_before_opus_is_called(self):
        fake = Scout(["ANSWER: 11"], ["LINES: b.cpp:2-2", "LINES: a.h:1-1"],
                     ["MISSING: where SLOTS is set in a.h\nMEMORY: none"])
        result = self.strict(fake)
        self.assertEqual((len(fake.prompts), result["boss"]["calls"], result["worker"]["calls"]), (1, 1, 3))
        self.assertIn("NEEDED: where SLOTS is set in a.h", fake.seen[1])
        self.assertIn("1| #define SLOTS 11", fake.prompts[0])
        self.assertEqual(result["trace"][0]["added"], "where SLOTS is set in a.h")

    def test_an_odd_check_reply_changes_nothing(self):
        for reply in ("", "Looks fine to me.", "MISSING: None.\nMEMORY: M99, M0", "MISSING:\nMEMORY: x"):
            with self.subTest(reply):
                fake = Scout(["ANSWER: 11"], ["LINES: a.h:1-1"], [reply])
                self.assertEqual(self.strict(fake, session=loop.Memory())["answer"], "11")
                self.assertEqual(len(fake.seen), 1)

    def test_lines_on_the_notepad_are_not_sent_again_but_can_be_kept(self):
        fake = Scout(["KEEP: b.cpp:3-5\nFIND: the rest", "KEEP: b.cpp:4-7\nKEEP: a.h:3\nFIND: more",
                      "ANSWER: done"], ["LINES: b.cpp:3-5", "LINES: b.cpp:3-8", "LINES: none"])
        self.strict(fake)
        self.assertEqual(fake.prompts[1].count("if (slot < 1"), 1)
        self.assertIn("not repeated in full: b.cpp:3-8", fake.prompts[1])
        self.assertIn("6|   convert(slot, 1.0f);", fake.prompts[1])
        self.assertIn("--- b.cpp\n4| {\n5|", fake.prompts[2])      # half notepad, half results
        self.assertIn("NOT KEPT: a.h:3-3", fake.prompts[2])         # never shown

    def test_strict_session_shows_the_last_answer_and_the_notes_haiku_picked(self):
        session = loop.Memory()
        session.add("Old question", "old answer", ["the wheel is red", "the door is blue"], [])
        session.add("Last question", "x" * 5000, ["last note"], [])
        fake = Scout(["FIND: b", "ANSWER: ok"], ["LINES: none"] * 2,
                     ["MISSING: none\nMEMORY: M3", "MISSING: none\nMEMORY: none"])
        self.strict(fake, "What is it?", session)
        self.assertIn("M2. note: the wheel is red\nM3. note: the door is blue", fake.checked[0])
        for prompt in fake.prompts:  # what was picked stays for the later steps
            self.assertIn("Q: Last question", prompt)
            self.assertIn("the door is blue", prompt)
            self.assertNotIn("the wheel is red", prompt)
            self.assertLess(prompt.index("QUESTION: "), loop.LAST_CHARS + loop.PICKED_CHARS + 60)

    def test_notes_are_found_by_words_if_haiku_picks_none_by_mistake(self):
        session = loop.Memory()
        session.add("Where?", "here", ["watchdog timeout is ten seconds", "the door is blue"], [])
        session.add("Last", "y", [], [])
        fake = Scout(["ANSWER: ok"], ["LINES: none"], ["no idea"])
        self.strict(fake, "What sets the watchdog timeout?", session)
        self.assertIn("ten seconds", fake.prompts[0])
        self.assertNotIn("door", fake.prompts[0])

    def test_notes_listed_for_haiku_are_limited_and_keep_the_matching_ones(self):
        session = loop.Memory()
        session.add("Where?", "here", ["watchdog timeout is ten seconds"], [])
        for i in range(200):
            session.add(f"Question {i}", "z" * 300, [], [])
        items = session.items("watchdog timeout")
        self.assertLessEqual(sum(map(len, items.values())), loop.LISTED_CHARS)
        self.assertIn("ten seconds", items[2])
        self.assertIn("Question 199", list(items.values())[-1])

    def test_a_session_carries_what_was_written_down(self):
        path = self.root / "memory" / "s.json"
        first = Fake(["NOTE: SLOTS is 11 at a.h:1\nANSWER: eleven"])
        loop.ask(self.root, "How many slots?", llm=first, memory=False, session=loop.Memory(path))
        second = Fake(["ANSWER: yes"])
        loop.ask(self.root, "Is that a constant?", llm=second, memory=False, session=loop.Memory(path))
        self.assertNotIn("EARLIER IN THIS SESSION", first.prompts[0])
        for text in ("Q: How many slots?", "A: eleven", "note: SLOTS is 11 at a.h:1"):
            self.assertIn(text, second.prompts[0])

    def test_old_entries_are_found_again_by_their_words(self):
        session = loop.Memory()
        session.add("Where is the watchdog timeout set?", "watchdog.py:4, ten seconds", [], [])
        for i in range(12):
            session.add(f"Question {i}", "x" * 400, [], [])
        earlier, older = session.recent()
        self.assertNotIn("watchdog", earlier)
        self.assertLessEqual(len(earlier), loop.MEMORY_CHARS + 20)
        self.assertIn("ten seconds", session.recall("watchdog timeout value", older)[0])

    def test_scout_lines_come_before_other_matches(self):
        (self.root / "m.py").write_text("\n".join(f"picked{n}" for n in range(60)), encoding="utf-8")
        project = loop.Project(self.root)
        grep = ("GREP x (60 matches)", [f"b.cpp:{n}| " + "x" * 150 for n in range(60)])
        text = loop.fit(scout.result(project, [("m.py", 1, 60)], [grep]), 5333)
        self.assertIn("60| picked59", text)
        self.assertIn("b.cpp:0| x", text)
        self.assertIn("cut off here", text)

    def test_scout_always_sees_its_newest_results(self):
        log = [f"entry{n} " + "x" * 400 for n in range(5)]
        text = scout.recent(log, 1000)
        self.assertIn("(3 older result(s) left out", text)
        self.assertLess(text.index("entry3"), text.index("entry4"))
        self.assertNotIn("entry2", text)
        self.assertEqual(scout.recent(log, 9999), "\n\n".join(log))

    def test_paths_and_lists_of_ranges_are_understood(self):
        for name in ("app/[id]/page.tsx", "app/(shop)/page.tsx", "my file.py"):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text("x\n" * 40, encoding="utf-8")
        project = loop.Project(self.root)
        for text, expected in {
            "app/[id]/page.tsx:1-20": [("app/[id]/page.tsx", 1, 20)],
            "app/(shop)/page.tsx:1-20": [("app/(shop)/page.tsx", 1, 20)],
            "LINES: my file.py:1-2, `b.cpp:3`": [("my file.py", 1, 2), ("b.cpp", 3, 3)],
            "b.cpp:3-4, 6-7, a.h:1": [("b.cpp", 3, 4), ("b.cpp", 6, 7), ("a.h", 1, 1)],
            "see .\\b.cpp:3-4 and (a.h:1-2)": [("b.cpp", 3, 4), ("a.h", 1, 2)],
            "none": [],
        }.items():
            with self.subTest(text):
                self.assertEqual(project.ranges(text), expected)

    def test_show_says_why_there_is_nothing(self):
        (self.root / "password.py").write_text("x = 1\n", encoding="utf-8")
        text = loop.Project(self.root).show_all(
            "src/b.cpp:1-3, b.cpp:900-901, password.py:1-1, ../x.py:1-2")[1]
        self.assertIn("src/b.cpp:1-3: no such file; did you mean b.cpp?", text)
        self.assertIn("b.cpp:900-901: the file has only 9 lines", text)
        self.assertIn("password.py:1-1: this file is not searched", text)
        self.assertIn("../x.py:1-2: no such file", text)

    def test_lines_that_were_not_kept_are_reported(self):
        (self.root / "k.py").write_text("\n".join(f"line {n} " + "y" * 60 for n in range(1, 200)), encoding="utf-8")
        fake = Fake(["KEEP: k.py:1-35\nFIND: a", "KEEP: k.py:100-125\nFIND: b", "FIND: c", "ANSWER: x"])
        loop.ask(self.root, "q", llm=fake, memory=False)
        self.assertIn("NOT KEPT: k.py:31-35: one KEEP range holds at most 30 lines", fake.prompts[1])
        self.assertIn("NOT KEPT: k.py:100-125: the notepad is full", fake.prompts[2])
        self.assertNotIn("NOT KEPT", fake.prompts[3])

    def test_constants_outside_c_are_found(self):
        for name, line in {"a.py": "MAX_SLOTS: int = 11", "a.ts": "export const MAX_SLOTS = 11;",
                           "a.rs": "pub const MAX_SLOTS: u32 = 11;", "a.go": "const MAX_SLOTS = 11",
                           "A.java": "  public static final int MAX_SLOTS = 11;"}.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                (Path(folder) / name).write_text(f"{line}\nif MAX_SLOTS == 3 {{}}\n", encoding="utf-8")
                self.assertEqual(loop.Project(folder).constants["MAX_SLOTS"], [(name, 1)])

    def test_local_constants_stay_in_their_place(self):
        (self.root / "c.cpp").write_text("void f() {\n  const int rows = 6;\n  use(rows);\n}\n"
                                         "void g() {\n  const int rows = 9;\n  use(rows);\n}\n", encoding="utf-8")
        (self.root / "d.cpp").write_text("void h(int rows) {\n  use(rows);\n}\n", encoding="utf-8")
        project = loop.Project(self.root)
        self.assertEqual(project.definitions_for([("c.cpp", 7, 7)]), ["c.cpp:6| const int rows = 9;"])
        self.assertEqual(project.definitions_for([("d.cpp", 2, 2)]), [])

    def test_a_big_project_does_not_list_every_chunk(self):
        for n in range(30):
            (self.root / f"f{n}.py").write_text(f"slots_{n} = 1\n", encoding="utf-8")
        prompts = []

        def llm(model, system, prompt):
            prompts.append(prompt)
            return "PICK: 1" if system == q.SELECTOR_SYSTEM else "LINES: none", usage()
        with mock.patch.object(loop, "MAX_LISTED", 10):
            loop.lookup(loop.Project(self.root), "slots", [], llm, [])
        listed = prompts[0].split("ALL CHUNKS")[1].split("KEYWORD MATCHES")[0]
        self.assertEqual(len(listed.strip().splitlines()) - 1, 10)

    def test_only_kept_lines_and_notes_carry_over(self):
        fake = Fake(["KEEP: b.cpp:3-4\nNOTE: check the limit\nFIND: LPF_MAX", "ANSWER: done"])
        result = loop.ask(self.root, "How many slots?", llm=fake, memory=False)
        second = fake.prompts[1].split("RESULTS:")[0]
        self.assertIn("3| bool saveSlot(int slot)", second)
        self.assertIn("note: check the limit", second)
        self.assertNotIn("// SLOTS = 8", second)
        self.assertEqual((result["answer"], result["steps"]), ("done", 2))
        self.assertEqual(result["boss"]["max_input"], 1000)

    def test_last_step_is_told_to_answer_and_loop_stops(self):
        fake = Fake(["FIND: x"] * 4)
        result = loop.ask(self.root, "How many slots?", llm=fake, memory=False)
        self.assertEqual((result["steps"], result["answer"]), (4, "No answer."))
        self.assertIn("This is your last step", fake.prompts[-1])

    def test_show_copies_lines_without_the_helper(self):
        fake = Fake(["SHOW: a.h:2-2", "ANSWER: ok"], lines="LINES: none")
        result = loop.ask(self.root, "How many slots?", llm=fake, memory=False)
        self.assertIn("2| static const int LPF_MAX = 640;", fake.prompts[1])
        self.assertEqual(result["worker"]["calls"], 2)

    def test_show_gives_long_ranges_and_says_when_it_cuts(self):
        (self.root / "long.py").write_text("\n".join(f"x{n} = {n}" for n in range(1, 301)), encoding="utf-8")
        fake = Fake(["SHOW: long.py:1-100", "SHOW: long.py:1-300", "ANSWER: ok"], lines="LINES: none")
        loop.ask(self.root, "How many slots?", llm=fake, memory=False)
        self.assertIn("100| x100 = 100", fake.prompts[1])
        self.assertNotIn("cut off", fake.prompts[1])
        self.assertIn("150| x150 = 150", fake.prompts[2])
        self.assertNotIn("151| x151", fake.prompts[2])
        self.assertIn("the rest is long.py:151-300", fake.prompts[2])

    def test_short_results_leave_room_for_long_ones(self):
        self.assertEqual(loop.share([100, 9000, 9000], 6000), [100, 2950, 2950])
        self.assertTrue(loop.fit("aaaa\nbbbb", 7).startswith("aaaa\n(cut off"))

    def test_only_calls_without_tools_turn_the_cache_off(self):
        done = mock.Mock(stdout='{"result": "ok"}')
        with mock.patch.object(q.subprocess, "run", return_value=done) as run:
            q.call_claude("m", "s", "p")
            q.call_claude("m", "s", "p", tools="Read")
        self.assertEqual(run.call_args_list[0].kwargs["env"]["DISABLE_PROMPT_CACHING"], "1")
        self.assertIsNone(run.call_args_list[1].kwargs["env"])

    def test_a_conversation_goes_on_and_only_its_new_cost_counts(self):
        def said(cost, tokens):
            return mock.Mock(stdout=json.dumps({
                "result": "ok", "session_id": "abc", "total_cost_usd": cost, "usage": {"input_tokens": 70},
                "modelUsage": {"m": {"inputTokens": tokens, "outputTokens": 1}}}))
        talk = q.Talk()
        self.addCleanup(talk.close)
        with mock.patch.object(q.subprocess, "run", side_effect=[said(1.0, 100), said(1.25, 130)]) as run:
            q.call_claude("m", "s", "p", talk=talk)
            usage = q.call_claude("m", "s", "p", talk=talk)[1]
        first, second = run.call_args_list
        self.assertNotIn("--resume", first.args[0])
        self.assertNotIn("--no-session-persistence", first.args[0])
        self.assertEqual(second.args[0][-2:], ["--resume", "abc"])
        self.assertEqual(first.kwargs["cwd"], second.kwargs["cwd"])
        self.assertNotIn("DISABLE_PROMPT_CACHING", second.kwargs["env"])
        self.assertEqual((usage["cost"], usage["input"], talk.size), (0.25, 30, 70))

    def test_closing_a_conversation_removes_its_file_and_no_other(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(q.os.environ, CLAUDE_CONFIG_DIR=home):
            talk = q.Talk()
            mine = Path(home, "projects", "C--Temp-" + re.sub(r"\W|_", "-", Path(talk.folder).name))
            other = Path(home, "projects", "C--work")
            mine.mkdir(parents=True), other.mkdir()
            talk.close()
            self.assertEqual((mine.exists(), other.exists(), Path(talk.folder).exists()), (False, True, False))

    def test_scout_searches_then_code_copies_its_lines(self):
        fake = Scout(["ANSWER: ok"], ["GREP: saveSlot\nGREP: eraseSlot", "I think it is 8.\nLINES: b.cpp:3-4, no.cpp:1-2"])
        result = loop.ask(self.root, "How many slots?", llm=fake, memory=False, scouting=True)
        self.assertIn("b.cpp:3| bool saveSlot(int slot)", fake.seen[1])
        self.assertIn("GREP saveSlot (1 matches); GREP eraseSlot (no matches)", fake.prompts[0])
        self.assertIn("3| bool saveSlot(int slot)", fake.prompts[0])
        self.assertNotIn("I think it is 8", fake.prompts[0])
        self.assertIn("ask for everything at once", fake.systems[0])
        self.assertEqual(result["worker"]["calls"], 2)

    def test_scout_passes_on_the_lines_its_search_matched(self):
        fake = Scout(["ANSWER: ok"], ["GREP: saveSlot", "LINES: b.cpp:1-1"])
        loop.ask(self.root, "Who saves?", llm=fake, memory=False, scouting=True)
        self.assertIn("b.cpp:3| bool saveSlot(int slot)", fake.prompts[0])

    def test_scout_matches_are_capped_and_not_repeated(self):
        lines = [f"a.py:{n}| " + "x" * 150 for n in range(1, 61)]
        out = scout.matched([("a.py", 1, 10)], [("GREP x (60 matches)", lines)])
        self.assertNotIn(lines[0], out)
        self.assertIn(lines[10], out)
        self.assertLess(len("\n".join(out)), scout.MATCH_CHARS + 100)
        self.assertIn("more matching lines not shown", out[-1])

    def test_scout_that_never_points_stops_after_its_turns(self):
        fake = Scout(["ANSWER: ok"], ["GREP: zzz"] * scout.TURNS)
        loop.ask(self.root, "How many slots?", llm=fake, memory=False, scouting=True)
        self.assertIn("Reply with LINES now", fake.seen[-1])
        self.assertIn("found no matching lines", fake.prompts[0])

    def test_haiku_cannot_point_outside_the_files(self):
        fake = Fake(["ANSWER: ok"], lines="LINES: nope.cpp:1-3, b.cpp:900-901")
        loop.ask(self.root, "How many slots?", llm=fake, memory=False)
        self.assertIn("found no matching lines", fake.prompts[0])

    def test_kept_lines_are_saved_as_cards(self):
        fake = Fake(["KEEP: b.cpp:3-4\nFIND: x", "ANSWER: ok"])
        loop.ask(self.root, "How many slots?", llm=fake)
        cards, _ = q.load_cards(self.root)
        self.assertEqual(cards[0]["quotes"][0]["line"], 3)


class Reload(unittest.TestCase):
    """A project read again takes what has not changed from the one before."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "a.h").write_text(HEADER, encoding="utf-8")
        (self.root / "long.py").write_text(
            "".join(f"def part{i}(value):\n    return value\n\n" for i in range(100)), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def state(self, project):
        return ([(c["id"], c["file"], c["start"], c["end"], c["text"], c["names"]) for c in project.chunks],
                project.files, project.constants, project.functions,
                [c["id"] for c in project.index.rank("part value slots", 20)])

    def test_after_changes_it_equals_a_fresh_read(self):
        project = loop.Project(self.root)
        project.index
        path = self.root / "long.py"
        for at, new in ((0, ["SPEED = 1"]), (150, ["def added(value):", "    pass"]), (299, [])):
            lines = path.read_text(encoding="utf-8").split("\n")
            lines[at:at + 1] = new
            path.write_text("\n".join(lines), encoding="utf-8")
            project = loop.Project(self.root, project)
            self.assertEqual(self.state(project), self.state(loop.Project(self.root)))
        (self.root / "new.py").write_text("LIMIT = 2\n", encoding="utf-8")
        (self.root / "a.h").unlink()
        project = loop.Project(self.root, project)
        self.assertEqual(self.state(project), self.state(loop.Project(self.root)))

    def test_a_change_that_keeps_size_and_time_is_seen(self):
        path = self.root / "a.h"
        before, stat = loop.Project(self.root), path.stat()
        path.write_bytes(path.read_bytes().replace(b"11", b"12"))
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.assertEqual(loop.Project(self.root, before).files["a.h"][0], "#define SLOTS 12")

    def test_skipped_folders_are_not_entered(self):
        (self.root / "node_modules" / "x").mkdir(parents=True)
        (self.root / "node_modules" / "x" / "index.js").write_text("const a = 1;\n", encoding="utf-8")
        self.assertEqual(sorted(path.name for path in q.walk(self.root)), ["a.h", "long.py"])


class BigFilePieces(unittest.TestCase):
    """In a big file the lines say where a piece ends, so a change does not move all that follow."""

    lines = [f"INSERT INTO t VALUES ({i}, 'row {i * 7919 % 10007}');" for i in range(20_000)]

    def test_the_pieces_cover_every_line(self):
        for lines in (self.lines, ["same"] * 1000, [""], ["one", "two"]):
            spans = q.cuts(lines, True)
            self.assertEqual(spans[0][0], 0)
            self.assertEqual(spans[-1][1], len(lines))
            for (start, end), (after, _) in zip(spans, spans[1:]):
                self.assertTrue(start < after <= end)
                self.assertLessEqual(end - start, q.CHUNK_LINES + q.CHUNK_OVERLAP + 10)

    def test_an_added_line_changes_only_the_pieces_near_it(self):
        texts = {"\n".join(self.lines[a:b]) for a, b in q.cuts(self.lines, True)}
        changed = self.lines[:100] + ["added"] + self.lines[100:]
        new = [text for text in ("\n".join(changed[a:b]) for a, b in q.cuts(changed, True))
               if text not in texts]
        self.assertLess(len(new), 5)

    def test_a_reload_of_a_big_file_equals_a_fresh_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path, lines = root / "data.py", ["def kept(value):", "    return value"] + self.lines
            path.write_text("\n".join(lines), encoding="utf-8")
            self.assertGreater(path.stat().st_size, q.BIG_FILE_BYTES)
            before = loop.Project(root)
            lines[5000:5000] = ["def added(value):", "    return value", "LIMIT = 3"]
            path.write_text("\n".join(lines), encoding="utf-8")
            after, fresh = loop.Project(root, before), loop.Project(root)
            self.assertEqual(after.chunks, [dict(c, memo=after.chunks[i]["memo"])
                                            for i, c in enumerate(fresh.chunks)])
            self.assertEqual((after.functions, after.constants), (fresh.functions, fresh.constants))
            self.assertIn("added", after.functions)
            self.assertIn("LIMIT", after.constants)


class BigFileShare(unittest.TestCase):
    """A big generated file must not take every place in a search."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        row = "INSERT INTO users VALUES ('load user name');\n"
        (self.root / "data.sql").write_text(row * (q.BIG_FILE_BYTES // len(row) + 1), encoding="utf-8")
        for n in range(9):
            (self.root / f"z{n}.py").write_text(f"def load_user_{n}(name):\n    return name\n",
                                                encoding="utf-8")
        self.project = loop.Project(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_it_gets_two_of_ten_places(self):
        files = [c["file"] for c in self.project.index.rank("load user name", 10)]
        self.assertEqual(files.count("data.sql"), 2)
        self.assertEqual(len(files), 10)
        self.assertEqual([c["file"] for c in q.rank(self.project.chunks, "load user name", 10)].count(
            "data.sql"), 2)

    def test_it_fills_the_places_nobody_else_wants(self):
        self.assertEqual(len(self.project.index.rank("insert into values", 10)), 10)

    def test_a_text_search_still_reaches_the_other_files(self):
        shown, total = scout.code_search(self.project, "GREP", "user")
        self.assertGreater(total, 60)
        self.assertEqual({line.split(":")[0] for line in shown if ".py:" in line},
                         {f"z{n}.py" for n in range(9)})
        self.assertIn("z8.py:1|", agent.grep(self.project, "user"))


class KindsTest(unittest.TestCase):
    def test_more_kinds_of_file_are_read_and_build_folders_are_not(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ("App.vue", "m.mjs", "Makefile", "Dockerfile", "photo.png", "Cargo.toml",
                         "target/out.js", "src/target/keep.js", "cache/x.js", "cache/CACHEDIR.TAG"):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text("function hello() {\n}\n")
            project = loop.Project(root)
        self.assertEqual(sorted(project.files), ["App.vue", "Cargo.toml", "Dockerfile", "Makefile", "m.mjs",
                                                 "src/target/keep.js"])
        self.assertIn("hello", project.functions)

    def test_a_path_without_its_folder_is_understood_if_only_one_file_fits(self):
        with tempfile.TemporaryDirectory() as folder:
            for name in ("app/tasks.py", "app/run.py", "old/run.py", "app/mytasks.py"):
                (Path(folder) / name).parent.mkdir(exist_ok=True)
                (Path(folder) / name).write_text("def go():\n    pass\n")
            project = loop.Project(folder)
            self.assertEqual(project.ranges("tasks.py:1-2, run.py:1, src/tasks.py:1"),
                             [("app/tasks.py", 1, 2), ("run.py", 1, 1), ("src/tasks.py", 1, 1)])
            self.assertEqual(scout.code_search(project, "OUTLINE", "tasks.py")[1], 1)
            llm = Scout([], ["LINES: tasks.py:1-2"])
            self.assertEqual(scout.scout(project, project.index, "t", "go", llm, [])[0],
                             [("app/tasks.py", 1, 2)])

    def test_the_piece_that_defines_a_name_comes_first(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "a.py").write_text("parse_order()\nparse_order()\n")
            (Path(folder) / "b.py").write_text("def parse_order():\n    pass\n")
            project = loop.Project(folder)
            self.assertEqual(project.index.rank("parse order", 2)[0]["file"], "b.py")


if __name__ == "__main__":
    unittest.main()
