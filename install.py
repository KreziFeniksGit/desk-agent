"""Set up the desk agent for Claude Code, Codex, opencode or a plain terminal, with any two models.

    python install.py            ask where you will use it and which models, then install
    python install.py --check    only check, change nothing
    python install.py --remove   take it away again (--harness says from where)

The thinker is the strong model: it decides and writes the code. The searcher is the cheap one: it
finds things in the project for the thinker. A model is written as SERVICE:MODEL:

    python install.py --harness codex --thinker codex:MODEL --searcher codex:MODEL
    python install.py --harness opencode --thinker opencode:PROVIDER/MODEL --searcher ollama:MODEL
    python install.py --harness terminal --thinker gemini:MODEL --searcher openrouter:MODEL
"""
import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import models
import quotegate as q

HERE = Path(__file__).resolve().parent
CODE = ("agent.py", "people.py", "parallel.py", "loop.py", "quotegate.py", "scout.py", "models.py")
HARNESSES = {"claude": "Claude Code", "codex": "Codex", "opencode": "opencode", "terminal": "a terminal only"}
# services reached with a key over the same kind of API: (address, the variable that holds the key)
APIS = {
    "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
    "qwen": (None, "DASHSCOPE_API_KEY"),  # its address is different for every account
    "deepseek": ("https://api.deepseek.com", "DEEPSEEK_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "ollama": ("http://localhost:11434/v1", None),
    "lmstudio": ("http://localhost:1234/v1", None),
    "api": (None, None),  # any other service: give --thinker-url
}
SERVICES = {
    "claude": "Claude, through your Claude Code sign-in",
    "codex": "OpenAI, through your Codex sign-in",
    "opencode": "any model you have set up in opencode (written provider/model)",
    "anthropic": "Claude, with an Anthropic API key",
    "openai": "OpenAI, with an API key",
    "gemini": "Google Gemini, with an API key",
    "qwen": "Qwen (Alibaba), with an API key",
    "deepseek": "DeepSeek, with an API key",
    "openrouter": "OpenRouter (most models), with an API key",
    "ollama": "Ollama, a model on this computer",
    "lmstudio": "LM Studio, a model on this computer",
    "api": "another OpenAI-compatible service",
}
# what is offered when nothing is chosen; other services have no model this program could guess
SUGGESTED = {"claude": {role: entry["model"] for role, entry in models.DEFAULT.items()},
             "codex": {"thinker": "gpt-6.3-astra", "searcher": "gpt-6-luna"}}


def home(variable, *otherwise):
    return Path(os.environ.get(variable) or Path.home().joinpath(*otherwise))


def places(harness):
    """(where the code goes, {file: (source, what it becomes)}) for one harness."""
    skill = HERE / "claude-skill"
    if harness == "claude":
        base = home("CLAUDE_CONFIG_DIR", ".claude") / "skills"
        code = base / "desk-agent"
        extra = {code / "SKILL.md": skill / "desk-agent" / "SKILL.md",
                 base / "desk-chat" / "SKILL.md": skill / "desk-chat" / "SKILL.md"}
    elif harness == "codex":
        code = Path.home() / ".agents" / "skills" / "desk-agent"
        extra = {code / "SKILL.md": "codex", code / "agents" / "openai.yaml": "policy"}
    elif harness == "opencode":
        base = home("XDG_CONFIG_HOME", ".config") / "opencode"
        code = base / "desk-agent"
        extra = {base / "commands" / "desk-agent.md": "opencode"}
    else:
        code = Path.home() / ".desk-agent"
        extra = {}
    return code, extra


def instructions(harness, code):
    """The Claude Code skill, reworded for another harness."""
    text = (HERE / "claude-skill" / "desk-agent" / "SKILL.md").read_text(encoding="utf-8")
    text = text.replace("\r\n", "\n").split("---\n", 2)[2]
    python = "python" if q.find_program("python") else "python3"
    text = text.replace('python "${CLAUDE_SKILL_DIR}/agent.py"', f'{python} "{code.as_posix()}/agent.py"')
    about = ("Hand a coding task to the desk agent (a strong model with a small context, a cheap one doing "
             "the reading) instead of doing it in this chat.")
    head = f"description: {about}\n"
    if harness == "codex":
        head = "name: desk-agent\n" + head
        text = text.replace("Task: $ARGUMENTS",
                            "Task: what the user wrote along with $desk-agent. If nothing, ask for it.")
        note = ("The agent calls models itself, so its command needs network access. If your sandbox blocks "
                "it, ask the user to approve running it outside the sandbox.")
    else:
        note = ("Give the command that runs the agent a timeout of at least 30 minutes, or it will be cut "
                "off in the middle of the job.")
    return f"---\n{head}---\n\n{note}\n{text}"


def made(harness):
    """{file to write: its bytes}"""
    code, extra = places(harness)
    files = {code / name: (HERE / name).read_bytes() for name in CODE}
    for target, source in extra.items():
        if source == "policy":
            files[target] = b"policy:\n  allow_implicit_invocation: false\n"
        elif source in ("codex", "opencode"):
            files[target] = instructions(source, code).encode("utf-8")
        else:
            files[target] = source.read_bytes()
    return files


def install(harness, config=None):
    """Writes the files. A file that differs is kept beside the new one as NAME.old."""
    files = made(harness)
    choice = places(harness)[0] / "models.json"
    if config and config != models.DEFAULT:
        files[choice] = (json.dumps(config, indent=2) + "\n").encode("utf-8")
    kept = []
    for there, content in [*files.items(), *([] if choice in files else [(choice, None)])]:
        if there.exists() and there.read_bytes() != content:
            old = there.with_name(there.name + ".old")
            shutil.copyfile(there, old)
            kept.append(old)
        if content is None:
            there.unlink(missing_ok=True)  # Claude's own models need no file
        else:
            there.parent.mkdir(parents=True, exist_ok=True)
            there.write_bytes(content)
    return kept


def remove(harness):
    """Deletes only what install() puts there; anything else in those folders stays."""
    code, extra = places(harness)
    ours = [code / name for name in (*CODE, "models.json")] + list(extra)
    for path in ours:
        path.unlink(missing_ok=True)
        path.with_name(path.name + ".old").unlink(missing_ok=True)
    shutil.rmtree(code / "__pycache__", ignore_errors=True)
    for folder in sorted({path.parent for path in ours}, key=lambda p: len(p.parts), reverse=True):
        try:
            folder.rmdir()
        except OSError:
            pass  # not there, or it holds something of the user's


def entry(spec, url=None, key_env=None, price=None):
    """The models.json entry for SERVICE:MODEL. Raises ValueError."""
    service, _, model = spec.partition(":")
    if service not in SERVICES or not model:
        raise ValueError(f"\"{spec}\" is not SERVICE:MODEL. SERVICE is one of {', '.join(SERVICES)}")
    if service in APIS:
        address, variable = APIS[service]
        found = {"provider": "api", "model": model, "url": url or address}
        if not found["url"]:
            raise ValueError(f"{service}: give its address with --thinker-url or --searcher-url")
        if key_env or variable:
            found["key_env"] = key_env or variable
    else:
        found = {"provider": service, "model": model}
    if price:
        try:
            found["price"] = [float(part) for part in price.split(",")]
        except ValueError:
            raise ValueError(f"price is two numbers like 1.25,10 (dollars per million tokens), not {price}") from None
    return found


def spec_of(found):
    """The reverse of entry(): what the user would type for it."""
    provider = found["provider"]
    if provider == "api":
        provider = next((name for name, (address, _) in APIS.items() if address == found["url"]), "api")
    return f"{provider}:{found['model']}"


def signed_in(claude, run=subprocess.run):
    """True or False as `claude auth status` says, None if it cannot be read. Costs nothing."""
    try:
        done = run([claude, "auth", "status"], capture_output=True, text=True, encoding="utf-8",
                   errors="replace", timeout=60)
        answer = json.loads(done.stdout)["loggedIn"]
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError):
        return None
    return bool(answer)


