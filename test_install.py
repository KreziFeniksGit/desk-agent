import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import install
import quotegate as q


class Home(unittest.TestCase):
    """Every folder install.py writes to is moved into a temporary one."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        for patch in (mock.patch.object(Path, "home", return_value=self.home),
                      mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": "", "XDG_CONFIG_HOME": ""}),
                      mock.patch.object(q, "find_program", return_value=None)):
            patch.start()
            self.addCleanup(patch.stop)

    def main(self, *argv, answers=None):
        said = iter(answers or [])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = install.main(list(argv), ask=(lambda question: next(said)) if answers is not None else False)
        return code, out.getvalue()

    def read(self, *parts):
        return self.home.joinpath(*parts).read_text(encoding="utf-8")


class Install(Home):
    def test_claude_code_with_nothing_chosen(self):
        code, said = self.main()
        self.assertEqual(code, 1)  # no claude program here
        self.assertIn("NO  the claude command", said)
        self.assertIn("will not work until", said)
        skills = self.home / ".claude" / "skills"
        for name in install.CODE:
            self.assertEqual((skills / "desk-agent" / name).read_bytes(), (install.HERE / name).read_bytes())
        self.assertTrue((skills / "desk-chat" / "SKILL.md").exists())
        self.assertFalse((skills / "desk-agent" / "models.json").exists())

    def test_keeps_a_changed_file(self):
        self.assertEqual(install.install("claude"), [])
        self.assertEqual(install.install("claude"), [])  # the same files: nothing to keep
        mine = self.home / ".claude" / "skills" / "desk-agent" / "SKILL.md"
        mine.write_text("mine", encoding="utf-8")
        self.assertEqual(install.install("claude"), [mine.with_name("SKILL.md.old")])
        self.assertEqual(mine.with_name("SKILL.md.old").read_text(encoding="utf-8"), "mine")

    def test_codex(self):
        self.main("--harness", "codex")
        folder = (".agents", "skills", "desk-agent")
        choice = json.loads(self.read(*folder, "models.json"))
        self.assertEqual({e["provider"] for e in choice.values()}, {"codex"})
        text = self.read(*folder, "SKILL.md")
        self.assertTrue(text.startswith("---\nname: desk-agent\ndescription: "))
        self.assertNotIn("CLAUDE_SKILL_DIR", text)
        self.assertNotIn("$ARGUMENTS", text)
        self.assertIn((self.home.joinpath(*folder) / "agent.py").as_posix(), text)
        self.assertIn("allow_implicit_invocation: false", self.read(*folder, "agents", "openai.yaml"))

    def test_opencode_with_two_services(self):
        self.main("--harness", "opencode", "--thinker", "opencode:google/big", "--searcher", "ollama:qwen3:8b")
        command = self.read(".config", "opencode", "commands", "desk-agent.md")
        self.assertIn("$ARGUMENTS", command)
        self.assertNotIn("CLAUDE_SKILL_DIR", command)
        choice = json.loads(self.read(".config", "opencode", "desk-agent", "models.json"))
        self.assertEqual(choice["searcher"], {"provider": "api", "model": "qwen3:8b",
                                              "url": "http://localhost:11434/v1"})
        self.assertEqual(install.spec_of(choice["searcher"]), "ollama:qwen3:8b")

    def test_opencode_must_be_told_the_models(self):
        code, said = self.main("--harness", "opencode")
        self.assertEqual(code, 1)
        self.assertIn("say which models", said)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_a_choice_is_kept_until_claude_is_chosen_again(self):
        self.main("--harness", "terminal", "--thinker", "gemini:big", "--searcher", "openrouter:some/small",
                  "--searcher-price", "0.1,0.4")
        first = self.read(".desk-agent", "models.json")
        self.assertIn('"key_env": "GEMINI_API_KEY"', first)
        self.main("--harness", "terminal")
        self.assertEqual(self.read(".desk-agent", "models.json"), first)
        self.main("--harness", "terminal", "--thinker", "claude:claude-opus-5-6",
                  "--searcher", "claude:claude-haiku-5-5")
        self.assertFalse((self.home / ".desk-agent" / "models.json").exists())
        self.assertEqual(self.read(".desk-agent", "models.json.old"), first)

    def test_asks(self):
        number = {name: str(n) for n, name in enumerate(install.SERVICES, 1)}
        code, said = self.main(answers=["4",                            # a terminal
                                        number["qwen"], "qwen-big", "https://x.example/v1",
                                        number["ollama"], "", "small-one"])  # an empty name is asked again
        choice = json.loads(self.read(".desk-agent", "models.json"))
        self.assertEqual(choice["thinker"]["url"], "https://x.example/v1")
        self.assertEqual(choice["searcher"]["model"], "small-one")
        self.assertIn("Only Claude Opus with Claude Haiku has been measured", said)

    def test_enter_takes_what_is_offered(self):
        self.main(answers=[""] * 5)
        self.assertTrue((self.home / ".claude" / "skills" / "desk-agent" / "agent.py").exists())
        self.assertFalse((self.home / ".claude" / "skills" / "desk-agent" / "models.json").exists())

    def test_no_one_to_answer(self):
        def nobody(question):
            raise EOFError
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(install.main([], ask=nobody), 1)
            self.assertEqual(list(self.home.iterdir()), [])
            install.main(["--harness", "terminal"], ask=nobody)
        self.assertTrue((self.home / ".desk-agent" / "agent.py").exists())

    def test_remove_leaves_what_is_the_users(self):
        for harness in install.HARNESSES:
            models_given = ["--thinker", "ollama:a", "--searcher", "ollama:b"]
            self.main("--harness", harness, *models_given)
        extra = self.home / ".claude" / "skills" / "desk-agent" / "notes.txt"
        extra.write_text("keep", encoding="utf-8")
        for harness in install.HARNESSES:
            self.main("--harness", harness, "--remove")
            self.main("--harness", harness, "--remove")  # a second time is fine
        self.assertEqual([p.name for p in self.home.rglob("*") if p.is_file()], ["notes.txt"])

    def test_signed_in(self):
        answer = lambda out: (lambda *a, **k: SimpleNamespace(stdout=out))
        self.assertIs(install.signed_in("claude", answer('{"loggedIn": true}')), True)
        self.assertIs(install.signed_in("claude", answer('{"loggedIn": false}')), False)
        self.assertIsNone(install.signed_in("claude", answer("unknown command")))


class PlainErrors(unittest.TestCase):
    def test_not_signed_in_is_said_plainly_and_not_retried(self):
        done = SimpleNamespace(stdout='{"is_error": true, "result": "Not logged in"}', stderr="")
        with mock.patch.object(q.subprocess, "run", return_value=done) as run:
            with self.assertRaisesRegex(RuntimeError, "^claude call failed: .*type `claude`"):
                q.call_claude("m", "s", "p")
        self.assertEqual(run.call_count, 1)

    def test_no_claude_program(self):
        with mock.patch.object(q, "find_program", return_value=None), \
                mock.patch.object(q.subprocess, "run", side_effect=FileNotFoundError):
            with self.assertRaisesRegex(RuntimeError, "was not found. Install Claude Code"):
                q.call_claude("m", "s", "p")


if __name__ == "__main__":
    unittest.main()
