# Help wanted

This has been measured with one pair of models, in one tool, on one operating system. Anything
beyond that is news to us.

## Most useful, in order

1. **Codex.** Does `python install.py` set it up, does `$desk-agent` work, and what does the
   [benchmark](bench/README.md) say?
2. **Other services**: opencode, an API key (OpenAI, Gemini, Qwen, DeepSeek, OpenRouter, Anthropic),
   local models through Ollama or LM Studio. Which pair works, and which is too weak?
3. **macOS and Linux.** Use the agent there on a real task and say what fails.
4. **Repeat runs** of the benchmarks with Claude, and new ones. Apart from Commit0, our numbers
   mostly come from one run each.
5. **Real projects.** Larger codebases, other languages. Where did it miss something or waste
   calls?

## Reporting

Open an issue with:

- your operating system and Python version;
- the tool (Claude Code, Codex, ...) and its version;
- the thinker and searcher models;
- what you asked, what happened, and what you expected;
- for benchmark runs, the files listed under "Sending results".

Do not paste API keys, private code or the contents of `.quotegate/` from a project you cannot
share.

## Changing the code

- Python 3.10+, standard library only (the `anthropic` package is optional).
- `python -m unittest discover` must pass. The tests use stand-in models and cost nothing.
- If a change is meant to save money or improve quality, show a before and after with real models.
