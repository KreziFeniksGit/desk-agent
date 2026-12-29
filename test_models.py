"""Offline tests: the programs and services are faked on this computer, so these cost nothing."""
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import agent
import loop
import models
import quotegate as q
import scout


def lines(*events):
    return "\n".join(["a line that is not json", *map(json.dumps, events)])


def program(stdout, returncode=0):
    """Stands in for subprocess.run and remembers what it was given."""
    def run(command, **options):
        run.command, run.options = command, options
        return SimpleNamespace(stdout=stdout, stderr="", returncode=returncode)
    return run


def both(provider, **more):
    return {"thinker": {"provider": provider, "model": "big", **more},
            "searcher": {"provider": provider, "model": "small", **more}}


class Service(BaseHTTPRequestHandler):
    """An OpenAI-compatible service. `answers` maps a model to what it says."""
    answers, seen, status = {}, [], 200

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.seen.append((self.path, self.headers.get("Authorization"), body))
        if self.status != 200:
            self.send_response(self.status)
            self.send_header("Location", "http://127.0.0.1:1/elsewhere")
            self.end_headers()
            return
        out = json.dumps({"choices": [{"message": {"content": self.answers.get(body["model"], "hi")}}],
                          "usage": {"prompt_tokens": 1000, "completion_tokens": 200}}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *args):
        pass


class Local(unittest.TestCase):
    def setUp(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Service)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}/v1/"
        Service.answers, Service.seen, Service.status = {}, [], 200


class Api(Local):
    def test_sends_our_instructions_and_counts_the_price(self):
        entry = {"provider": "api", "model": "m", "url": self.url, "key_env": "DESK_TEST_KEY", "price": [1, 10]}
        with mock.patch.dict(os.environ, {"DESK_TEST_KEY": "not-a-real-key"}):
            text, used = models.call_api(entry, "system", "question", "medium")
        path, key, body = Service.seen[0]
        self.assertEqual((text, path, key), ("hi", "/v1/chat/completions", "Bearer not-a-real-key"))
        self.assertEqual([m["content"] for m in body["messages"]], ["system", "question"])
        self.assertAlmostEqual(used["cost"], 0.003)
        self.assertNotIn("unpriced", used)

    def test_no_key_needed_and_no_price_known(self):
        used = models.call_api({"provider": "api", "model": "m", "url": self.url}, "s", "p", "medium")[1]
        self.assertEqual((Service.seen[0][1], used["unpriced"], used["input"]), (None, 1, 1000))

    def test_empty_key_is_said_before_anything_is_sent(self):
        entry = {"provider": "api", "model": "m", "url": self.url, "key_env": "DESK_TEST_KEY"}
        with mock.patch.dict(os.environ, {"DESK_TEST_KEY": ""}):
            with self.assertRaisesRegex(RuntimeError, "DESK_TEST_KEY is empty"):
                models.call_api(entry, "s", "p", "medium")
        self.assertEqual(Service.seen, [])

    def test_a_redirect_is_not_followed_with_the_key(self):
        Service.status = 307
        with self.assertRaisesRegex(RuntimeError, "^model call failed: .*HTTP 307"):
            models.call_api({"provider": "api", "model": "m", "url": self.url}, "s", "p", "medium")
        self.assertEqual(len(Service.seen), 1)

    def test_a_busy_service_is_tried_three_times(self):
        Service.status = 429
        with mock.patch.object(models.time, "sleep"), self.assertRaisesRegex(RuntimeError, "HTTP 429"):
            models.call_api({"provider": "api", "model": "m", "url": self.url}, "s", "p", "medium")
        self.assertEqual(len(Service.seen), 3)

    def test_a_whole_job_runs_on_two_other_models(self):
        config = {"thinker": {"provider": "api", "model": "big", "url": self.url},
                  "searcher": {"provider": "api", "model": "small", "url": self.url}}
        Service.answers = {"big": "DONE: nothing to change", "small": "LINES: app.py:1-2"}
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "app.py").write_text("LIMIT = 11\nprint(LIMIT)\n")
            choice = Path(folder).parent / f"{Path(folder).name}-models.json"
            choice.write_text(json.dumps(config))
            self.addCleanup(choice.unlink)
            out = io.StringIO()
            with mock.patch.object(models, "CONFIG", choice), contextlib.redirect_stdout(out), \
                    mock.patch.object(q, "call_claude", side_effect=AssertionError("Claude was called")):
                with mock.patch.object(sys, "argv", ["agent.py", "what is the limit", "--root", folder]):
                    agent.main()
        self.assertEqual(sorted({body["model"] for _, _, body in Service.seen}), ["big", "small"])
        self.assertIn("nothing to change", out.getvalue())
        self.assertIn("the price of these models is not known", out.getvalue())


