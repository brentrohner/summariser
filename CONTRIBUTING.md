# Contributing

Thanks for contributing.

## Local setup

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e '.[dev]'
```

## Common commands

Run unit tests:

```bash
python -m unittest discover -s tests
```

Run the live YouTube integration test:

```bash
RUN_LIVE_TESTS=1 .venv/bin/python -m unittest tests.test_fetch_transcript_integration
```

Refresh local skill wrappers:

```bash
python install.py
```

## Contribution guidelines

- Keep the project usable from a plain source checkout.
- Prefer small, test-backed changes over broad refactors.
- Preserve compatibility for both Codex and Claude Code wrappers.
- When changing transcript selection, cache format, or JSON payload fields, update tests and `README.md` together.
- Do not commit local transcript artifacts from `output/`.
- Keep `README.md`, packaging metadata, and wrapper templates aligned when changing public installation behavior.

## Pull requests

Before opening a PR:

- run the unit tests
- update docs for any user-facing change
- mention any backward-incompatible behavior clearly
- include sample command output when changing the transcript JSON shape