def codex_signed_in(codex, run=subprocess.run):
    """`codex login status` ends with 0 when signed in. Costs nothing."""
    try:
        return run([codex, "login", "status"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return None


def checks(config=None):
    """[(True, False or None, what was checked, what to do)]"""
    config = config or models.DEFAULT
    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    found = [(sys.version_info >= (3, 10), f"Python {version}",
              "Install Python 3.10 or newer: https://www.python.org/downloads/")]
    providers = {entry["provider"] for entry in config.values()}
    if "claude" in providers:
        claude = q.find_program("claude")
        found.append((bool(claude), "the claude command",
                      "Install Claude Code: https://code.claude.com/docs/en/setup"))
        if claude:
            ok = signed_in(claude)
            found.append((ok, "signed in" if ok is not None else "signed in (could not check)",
                          "Open a terminal (not a chat), type  claude  and then  /login . If you ran "
                          "this from inside a Claude chat, run it again from a terminal."))
    if "codex" in providers:
        codex = q.find_program("codex")
        found.append((bool(codex), "the codex command", "Install Codex: https://developers.openai.com/codex/cli"))
        if codex:
            found.append((codex_signed_in(codex), "signed in to Codex", "Run  codex login  in a terminal."))
    if "opencode" in providers:
        found.append((bool(q.find_program("opencode")), "the opencode command",
                      "Install opencode: https://opencode.ai/v1/docs . Then run  opencode auth login ."))
    if "anthropic" in providers:
        found.append((importlib.util.find_spec("anthropic") is not None, "the anthropic package",
                      "Run  pip install anthropic , and set ANTHROPIC_API_KEY."))
    for name in sorted({entry.get("key_env") for entry in config.values()} - {None}):
        found.append((bool(os.environ.get(name)), f"the key in {name}",
                      f"Set the environment variable {name} to your API key, then open a new terminal."))
    return found


def pick(question, options, default, ask):
    names = list(options)
    print(f"\n{question}")
    for number, name in enumerate(names, 1):
        print(f"  {number}. {options[name]}")
    while True:
        answer = ask(f"Number [{names.index(default) + 1}]: ").strip()
        if not answer:
            return default
        if answer.isdigit() and 1 <= int(answer) <= len(names):
            return names[int(answer) - 1]
        print("Type one of the numbers.")


def ask_model(role, harness, before, ask):
    """One role's entry, from questions. before is what it was last time, or None."""
    what = {"thinker": "THINKER (the strong model: decides and writes the code)",
            "searcher": "SEARCHER (the cheap model: finds things in the project)"}[role]
    service = spec_of(before).partition(":")[0] if before else harness if harness != "terminal" else "claude"
    service = pick(f"Where does the {what} come from?", SERVICES, service, ask)
    same = before and spec_of(before).partition(":")[0] == service
    model = before["model"] if same else SUGGESTED.get(service, {}).get(role)
    while True:
        answer = ask(f"Model name{f' [{model}]' if model else ''}: ").strip() or model
        url, key_env = (before.get("url"), before.get("key_env")) if same else (None, None)
        if answer and service in APIS and not url and not APIS[service][0]:
            url = ask("Address of its OpenAI-compatible API (it usually ends in /v1): ").strip()
        if answer and service == "api" and not same:
            key_env = ask("Environment variable that holds the key (empty if none): ").strip() or None
        try:
            found = entry(f"{service}:{answer or ''}", url, key_env)
            models.check({"thinker": found, "searcher": found})
        except ValueError as error:
            print(str(error).removeprefix("thinker: "))
            continue
        if same and before.get("price") and before["model"] == answer:
            found["price"] = before["price"]
        return found


def choose(args, harness, before, ask):
    """The two entries: from the options, else from questions, else as before, else suggested."""
    config = {}
    for role in models.ROLES:
        spec = getattr(args, role)
        url, key_env, price = (getattr(args, f"{role}_{what}") for what in ("url", "key_env", "price"))
        if spec:
            config[role] = entry(spec, url, key_env, price)
        elif url or key_env or price:
            raise ValueError(f"--{role}-url, -key-env and -price go with --{role}")
        elif ask:
            config[role] = ask_model(role, harness, (before or {}).get(role), ask)
        elif before:
            config[role] = before[role]
        else:
            service = harness if harness != "terminal" else "claude"
            if service not in SUGGESTED:
                raise ValueError(f"say which models: --thinker {service}:MODEL --searcher {service}:MODEL")
            config[role] = entry(f"{service}:{SUGGESTED[service][role]}")
    models.check(config)
    return config


def main(argv=None, ask=None):
    parser = argparse.ArgumentParser(description="Set up the desk agent.",
                                     epilog=f"SERVICE is one of: {', '.join(SERVICES)}")
    what = parser.add_mutually_exclusive_group()
    what.add_argument("--check", action="store_true", help="only check this computer")
    what.add_argument("--remove", action="store_true", help="remove what was installed")
    parser.add_argument("--harness", choices=list(HARNESSES), help="where you will use it")
    for role in models.ROLES:
        parser.add_argument(f"--{role}", metavar="SERVICE:MODEL")
        parser.add_argument(f"--{role}-url", metavar="URL")
        parser.add_argument(f"--{role}-key-env", metavar="NAME", help="environment variable with the key")
        parser.add_argument(f"--{role}-price", metavar="IN,OUT", help="dollars per million tokens")
    args = parser.parse_args(argv)
    if ask is None and sys.stdin and sys.stdin.isatty():
        ask = input
    if args.harness or args.thinker or args.searcher or args.check or args.remove:
        ask = None  # something was said in the command, so it is not asked again

    try:
        harness = args.harness
        if not harness and ask:
            harness = pick("Where will you use the desk agent?", HARNESSES, "claude", ask)
        harness = harness or "claude"
        code = places(harness)[0]
        if args.remove:
            remove(harness)
            print(f"Removed the desk agent for {HARNESSES[harness]} ({code})")
            return 0
        before = models.read(code / "models.json")
        config = choose(args, harness, before, ask)
    except ValueError as error:
        print(error)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("\nStopped. Nothing was changed. To install without questions, say where you will use it:\n"
              "  python install.py --harness claude     (or codex, opencode, terminal)")
        return 1

    print("\nChecking this computer:")
    missing = 0
    for ok, name, fix in checks(config):
        print(f"  {'ok' if ok else '??' if ok is None else 'NO'}  {name}")
        if not ok:
            print(f"      {fix}")
            missing += ok is False
    if args.check:
        return 1 if missing else 0

    kept = install(harness, config)
    used = config or models.DEFAULT
    print(f"\nInstalled for {HARNESSES[harness]} in {code}")
    print(f"  thinker:  {spec_of(used['thinker'])}\n  searcher: {spec_of(used['searcher'])}")
    if used != models.DEFAULT:
        print("Only Claude Opus with Claude Haiku has been measured. Try these two on a small task first.")
    if kept:
        print(f"{len(kept)} earlier file(s) differed; each is kept beside the new one as NAME.old")
    if missing:
        print("It will not work until what is marked NO above is fixed.")
        return 1
    task = "the total at the bottom of the report is wrong, find out why and fix it"
    start = {"claude": f"open a new Claude Code chat in your project and type:\n  /desk-agent {task}",
             "codex": f"open a new Codex chat in your project and type:\n  $desk-agent {task}",
             "opencode": f"restart opencode in your project and type:\n  /desk-agent {task}",
             "terminal": "in your project's folder, run:\n  "
                         f"python \"{code / 'agent.py'}\" \"{task}\" --root ."}[harness]
    print(f"\nNext: {start}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
