"""The desk agent against a plain coding agent, building the same programs stage by stage.

Three problems from SlopCodeBench (17 stages). Each stage adds requirements to the program built
so far. Both sides work in their own folder; after every stage the benchmark's tests for all
stages so far run on a copy. Neither side sees the tests. See README.md in this folder first:
this runs code written by a model on your computer, and it uses your plan or your money.

    python bench/benchmark.py fetch
    python bench/benchmark.py run --name claude --only xjq
    python bench/benchmark.py report --name claude
"""
import argparse
import importlib.util
import io
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import install  # noqa: E402
import models  # noqa: E402
import quotegate as q  # noqa: E402

COMMIT = "9cd9ca3a51c3d3e2a99d2488a25baf73a2204451"
SOURCE = f"https://codeload.github.com/gabeorlanski/scb-problems/zip/{COMMIT}"
DATA, RESULTS = HERE / "data", HERE / "results"
ENTRY = {"xjq": "xjq.py", "cfgpipe": "cfgpipe.py", "textdrop": "textdrop.py"}
NEEDED = {"pytest": "pytest", "httpx": "httpx", "yaml": "pyyaml", "lxml": "lxml"}
ENV = dict(os.environ, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
           PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", ""))
lock = threading.Lock()


class Outage(Exception):
    """A side could not run at all. Nothing is recorded; run the same command again later."""


# ---- the problems ----

def fetch(archive=None):
    """Only the task texts and the tests. The repository also holds solutions; they are left out."""
    if archive is None:
        print(f"downloading {SOURCE}")
        with urllib.request.urlopen(SOURCE, timeout=300) as answer:
            archive = io.BytesIO(answer.read())
    kept = 0
    with zipfile.ZipFile(archive) as packed:
        for info in packed.infolist():
            parts = PurePosixPath(info.filename).parts[1:]  # the first folder is the repository
            if info.is_dir() or len(parts) < 2 or parts[0] not in ENTRY or ".." in parts:
                continue
            spec = len(parts) == 2 and re.fullmatch(r"checkpoint_\d+\.md", parts[1])
            if not (spec or parts[1] == "tests"):
                continue
            target = DATA.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(packed.read(info))
            kept += 1
    print(f"{kept} files in {DATA}")
    return kept


def stages(problem):
    return sorted(int(p.stem.split("_")[1]) for p in (DATA / problem).glob("checkpoint_*.md"))


def prompt(problem, k):
    entry = ENTRY[problem]
    spec = (DATA / problem / f"checkpoint_{k}.md").read_text(encoding="utf-8")
    spec = spec.replace("%%%ENTRYPOINT:entry_command%%%", f"python {entry}")
    spec = spec.replace("%%%ENTRYPOINT:entry_file%%%", entry)
    assert "%%%" not in spec, f"unfilled placeholder in {problem} stage {k}"
    system = {"Darwin": "macOS"}.get(platform.system(), platform.system())
    return (f"You are building a program called {problem} in this folder, in stages. This is stage {k} of "
            f"{len(stages(problem))}. Implement the specification below completely, keeping everything from "
            f"earlier stages working. The entry point is {entry} (run as: python {entry}). Python "
            f"{sys.version_info.major}.{sys.version_info.minor} on {system}; the standard library, lxml and "
            "PyYAML are available; do not install packages. Check your work by running it.\n\n" + spec)


# ---- what the desk agent may run with nobody watching ----

def allowed(command, windows=os.name == "nt"):
    """Python, and text piped into it. This keeps accidents out; it is not a sandbox, because
    the Python being run was written by the model and can do anything Python can."""
    if command.startswith("python <this script, run from a temporary file>\n"):
        return True  # the agent's CHECK form
    command = command.strip().replace("2>&1", " ")
    if "\n" in command or re.search(r"-m\s+(pip|ensurepip)\b", command):
        return False
    if windows:  # cmd.exe: no escapes, no variables, nothing but pipes and && outside quotes
        if "^" in command or re.search(r"%\w*%", command):
            return False
        # the same length, with what is quoted blanked out
        outside = re.sub(r'"[^"]*"', lambda m: '"' + "_" * (len(m.group()) - 2) + '"', command)
        if command.count('"') % 2 or re.search(r"[<>`]", outside):
            return False
        parts, last = [], 0
        for found in re.finditer(r"&&|\||&", outside):
            if found.group() == "&":
                return False
            parts.append((outside[last:found.start()], found.group()))
            last = found.end()
        parts.append((outside[last:], ""))
    else:
        if "$" in command or "`" in command:
            return False
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        lexer.commenters = ""  # to sh, a # inside a word is not a comment
        try:
            words = list(lexer)
        except ValueError:
            return False
        parts, current = [], []
        for word in words:
            if word and set(word) <= set("();<>|&"):
                if word not in ("|", "&&"):
                    return False
                parts.append((" ".join(current), word))
                current = []
            else:
                current.append(word)
        parts.append((" ".join(current), ""))
    ran = False
    for text, after in parts:
        first = (text.split() or [""])[0]
        if first in ("python", "python3", "python.exe"):
            ran = True
        elif not (first == "echo" or (first in ("type", "cat", "printf") and after == "|")):
            return False
    return ran


# ---- the two sides ----

def plain_claude(entry, folder, text, state):
    command = [q.find_program("claude") or "claude-not-found", "-p", "--model", entry["model"],
               "--effort", "medium", "--safe-mode", "--strict-mcp-config", "--disable-slash-commands",
               "--tools", "Read,Edit,Write,Grep,Glob,Bash", "--allowedTools", "Read", "Grep", "Glob",
               "Bash(python:*)", "Bash(python3:*)", "--disallowedTools", "Bash(python -m pip:*)",
               "--permission-mode", "acceptEdits", "--output-format", "json"]
    if state.get("session"):
        command += ["--resume", state["session"]]
    done = run_side(command, text, folder, "plain Claude Code")
    try:
        out = json.loads(done.stdout)
    except ValueError:
        raise Outage(f"plain Claude Code gave no result: {done.stderr[-300:]}{done.stdout[-300:]}") from None
    if out.get("is_error"):
        raise Outage(f"plain Claude Code: {str(out.get('result'))[:300]}")
    total = out.get("total_cost_usd", 0)
    cost = total - state.get("total", 0)  # a resumed session reports its running total
    state.update(session=out["session_id"], total=total)
    usage = out.get("usage", {})
    cached = usage.get("cache_read_input_tokens", 0)
    return {"calls": [{"role": "plain", "cost": cost, "cached": cached, "output": usage.get("output_tokens", 0),
                       "input": cached + usage.get("input_tokens", 0) + usage.get("cache_creation_input_tokens", 0)}],
            "refused": len(out.get("permission_denials", [])), "report": str(out.get("result"))[-1500:]}


def plain_codex(entry, folder, text, state):
    command = [q.find_program("codex") or "codex-not-found", "exec", "--json", "--sandbox", "workspace-write",
               "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules", "--model", entry["model"],
               "-c", "model_reasoning_effort=medium"]
    command += ["resume", state["session"], "-"] if state.get("session") else ["-"]
    done = run_side(command, text, folder, "plain Codex")
    report, usage, problem = None, None, None
    for event in models.events(done.stdout):
        kind, item = event.get("type"), event.get("item") or {}
        if kind == "thread.started":
            state["session"] = event.get("thread_id")
        elif kind == "item.completed" and item.get("type") == "agent_message":
            report = item.get("text", "")
        elif kind == "turn.completed":
            usage = event.get("usage") or {}
        elif kind in ("error", "turn.failed"):
            problem = event.get("message") or (event.get("error") or {}).get("message")
    if done.returncode or usage is None:
        raise Outage(f"plain Codex: {problem or done.stderr[-400:] or 'no result'}")
    # kept as reported: Codex may count a resumed thread from its start (see report)
    return {"calls": [{"role": "plain", "cost": 0, "input": usage.get("input_tokens", 0),
                       "cached": usage.get("cached_input_tokens", 0), "output": usage.get("output_tokens", 0)}],
            "report": str(report)[-1500:]}


PLAIN = {"claude": plain_claude, "codex": plain_codex}


def run_side(command, text, folder, who):
    try:
        return subprocess.run(command, input=text, cwd=folder, env=ENV, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=2400)
    except subprocess.TimeoutExpired:
        raise Outage(f"{who} ran past 40 minutes") from None
    except OSError as error:
        raise Outage(f"{who} could not start: {error}") from None


def desk(config, folder, text, session, subagents=False):
    """One stage with the desk agent, in a process of its own."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        spec, out = Path(temp) / "spec.json", Path(temp) / "out.json"
        spec.write_text(json.dumps({"config": config, "project": str(folder), "task": text,
                                    "session": str(session), "out": str(out),
                                    "subagents": subagents}), encoding="utf-8")
        done = run_side([sys.executable, "-B", str(Path(__file__)), "child", str(spec)], "", folder,
                        "the desk agent")
        if not out.exists():
            raise Outage(f"the desk agent gave no result: {done.stderr[-600:]}")
        result = json.loads(out.read_text(encoding="utf-8"))
    if "call failed" in result["report"]:
        raise Outage(result["report"][:400])
    return result


def child(spec_file):
    spec = json.loads(Path(spec_file).read_text(encoding="utf-8"))
    import agent
    import loop
    import people
    ask = models.llm(spec["config"]) or q.call_claude
    calls, refused = [], []

    def llm(model, system, prompt, tools="", cwd=None, effort="medium", **more):
        text, usage = ask(model, system, prompt, tools=tools, cwd=cwd, effort=effort, **more)
        calls.append(dict(usage, role="searcher" if model == loop.WORKER_MODEL else "thinker"))
        return text, usage

    def confirm(command):
        ok = allowed(command)
        if not ok:
            refused.append(command)
        return ok

    job = people.Job.new(spec["project"], spec["task"], "benchmark", False, False, questions=False, reader=None)
    config = spec["config"]
    chat = q.Talk() if not config or config["thinker"]["provider"] == "claude" else None  # as agent.py does
    try:
        result = agent.run(spec["project"], spec["task"], llm=llm, confirm=confirm, job=job,
                           session=loop.Memory(Path(spec["session"])), chat=chat,
                           subagents=spec["subagents"])
    except Exception as error:  # recorded, so the money already spent is not lost
        result = {"report": f"{type(error).__name__}: {error}"}
    finally:
        if chat:
            chat.close()
    Path(spec["out"]).write_text(json.dumps(
        {"calls": calls, "refused": len(refused), "report": str(result.get("report"))[-1500:],
         "subtasks": [line for line in result.get("log", []) if line.startswith("- TASK")]},
        default=str), encoding="utf-8")


# ---- tests, prices ----

def grade(problem, k, folder, log):
    """The benchmark's tests of stages 1..k, on a copy of the folder."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        work, tests = Path(temp) / "work", Path(temp) / "tests"
        shutil.copytree(folder, work, ignore=shutil.ignore_patterns(".quotegate", "__pycache__", ".git"))
        shutil.copytree(DATA / problem / "tests", tests)
        entry = f'"{Path(sys.executable).as_posix()}" "{(work / ENTRY[problem]).as_posix()}"'
        xml = Path(temp) / "junit.xml"
        files = [str(tests / f"test_checkpoint_{j}.py") for j in range(1, k + 1)]
        command = [sys.executable, "-m", "pytest", *files, "--rootdir", str(tests), "--entrypoint", entry,
                   "--checkpoint", f"checkpoint_{k}", "-q", "-p", "no:cacheprovider", f"--junitxml={xml}"]
        try:
            done = subprocess.run(command, cwd=work, env=ENV, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=1500)
        except subprocess.TimeoutExpired:
            return {"passed": 0, "total": 0, "error": "tests ran past 25 minutes"}
        log.write_text(done.stdout[-20000:] + done.stderr[-4000:], encoding="utf-8")
        if not xml.exists():
            return {"passed": 0, "total": 0, "error": (done.stderr or done.stdout)[-600:]}
        passed, failed = 0, []
        for case in ET.parse(xml).iter("testcase"):
            if any(child.tag == "skipped" for child in case):
                continue
            if any(child.tag in ("failure", "error") for child in case):
                failed.append(f"{case.get('classname', '').split('.')[-1]}::{case.get('name')}")
            else:
                passed += 1
        return {"passed": passed, "total": passed + len(failed), "failed": sorted(failed)}


def parse_prices(given):
    """MODEL=INPUT,CACHED,OUTPUT in dollars per million tokens."""
    prices = {}
    for one in given or []:
        name, _, numbers = one.partition("=")
        try:
            values = [float(n) for n in numbers.split(",")]
        except ValueError:
            values = []
        if not name or len(values) != 3:
            raise ValueError(f"--price is MODEL=INPUT,CACHED,OUTPUT, not {one}")
        prices[name] = values
    return prices


def dollars(call, model, prices):
    """What one call cost: what the service said, else from --price, else None."""
    if not call.get("cost") and model in prices:
        fresh, cached, output = prices[model]
        hit = call.get("cached", 0)
        return ((call.get("input", 0) - hit) * fresh + hit * cached + call.get("output", 0) * output) / 1e6
    return call.get("cost") or None


def per_stage(data, problem, running):
    """The plain side's calls of one problem. With `running`, counts are totals since stage 1."""
    before, found = {}, {}
    for k in sorted(int(key.split("|")[2]) for key in data["stages"] if key.startswith(f"{problem}|plain|")):
        call = dict(data["stages"][f"{problem}|plain|{k}"]["calls"][0])
        raw = {key: call.get(key, 0) for key in ("input", "cached", "output")}
        if running:
            call.update({key: max(0, raw[key] - before.get(key, 0)) for key in raw})
        before, found[k] = raw, call
    return found


def summary(data, prices, running=False):
    """{side: totals} over the stages both sides have finished."""
    sides = data["settings"]["arms"]
    totals = {side: {"stages": 0, "final": 0, "final of": 0, "every": 0, "every of": 0, "dollars": 0.0,
                     "unpriced": 0, "input": 0, "cached": 0, "output": 0, "minutes": 0.0, "lines": 0}
              for side in sides}
    for problem in ENTRY:
        done = [k for k in stages_in(data, problem) if all(f"{problem}|{s}|{k}" in data["stages"] for s in sides)]
        if not done:
            continue
        plain = per_stage(data, problem, running)
        for side in sides:
            total = totals[side]
            for k in done:
                stage = data["stages"][f"{problem}|{side}|{k}"]
                calls = [plain[k]] if side == "plain" else stage["calls"]
                for call in calls:
                    cost = dollars(call, data["settings"]["models"][call["role"]], prices)
                    if cost is None:
                        total["unpriced"] += 1
                    else:
                        total["dollars"] += cost
                    for key in ("input", "cached", "output"):
                        total[key] += call.get(key, 0)
                total["stages"] += 1
                total["every"] += stage.get("passed", 0)
                total["every of"] += stage.get("total", 0)
                total["minutes"] += stage.get("seconds", 0) / 60
            last = data["stages"][f"{problem}|{side}|{done[-1]}"]
            total["final"] += last.get("passed", 0)
            total["final of"] += last.get("total", 0)
            total["lines"] += last.get("lines", 0)
    return totals


def stages_in(data, problem):
    return sorted({int(key.split("|")[2]) for key in data["stages"] if key.startswith(f"{problem}|")})


def show(data, prices):
    print("models: " + ", ".join(f"{role} {model}" for role, model in data["settings"]["models"].items()))
    codex = data["settings"].get("plain") == "codex"
    totals = summary(data, prices)
    rows = [("stages compared", lambda t: t["stages"]),
            ("tests passed at the end", lambda t: f"{t['final']}/{t['final of']}"),
            ("tests after every stage", lambda t: f"{t['every']}/{t['every of']}"),
            ("price", lambda t: "not known" if t["unpriced"] else f"${t['dollars']:.2f}"),
            ("input tokens", lambda t: f"{t['input']:,}"),
            ("  of them cached", lambda t: f"{t['cached']:,}"),
            ("output tokens", lambda t: f"{t['output']:,}"),
            ("minutes", lambda t: f"{t['minutes']:.0f}"),
            ("lines of Python", lambda t: f"{t['lines']:,}")]
    print(f"\n{'':26}" + "".join(f"{side:>16}" for side in totals))
    for label, value in rows:
        print(f"{label:26}" + "".join(f"{value(t)!s:>16}" for t in totals.values()))
    if codex and "plain" in totals:
        other = summary(data, prices, running=True)["plain"]
        price = "not known" if other["unpriced"] else f"${other['dollars']:.2f}"
        print(f"\nThe plain column takes Codex's counts as one stage each. If Codex counts a resumed "
              f"thread from its start instead, plain used {other['input']:,} input and {other['output']:,} "
              f"output tokens, price {price}. Please send both, and results/<name>.json.")


# ---- the run ----

def one(problem, k, side, run):
    data, key = run["data"], f"{problem}|{side}|{k}"
    with lock:
        if key in data["stages"]:
            return
        state = data["sessions"].setdefault(f"{problem}|{side}", {})
    folder = run["work"] / f"{problem}-{side}"
    if k > 1 and not folder.exists():
        raise Outage(f"{folder} is gone, so {problem} cannot go on. Start it again under a new --name.")
    folder.mkdir(parents=True, exist_ok=True)
    text, start = prompt(problem, k), time.time()
    if side == "agent":
        result = desk(run["config"], folder, text, run["work"] / f"{problem}-session.json",
                      run["data"]["settings"].get("subagents", False))
    else:
        result = PLAIN[run["plain"]["provider"]](run["plain"], folder, text, state)
    result["seconds"] = round(time.time() - start)
    with lock:  # the money is spent: keep it before grading
        data["stages"][key] = result
        run["save"]()
    result.update(grade(problem, k, folder, run["work"] / f"{problem}-{side}-{k}-tests.txt"))
    result["lines"] = sum(len(p.read_bytes().splitlines()) for p in folder.rglob("*.py")
                          if ".quotegate" not in p.parts)
    with lock:
        run["save"]()
    print(f"{time.strftime('%H:%M')} {key}: {result['passed']}/{result['total']} tests, {result['seconds']} s"
          + (f", ERROR {result['error'][:200]}" if result.get("error") else ""), flush=True)


def spent(data, prices):
    total = 0.0
    for stage in data["stages"].values():
        for call in stage["calls"]:
            total += dollars(call, data["settings"]["models"][call["role"]], prices) or 0.0
    return total


def run(args):
    missing = [package for module, package in NEEDED.items() if importlib.util.find_spec(module) is None]
    if missing:
        sys.exit(f"Install these first, best in a virtual environment: python -m pip install {' '.join(missing)}")
    problems = args.only.split(",") if args.only else list(ENTRY)
    if any(p not in ENTRY or not stages(p) for p in problems):
        sys.exit(f"--only takes {', '.join(ENTRY)}; download them first: python bench/benchmark.py fetch")
    config = {role: install.entry(getattr(args, role), getattr(args, f"{role}_url"),
                                  getattr(args, f"{role}_key_env")) for role in models.ROLES}
    models.check(config)
    plain = install.entry(args.plain or args.thinker)
    sides = args.sides.split(",")
    if not set(sides) <= {"agent", "plain"}:
        sys.exit("--sides takes agent, plain")
    if "plain" in sides and plain["provider"] not in PLAIN:
        sys.exit("The plain side can be claude:MODEL or codex:MODEL. Give one with --plain, "
                 "or run only the agent with --sides agent.")
    settings = {"arms": sides, "plain": plain["provider"],
                "models": {**{role: config[role]["model"] for role in models.ROLES}, "plain": plain["model"]}}
    if args.subagents:
        settings["subagents"] = True
    prices = parse_prices(args.price)
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"{args.name}.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {
        "settings": settings, "stages": {}, "sessions": {}}
    if data["settings"] != settings:
        sys.exit(f"{path} was started with other models or sides. Use another --name.")
    work = Path(tempfile.gettempdir()) / "desk-agent-bench" / args.name  # away from the tests
    work.mkdir(parents=True, exist_ok=True)
    state = {"data": data, "config": config, "plain": plain, "work": work,
             "save": lambda: path.write_text(json.dumps(data, indent=1), encoding="utf-8")}
    print(f"working in {work}")
    for problem in problems:
        for k in stages(problem):
            if args.cap is not None and spent(data, prices) >= args.cap:
                print(f"stopping before {problem} stage {k}: the cap of ${args.cap:.2f} is reached")
                return show(data, prices)
            try:
                with ThreadPoolExecutor(2) as pool:  # both sides in step, so a stop is fair
                    list(pool.map(lambda side: one(problem, k, side, state), sides))
            except Outage as error:
                print(f"outage at {problem} stage {k}: {error}\nRun the same command again to go on.")
                return show(data, prices)
    show(data, prices)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["child"]:  # started by desk() above
        return child(argv[1])
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("what", choices=("fetch", "run", "report"))
    parser.add_argument("--name", default="claude", help="names the results; one name per pair of models")
    parser.add_argument("--thinker", default="claude:claude-opus-5-6", metavar="SERVICE:MODEL")
    parser.add_argument("--searcher", default="claude:claude-haiku-5-5", metavar="SERVICE:MODEL")
    parser.add_argument("--plain", metavar="SERVICE:MODEL", help="claude or codex; default: the thinker")
    for role in models.ROLES:
        parser.add_argument(f"--{role}-url", metavar="URL")
        parser.add_argument(f"--{role}-key-env", metavar="NAME")
    parser.add_argument("--price", action="append", metavar="MODEL=IN,CACHED,OUT", help="per million tokens")
    parser.add_argument("--only", help="some of " + ",".join(ENTRY))
    parser.add_argument("--subagents", action="store_true", help="run the desk agent with --subagents")
    parser.add_argument("--sides", default="agent,plain")
    parser.add_argument("--cap", type=float, help="start no new stage once this many dollars are spent")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[\w.-]+", args.name) or args.name.startswith("."):
        parser.error("--name is letters, digits, - and _")
    try:
        if args.what == "fetch":
            fetch()
        elif args.what == "report":
            path = RESULTS / f"{args.name}.json"
            if not path.exists():
                sys.exit(f"no {path}")
            show(json.loads(path.read_text(encoding="utf-8")), parse_prices(args.price))
        else:
            run(args)
    except ValueError as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
