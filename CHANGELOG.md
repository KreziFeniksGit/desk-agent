# Changelog

## Unreleased

- Files up to 20 MB are read; the limit was 100 KB. A file over 500 KB gets few places in a search,
  so a data or lock file does not crowd out the code. The published results were measured with the
  old limit.
- Faster with many or large files: after an edit only what changed is indexed again, and skipped
  folders such as `node_modules` are no longer walked. This saves time, not tokens.
- Fixed: after a change to a long file of repetitive lines, lining up the line numbers could take
  minutes.
- Corrected the cost comparison. The published figures priced plain Claude Code as a claude.ai
  subscription bills it. With an API key it is cheaper, so desk-agent saves less: 1.4 times on the six
  Commit0 libraries, not 1.8. [README.md](README.md#benchmark-results) now shows both. No runs changed.
- Fixed: on Python 3.10 and 3.11 the agent did not start, and on Windows it could not have found the
  `claude` program there.
- Fixed a test that usually failed unless `PYTHONDONTWRITEBYTECODE` was set.
- Added a GitHub Actions workflow that runs the tests on Linux, Windows and macOS.

## 0.1.0

First release. Early: measured with Claude Opus and Claude Haiku in Claude Code, on Windows.

- A coding agent in which a strong model (the thinker) sees only what it asks for, and a cheap model
  (the searcher) finds things in the project for it.
- `/desk-agent` and `desk-chat` skills for Claude Code, installed by `install.py`.
- Changes are listed by the program and can be undone. Questions, plans, rules and several tasks at
  once are supported.
- Connections to Codex, opencode, API keys and local models, **not yet tried** with the real
  services.
- A benchmark in [bench/](bench/README.md) and measured results in [RESULTS.md](RESULTS.md).
