# `summarise` Skill Bundle

`summarise` is a portable YouTube transcript summariser skill for Codex and Claude Code. It fetches transcripts, caches and chunks long videos, and gives both hosts a stable manifest to summarize from.

This repository contains one Python package plus two thin wrappers:

- Codex skill wrapper installed under `~/.codex/skills/summarise`
- Claude Code skill wrapper installed under `~/.claude/skills/summarise`

The wrappers point back to this repository's runtime and fetcher script so the repo stays the single source of truth.

## Status

- Python `3.9+`
- source-checkout friendly
- CI-ready for GitHub Actions
- MIT licensed

## Requirements

- Python `3.9+`
- `pip`
- Internet access

## Install

Run the installer from the repository root:

```bash
python3 install.py
```

Limit installation to one host if needed:

```bash
python3 install.py --host codex
python3 install.py --host claude
```

The installer will:

- create `.venv/`
- install the runtime dependency into that venv
- write the Codex wrapper
- write the Claude Code wrapper

If you move this repository later, run `python3 install.py` again so the installed wrappers get the new absolute paths.

## Usage

Codex:

```text
$summarise https://www.youtube.com/watch?v=VIDEO_ID
```

Claude Code:

```text
/summarise https://www.youtube.com/watch?v=VIDEO_ID
```

Both wrappers:

- fetch the transcript first with the bundled Python tool
- stop with a clear error if the video has no transcript
- summarize in the user's prompt language
- use `Overview`, `Key Points`, and `Takeaways`

If you install the package into an environment, these console entry points are also available:

```bash
summarise-fetch-transcript "https://www.youtube.com/watch?v=VIDEO_ID" --json
summarise-skill-install --host both
```

## Direct transcript fetcher

You can call the shared fetcher directly:

```bash
python3 fetch_transcript.py "https://www.youtube.com/watch?v=VIDEO_ID" --json
```

Prefer a language and ignore cache if needed:

```bash
python3 fetch_transcript.py "https://www.youtube.com/watch?v=VIDEO_ID" --json --preferred-language en --refresh
```

The JSON payload shape is:

- `ok`
- `input_url`
- `normalized_url`
- `video_id`
- `title`
- `transcript_language`
- `transcript_language_name`
- `transcript_text`
- `transcript_preview`
- `transcript_path`
- `transcript_manifest_path`
- `transcript_chunk_paths`
- `transcript_chunk_count`
- `transcript_char_count`
- `transcript_snippet_count`
- `selected_transcript_is_generated`
- `selection_reason`
- `available_transcripts`
- `preferred_languages`
- `cache_hit`
- `error_code`
- `error_message`

For shorter videos, `transcript_text` is returned inline.

For longer videos, the fetcher writes:

- a full transcript file at `transcript_path`
- a manifest file at `transcript_manifest_path`
- chunk files listed in `transcript_chunk_paths`

and sets `transcript_text` to `null` so host tools do not have to ingest one oversized tool-result file.

The manifest contains chunk ordering and timestamp metadata so Codex and Claude Code can summarize long videos with a fixed map-reduce flow.

## Development

Set up a contributor environment:

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e '.[dev]'
```

Project layout:

- [`summarise_skill/`](./summarise_skill) is the package source of truth
- [`fetch_transcript.py`](./fetch_transcript.py) and [`install.py`](./install.py) are source-checkout compatibility shims
- [`tests/`](./tests) contains unit and integration coverage
- [`.github/workflows/ci.yml`](./.github/workflows/ci.yml) defines the CI run

See [CONTRIBUTING.md](./CONTRIBUTING.md) for contribution workflow.

## Tests

Run unit tests:

```bash
python3 -m unittest discover -s tests
```

Run the live integration test after installing dependencies:

```bash
RUN_LIVE_TESTS=1 .venv/bin/python -m unittest tests.test_fetch_transcript_integration
```

## License

MIT. See [LICENSE](./LICENSE).