class Programs(unittest.TestCase):
    def call(self, function, run, entry=None):
        with mock.patch.object(q, "find_program", return_value="prog"), \
                mock.patch.object(models.subprocess, "run", run):
            return function(entry or {"provider": "x", "model": "big"}, "our rules", "question", "medium")

    def test_codex(self):
        run = program(lines(
            {"type": "item.completed", "item": {"type": "reasoning", "text": "hm"}},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "DONE: x"}},
            {"type": "turn.completed", "usage": {"input_tokens": 50, "output_tokens": 5}}))
        text, used = self.call(models.call_codex, run)
        self.assertEqual((text, used["input"], used["output"], used["unpriced"]), ("DONE: x", 50, 5, 1))
        self.assertIn("read-only", run.command)
        self.assertIn("our rules", run.options["input"])
        self.assertNotIn("our rules", " ".join(run.command))

    def test_codex_says_why_it_failed(self):
        run = program(lines({"type": "turn.failed", "error": {"message": "usage limit reached"}}), 1)
        with self.assertRaisesRegex(RuntimeError, "usage limit reached"):
            self.call(models.call_codex, run)

    def test_opencode(self):
        run = program(lines(
            {"type": "text", "part": {"text": "DONE: y"}},
            {"type": "step_finish", "part": {"cost": 0.02, "tokens": {
                "input": 40, "output": 5, "reasoning": 1, "cache": {"read": 10, "write": 0}}}}))
        text, used = self.call(models.call_opencode, run)
        self.assertEqual((text, used["cost"], used["input"], used["output"]), ("DONE: y", 0.02, 50, 6))
        ours = json.loads(run.options["env"]["OPENCODE_CONFIG_CONTENT"])["agent"]["desk-bare"]
        self.assertEqual((ours["prompt"], ours["permission"]), ("our rules", {"*": "deny"}))
        self.assertEqual(run.options["input"], "question")

    def test_opencode_says_why_it_failed(self):
        run = program(lines({"type": "error", "error": {"name": "AuthError", "data": {"message": "bad key"}}}))
        with self.assertRaisesRegex(RuntimeError, "bad key"):
            self.call(models.call_opencode, run)

    def test_a_missing_program_is_named(self):
        with mock.patch.object(q, "find_program", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "`codex` program was not found"):
                models.call_codex({"model": "m"}, "s", "p", "medium")

    def test_anthropic_key(self):
        message = SimpleNamespace(
            content=[SimpleNamespace(type="thinking"), SimpleNamespace(type="text", text="DONE: z")],
            usage=SimpleNamespace(input_tokens=7, output_tokens=3, cache_read_input_tokens=None,
                                  cache_creation_input_tokens=2))
        client = mock.MagicMock()
        stream = client.messages.stream
        stream.return_value.__enter__.return_value.get_final_message.return_value = message
        fake = types.SimpleNamespace(Anthropic=lambda: client, AnthropicError=ValueError)
        with mock.patch.dict(sys.modules, {"anthropic": fake}):
            text, used = models.call_anthropic({"model": "big"}, "s", "p", "medium")
        self.assertEqual((text, used["input"], used["output"]), ("DONE: z", 9, 3))
        self.assertEqual(stream.call_args.kwargs["system"], "s")


class Finding(unittest.TestCase):
    def test_a_program_lying_in_the_project_is_not_run(self):
        name = "desk-planted.cmd" if os.name == "nt" else "desk-planted"
        with tempfile.TemporaryDirectory() as folder:
            planted = Path(folder) / name
            planted.write_text("")
            planted.chmod(0o755)
            before = os.getcwd()
            os.chdir(folder)
            try:
                self.assertIsNone(q.find_program("desk-planted"))
                with mock.patch.dict(os.environ, {"PATH": folder}):  # named in PATH: that is the user's choice
                    self.assertIsNotNone(q.find_program("desk-planted"))
            finally:
                os.chdir(before)


class Choosing(unittest.TestCase):
    def test_without_a_file_nothing_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertIsNone(models.read(Path(folder) / "models.json"))
        self.assertIs(models.llm(None), q.call_claude)

    def test_each_name_goes_to_its_own_model(self):
        config = both("codex")
        asked = []
        with mock.patch.dict(models.PROVIDERS, {"codex": lambda entry, *a: asked.append(entry["model"])}):
            call = models.llm(config)
            for name in (loop.BOSS_MODEL, loop.WORKER_MODEL, "other"):
                call(name, "s", "p")
        self.assertEqual(asked, ["big", "small", "other"])

    def test_a_file_that_cannot_be_used_is_refused(self):
        bad = [{}, both("nope"), both("claude", price=[1]), both("api", url="file:///x"),
               both("api", url="http://example.com/v1", key_env="K"),
               {**both("codex"), "searcher": {"provider": "codex", "model": "a & calc"}}]
        with tempfile.TemporaryDirectory() as folder:
            for config in bad:
                path = Path(folder) / "models.json"
                path.write_text(json.dumps(config))
                with self.assertRaisesRegex(ValueError, "cannot be used"):
                    models.read(path)


if __name__ == "__main__":
    unittest.main()
