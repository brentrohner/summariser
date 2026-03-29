#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import time
import warnings
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlparse
from urllib.request import urlopen

YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "www.youtu.be",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
}

VIDEO_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{11}$")
DEFAULT_TIMEOUT_SECONDS = 10
TITLE_ENDPOINT = "https://www.youtube.com/oembed?format=json&url={url}"
DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parents[1] / "output" / "transcripts"
INLINE_TRANSCRIPT_CHAR_LIMIT = 12000
CHUNK_CHAR_LIMIT = 8000
CACHE_TTL_SECONDS = 60 * 60 * 6
CACHE_MANIFEST_VERSION = 2

warnings.filterwarnings(
    "ignore",
    message=r"urllib3 v2 only supports OpenSSL 1\.1\.1\+.*",
    category=Warning,
)

try:
    from urllib3.exceptions import NotOpenSSLWarning

    warnings.filterwarnings("ignore", category=NotOpenSSLWarning)
except ImportError:
    pass

try:
    from youtube_transcript_api import YouTubeTranscriptApi
except ImportError:
    YouTubeTranscriptApi = None  # type: ignore[assignment]


def normalize_preferred_languages(values: Optional[Iterable[str]]) -> List[str]:
    normalized: List[str] = []
    for value in values or []:
        for part in str(value).split(","):
            cleaned = part.strip().lower()
            if cleaned and cleaned not in normalized:
                normalized.append(cleaned)
    return normalized


def normalize_youtube_url(url: str) -> Dict[str, str]:
    raw_url = url.strip()
    if not raw_url:
        raise ValueError("YouTube URL is required.")

    parsed = urlparse(raw_url)
    if not parsed.scheme:
        parsed = urlparse(f"https://{raw_url}")

    host = parsed.netloc.lower()
    if host not in YOUTUBE_HOSTS:
        raise ValueError("Only standard YouTube URLs are supported.")

    path = parsed.path.strip("/")
    video_id: Optional[str] = None

    if host.endswith("youtu.be"):
        video_id = path.split("/")[0] if path else None
    elif path == "watch":
        video_id = parse_qs(parsed.query).get("v", [None])[0]
    elif path.startswith(("shorts/", "embed/", "live/", "v/")):
        video_id = path.split("/", 1)[1].split("/")[0]

    if not video_id or not VIDEO_ID_PATTERN.match(video_id):
        raise ValueError("Could not extract a valid YouTube video id.")

    return {
        "video_id": video_id,
        "normalized_url": f"https://www.youtube.com/watch?v={video_id}",
    }


def fetch_title(normalized_url: str, timeout: int = DEFAULT_TIMEOUT_SECONDS) -> Optional[str]:
    request_url = TITLE_ENDPOINT.format(url=quote(normalized_url, safe=""))
    try:
        with urlopen(request_url, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, json.JSONDecodeError):
        return None

    title = payload.get("title")
    return title.strip() if isinstance(title, str) and title.strip() else None


def transcript_error_details(error: Exception) -> Dict[str, str]:
    error_name = type(error).__name__
    error_message = str(error).strip() or error_name
    mapping = {
        "InvalidVideoId": "invalid_url",
        "TranscriptsDisabled": "transcripts_disabled",
        "NoTranscriptFound": "transcript_unavailable",
        "CouldNotRetrieveTranscript": "transcript_unavailable",
        "VideoUnavailable": "video_unavailable",
        "VideoUnplayable": "video_unavailable",
        "AgeRestricted": "age_restricted",
        "IpBlocked": "youtube_request_failed",
        "RequestBlocked": "youtube_request_failed",
        "YouTubeRequestFailed": "youtube_request_failed",
        "PoTokenRequired": "transcript_unavailable",
    }
    return {
        "error_code": mapping.get(error_name, "transcript_fetch_failed"),
        "error_message": error_message,
    }


def normalize_transcript_snippets(snippets: Iterable[Any]) -> List[Dict[str, Any]]:
    normalized_snippets: List[Dict[str, Any]] = []
    for snippet in snippets:
        text = getattr(snippet, "text", "")
        cleaned_text = re.sub(r"\s+", " ", str(text)).strip()
        if not cleaned_text:
            continue
        normalized_snippets.append(
            {
                "text": cleaned_text,
                "start": float(getattr(snippet, "start", 0.0)),
                "duration": float(getattr(snippet, "duration", 0.0)),
            }
        )
    return normalized_snippets


