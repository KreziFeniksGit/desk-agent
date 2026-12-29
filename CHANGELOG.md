# Changelog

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
