"""Tests for bench/benchmark.py. No model calls and no downloads."""
import io
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent / "bench"))
import benchmark  # noqa: E402


class Allowed(unittest.TestCase):
    def test_python_and_text_piped_into_it(self):
        for windows in (True, False):
            for command in ("python xjq.py --help", 'echo "{\\"a\\": 1}" | python xjq.py .a',
                            'python -c "print(1); print(2)"', "python a.py 2>&1", "python a.py && python b.py"):
                with self.subTest(command=command, windows=windows):
                    self.assertTrue(benchmark.allowed(command, windows))

    def test_anything_else_is_refused(self):
        for windows in (True, False):
            for command in ("rm -rf x", "python a.py & del x", "python a.py ; rm x", "python a.py > b",
                            "python -m pip install x", "echo hi", "python a.py | sh", "python a.py\nrm x"):
                with self.subTest(command=command, windows=windows):
                    if windows and command == "python a.py ; rm x":
                        continue  # to cmd.exe, ; is an ordinary argument
                    self.assertFalse(benchmark.allowed(command, windows))

    def test_the_shells_own_tricks_are_refused(self):
        for command in ('python a.py "$(rm x)"', "python a.py `rm x`", "python a.py x#; rm x",
                        "python a.py |& rm x", "python a.py <(rm x)", "python a.py $HOME"):
            with self.subTest(command=command):
                self.assertFalse(benchmark.allowed(command, False))
        for command in ('python a.py "%PATH%"', "python a.py ^& del x", 'python a.py " & del x'):
            with self.subTest(command=command):
                self.assertFalse(benchmark.allowed(command, True))


class Fetch(unittest.TestCase):
    def test_only_the_tasks_and_the_tests_are_kept(self):
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w") as archive:
            for name in ("xjq/checkpoint_1.md", "xjq/tests/conftest.py", "xjq/solutions/a.py",
                         "xjq/analysis/b.md", "xjq/config.yaml", "other/checkpoint_1.md",
                         "xjq/tests/../../out.py"):
                archive.writestr("repo-abc/" + name, "x")
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(benchmark, "DATA", Path(temp) / "data"):
            self.assertEqual(benchmark.fetch(packed), 2)
            found = sorted(p.relative_to(temp).as_posix() for p in Path(temp).rglob("*") if p.is_file())
        self.assertEqual(found, ["data/xjq/checkpoint_1.md", "data/xjq/tests/conftest.py"])


def stage(role, sent, cached, got, cost=0, passed=3):
    return {"calls": [{"role": role, "input": sent, "cached": cached, "output": got, "cost": cost}],
            "passed": passed, "total": 4, "seconds": 60, "lines": 10}


class Prices(unittest.TestCase):
    data = {"settings": {"arms": ["agent", "plain"], "plain": "codex",
                         "models": {"thinker": "big", "searcher": "small", "plain": "big"}},
            "stages": {"xjq|agent|1": stage("thinker", 1000, 0, 100),
                       "xjq|agent|2": stage("searcher", 1000, 0, 100),
                       "xjq|plain|1": stage("plain", 1000, 500, 100),
                       "xjq|plain|2": stage("plain", 3000, 2000, 300, passed=4)}}

    def test_cached_input_costs_its_own_price(self):
        cost = benchmark.dollars({"input": 1000, "cached": 800, "output": 100}, "big", {"big": [10, 1, 50]})
        self.assertAlmostEqual(cost, (200 * 10 + 800 * 1 + 100 * 50) / 1e6)
        self.assertIsNone(benchmark.dollars({"input": 5, "output": 5, "cost": 0}, "big", {}))
        self.assertEqual(benchmark.dollars({"cost": 0.5}, "big", {}), 0.5)

    def test_both_ways_of_counting_a_resumed_codex_thread(self):
        prices = {"big": [1, 1, 1], "small": [1, 1, 1]}
        alone = benchmark.summary(self.data, prices)
        running = benchmark.summary(self.data, prices, running=True)
        self.assertEqual(alone["plain"]["input"], 4000)
        self.assertEqual(running["plain"]["input"], 3000)
        self.assertEqual(running["agent"]["input"], 2000)
        self.assertEqual((alone["plain"]["final"], alone["plain"]["every"]), (4, 7))

    def test_without_prices_it_says_so(self):
        self.assertEqual(benchmark.summary(self.data, {})["agent"]["unpriced"], 2)
        with mock.patch("builtins.print") as printed:
            benchmark.show(self.data, {})
        said = " ".join(str(c.args[0]) for c in printed.call_args_list if c.args)
        self.assertIn("not known", said)

    def test_a_price_is_three_numbers(self):
        self.assertEqual(benchmark.parse_prices(["m=1,0.1,5"]), {"m": [1.0, 0.1, 5.0]})
        with self.assertRaises(ValueError):
            benchmark.parse_prices(["m=1,5"])


if __name__ == "__main__":
    unittest.main()