def flatten_transcript(snippets: Iterable[Any]) -> str:
    return "\n".join(snippet["text"] for snippet in normalize_transcript_snippets(snippets))


def format_timestamp(seconds: float) -> str:
    total_seconds = max(int(seconds), 0)
    hours, remainder = divmod(total_seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_timestamped_line(snippet: Dict[str, Any]) -> str:
    return f"[{format_timestamp(snippet['start'])}] {snippet['text']}"


def render_timestamped_transcript(snippets: Sequence[Dict[str, Any]]) -> str:
    return "\n".join(format_timestamped_line(snippet) for snippet in snippets)


def chunk_transcript_text(transcript_text: str, *, max_chars: int = CHUNK_CHAR_LIMIT) -> List[str]:
    snippet_like = [{"text": line, "start": 0.0, "duration": 0.0} for line in transcript_text.splitlines()]
    return [chunk["text"] for chunk in chunk_transcript_snippets(snippet_like, max_chars=max_chars)]


def chunk_transcript_snippets(
    snippets: Sequence[Dict[str, Any]],
    *,
    max_chars: int = CHUNK_CHAR_LIMIT,
) -> List[Dict[str, Any]]:
    chunks: List[Dict[str, Any]] = []
    current_snippets: List[Dict[str, Any]] = []
    current_length = 0

    for snippet in snippets:
        line = format_timestamped_line(snippet)
        line_length = len(line) + (1 if current_snippets else 0)
        if current_snippets and current_length + line_length > max_chars:
            chunks.append(build_chunk_payload(current_snippets))
            current_snippets = [snippet]
            current_length = len(line)
            continue

        current_snippets.append(snippet)
        current_length += line_length

    if current_snippets:
        chunks.append(build_chunk_payload(current_snippets))

    return chunks


def build_chunk_payload(snippets: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    lines = [format_timestamped_line(snippet) for snippet in snippets]
    text = "\n".join(lines)
    end_seconds = snippets[-1]["start"] + snippets[-1]["duration"]
    return {
        "start_seconds": snippets[0]["start"],
        "end_seconds": end_seconds,
        "start_timestamp": format_timestamp(snippets[0]["start"]),
        "end_timestamp": format_timestamp(end_seconds),
        "snippet_count": len(snippets),
        "char_count": len(text),
        "text": text,
    }


def describe_transcript(transcript: Any) -> Dict[str, Any]:
    return {
        "language": getattr(transcript, "language", None),
        "language_code": getattr(transcript, "language_code", None),
        "is_generated": bool(getattr(transcript, "is_generated", False)),
    }


def select_transcript(
    transcripts: Sequence[Any],
    *,
    preferred_languages: Sequence[str],
) -> Tuple[Any, str]:
    manual = [transcript for transcript in transcripts if not getattr(transcript, "is_generated", False)]
    generated = [transcript for transcript in transcripts if getattr(transcript, "is_generated", False)]

    for language_code in preferred_languages:
        for pool, reason in (
            (manual, "preferred_manual_language"),
            (generated, "preferred_generated_language"),
        ):
            match = next(
                (
                    transcript
                    for transcript in pool
                    if str(getattr(transcript, "language_code", "")).lower() == language_code
                ),
                None,
            )
            if match is not None:
                return match, reason

    if manual:
        return manual[0], "first_available_manual"
    if generated:
        return generated[0], "first_available_generated"
    raise LookupError("No transcript is available for this video.")


def build_cache_key(preferred_languages: Sequence[str]) -> str:
    if not preferred_languages:
        return "auto"
    safe_parts = [re.sub(r"[^a-z0-9_-]+", "_", language) for language in preferred_languages]
    return "__".join(safe_parts)


def build_artifact_dir(
    *,
    video_id: str,
    preferred_languages: Sequence[str],
    output_dir: Optional[Path] = None,
) -> Path:
    output_dir = output_dir or DEFAULT_OUTPUT_DIR
    return output_dir / video_id / build_cache_key(preferred_languages)


def load_cached_payload(
    *,
    video_id: str,
    preferred_languages: Sequence[str],
    output_dir: Optional[Path] = None,
    ttl_seconds: int = CACHE_TTL_SECONDS,
) -> Optional[Dict[str, Any]]:
    artifact_dir = build_artifact_dir(
        video_id=video_id,
        preferred_languages=preferred_languages,
        output_dir=output_dir,
    )
    manifest_path = artifact_dir / "manifest.json"
    if not manifest_path.exists():
        return None

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None

    if manifest.get("manifest_version") != CACHE_MANIFEST_VERSION:
        return None
    cached_at = manifest.get("cached_at")
    if not isinstance(cached_at, (int, float)):
        return None
    if time.time() - float(cached_at) > ttl_seconds:
        return None

    payload = manifest.get("payload")
    if not isinstance(payload, dict):
        return None

    required_paths = [
        payload.get("transcript_path"),
        payload.get("transcript_manifest_path"),
        *payload.get("transcript_chunk_paths", []),
    ]
    for path in required_paths:
        if path and not Path(path).exists():
            return None

    cached_payload = dict(payload)
    cached_payload.pop("target_dir", None)
    cached_payload["cache_hit"] = True
    return cached_payload


def write_cache_manifest(
    *,
    manifest_path: Path,
    preferred_languages: Sequence[str],
    payload: Dict[str, Any],
    chunk_metadata: Sequence[Dict[str, Any]],
) -> None:
    manifest = {
        "manifest_version": CACHE_MANIFEST_VERSION,
        "cached_at": int(time.time()),
        "preferred_languages": list(preferred_languages),
        "payload": payload,
        "chunks": list(chunk_metadata),
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")


def persist_transcript_artifacts(
    transcript_snippets: Sequence[Dict[str, Any]],
    *,
    video_id: str,
    preferred_languages: Sequence[str],
    output_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    target_dir = build_artifact_dir(
        video_id=video_id,
        preferred_languages=preferred_languages,
        output_dir=output_dir,
    )
    shutil.rmtree(target_dir, ignore_errors=True)
    target_dir.mkdir(parents=True, exist_ok=True)

    timestamped_transcript_text = render_timestamped_transcript(transcript_snippets)
    full_path = target_dir / "transcript.txt"
    full_path.write_text(timestamped_transcript_text, encoding="utf-8")

    chunk_paths: List[str] = []
    chunk_metadata: List[Dict[str, Any]] = []
    chunk_payloads = chunk_transcript_snippets(transcript_snippets)
    for index, chunk in enumerate(chunk_payloads, start=1):
        chunk_path = target_dir / f"chunk-{index:03d}.txt"
        chunk_body = "\n".join(
            [
                f"# Transcript Chunk {index}",
                f"Range: {chunk['start_timestamp']} to {chunk['end_timestamp']}",
                f"Snippets: {chunk['snippet_count']}",
                f"Characters: {chunk['char_count']}",
                "",
                "## Transcript",
                chunk["text"],
                "",
            ]
        )
        chunk_path.write_text(chunk_body, encoding="utf-8")
        chunk_paths.append(str(chunk_path))
        chunk_metadata.append(
            {
                "chunk_id": index,
                "path": str(chunk_path),
                "start_seconds": chunk["start_seconds"],
                "end_seconds": chunk["end_seconds"],
                "start_timestamp": chunk["start_timestamp"],
                "end_timestamp": chunk["end_timestamp"],
                "snippet_count": chunk["snippet_count"],
                "char_count": chunk["char_count"],
            }
        )

    manifest_path = target_dir / "manifest.json"

    return {
        "target_dir": str(target_dir),
        "transcript_path": str(full_path),
        "transcript_manifest_path": str(manifest_path),
        "transcript_chunk_paths": chunk_paths,
        "transcript_chunk_count": len(chunk_paths),
        "transcript_chunks": chunk_metadata,
        "timestamped_transcript_text": timestamped_transcript_text,
    }


def fetch_transcript_payload(
    url: str,
    *,
    preferred_languages: Optional[Sequence[str]] = None,
    refresh: bool = False,
) -> Dict[str, Any]:
    normalized_languages = normalize_preferred_languages(preferred_languages)
    payload: Dict[str, Any] = {
        "ok": False,
        "input_url": url,
        "normalized_url": None,
        "video_id": None,
        "title": None,
        "transcript_language": None,
        "transcript_language_name": None,
        "transcript_text": None,
        "transcript_preview": None,
        "transcript_path": None,
        "transcript_manifest_path": None,
        "transcript_chunk_paths": [],
        "transcript_chunk_count": 0,
        "transcript_char_count": 0,
        "transcript_snippet_count": 0,
        "selected_transcript_is_generated": None,
        "selection_reason": None,
        "available_transcripts": [],
        "preferred_languages": list(normalized_languages),
        "cache_hit": False,
        "error_code": None,
        "error_message": None,
    }

    try:
        normalized = normalize_youtube_url(url)
    except ValueError as error:
        payload.update(
            {
                "error_code": "invalid_url",
                "error_message": str(error),
            }
        )
        return payload

    payload.update(normalized)
    if not refresh:
        cached_payload = load_cached_payload(
            video_id=normalized["video_id"],
            preferred_languages=normalized_languages,
        )
        if cached_payload is not None:
            cached_payload["input_url"] = url
            cached_payload["normalized_url"] = normalized["normalized_url"]
            cached_payload["video_id"] = normalized["video_id"]
            return cached_payload

    payload["title"] = fetch_title(normalized["normalized_url"])

    if YouTubeTranscriptApi is None:
        payload.update(
            {
                "error_code": "missing_dependency",
                "error_message": "youtube-transcript-api is not installed. Run python3 install.py first.",
            }
        )
        return payload

    api = YouTubeTranscriptApi()
    try:
        transcript_list = api.list(normalized["video_id"])
        transcripts = sorted(
            list(transcript_list),
            key=lambda transcript: (
                bool(getattr(transcript, "is_generated", False)),
                str(getattr(transcript, "language_code", "")).lower(),
                str(getattr(transcript, "language", "")).lower(),
            ),
        )
        payload["available_transcripts"] = [describe_transcript(transcript) for transcript in transcripts]
        transcript, selection_reason = select_transcript(
            transcripts,
            preferred_languages=normalized_languages,
        )
        fetched = transcript.fetch()
    except LookupError:
        payload.update(
            {
                "error_code": "transcript_unavailable",
                "error_message": "No transcript is available for this video.",
            }
        )
        return payload
    except Exception as error:  # pragma: no cover - library-specific behavior
        payload.update(transcript_error_details(error))
        return payload

    transcript_snippets = normalize_transcript_snippets(fetched)
    artifact_payload = persist_transcript_artifacts(
        transcript_snippets,
        video_id=normalized["video_id"],
        preferred_languages=normalized_languages,
    )
    artifact_payload.pop("target_dir", None)
    timestamped_transcript_text = artifact_payload.pop("timestamped_transcript_text")
    chunk_metadata = artifact_payload.pop("transcript_chunks")
    inline_text = (
        timestamped_transcript_text
        if len(timestamped_transcript_text) <= INLINE_TRANSCRIPT_CHAR_LIMIT
        else None
    )

    payload.update(
        {
            "ok": True,
            "transcript_language": getattr(fetched, "language_code", None),
            "transcript_language_name": getattr(fetched, "language", None),
            "transcript_text": inline_text,
            "transcript_preview": timestamped_transcript_text[:500].strip() or None,
            "transcript_char_count": len(timestamped_transcript_text),
            "transcript_snippet_count": len(transcript_snippets),
            "selected_transcript_is_generated": bool(getattr(fetched, "is_generated", False)),
            "selection_reason": selection_reason,
            **artifact_payload,
        }
    )
    write_cache_manifest(
        manifest_path=Path(payload["transcript_manifest_path"]),
        preferred_languages=normalized_languages,
        payload=payload,
        chunk_metadata=chunk_metadata,
    )
    return payload


def parse_args(argv: Optional[Iterable[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Fetch a YouTube transcript as JSON.")
    parser.add_argument("youtube_url", help="A YouTube watch, short, embed, or youtu.be URL.")
    parser.add_argument(
        "--preferred-language",
        action="append",
        default=[],
        help="Prefer one or more transcript languages. Can be repeated or comma-separated.",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Ignore cached transcript artifacts and fetch fresh transcript data.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit the transcript payload as JSON. This is the primary integration mode.",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Iterable[str]] = None) -> int:
    args = parse_args(argv)
    payload = fetch_transcript_payload(
        args.youtube_url,
        preferred_languages=args.preferred_language,
        refresh=args.refresh,
    )

    if args.json:
        json.dump(payload, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
        return 0 if payload["ok"] else 1

    if payload["ok"]:
        text_output = payload["transcript_text"]
        if text_output is None and payload["transcript_path"]:
            text_output = Path(payload["transcript_path"]).read_text(encoding="utf-8")
        sys.stdout.write(text_output or "")
        if text_output:
            sys.stdout.write("\n")
        return 0

    sys.stderr.write(f"{payload['error_code']}: {payload['error_message']}\n")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
