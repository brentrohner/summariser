#!/usr/bin/env python3
from __future__ import annotations

import argparse
import html
import json
import re
import shutil
import sys
import time
import warnings
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlparse, urlunparse
from urllib.request import Request, urlopen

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
APPLE_PODCAST_HOSTS = {
    "podcasts.apple.com",
}

VIDEO_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{11}$")
APPLE_ID_PATTERN = re.compile(r"^\d+$")
APPLE_SERIALIZED_DATA_PATTERN = re.compile(
    r'<script[^>]+id=["\']serialized-server-data["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)
TAG_PATTERN = re.compile(r"</?[^>]+>")
TIMESTAMP_PATTERN = re.compile(r"^(?:(\d{1,2}):)?(\d{2}):(\d{2})(?:[.,](\d{1,3}))?$")

DEFAULT_TIMEOUT_SECONDS = 10
TITLE_ENDPOINT = "https://www.youtube.com/oembed?format=json&url={url}"
DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parents[1] / "output" / "transcripts"
INLINE_TRANSCRIPT_CHAR_LIMIT = 12000
CHUNK_CHAR_LIMIT = 8000
CACHE_TTL_SECONDS = 60 * 60 * 6
CACHE_MANIFEST_VERSION = 3
DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-GB,en-US;q=0.9,en;q=0.8",
}
XML_LANG_ATTR = "{http://www.w3.org/XML/1998/namespace}lang"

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


class TranscriptFetchError(Exception):
    def __init__(self, error_code: str, error_message: str) -> None:
        super().__init__(error_message)
        self.error_code = error_code
        self.error_message = error_message


def normalize_preferred_languages(values: Optional[Iterable[str]]) -> List[str]:
    normalized: List[str] = []
    for value in values or []:
        for part in str(value).split(","):
            cleaned = normalize_language_code(part)
            if cleaned and cleaned not in normalized:
                normalized.append(cleaned)
    return normalized


def normalize_language_code(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    cleaned = str(value).strip().lower().replace("_", "-")
    return cleaned or None


def parse_input_url(url: str) -> Any:
    raw_url = url.strip()
    if not raw_url:
        raise ValueError("A YouTube or Apple Podcasts episode URL is required.")

    parsed = urlparse(raw_url)
    if not parsed.scheme:
        parsed = urlparse(f"https://{raw_url}")
    return parsed


def detect_source(url: str) -> str:
    host = parse_input_url(url).netloc.lower()
    if host in YOUTUBE_HOSTS:
        return "youtube"
    if host in APPLE_PODCAST_HOSTS:
        return "apple_podcasts"
    raise ValueError("Only YouTube URLs and Apple Podcasts episode URLs are supported.")


def normalize_youtube_url(url: str) -> Dict[str, str]:
    parsed = parse_input_url(url)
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
        "source": "youtube",
        "content_id": video_id,
        "video_id": video_id,
        "episode_id": None,
        "show_id": None,
        "normalized_url": f"https://www.youtube.com/watch?v={video_id}",
    }


def normalize_apple_podcast_url(url: str) -> Dict[str, Optional[str]]:
    parsed = parse_input_url(url)
    host = parsed.netloc.lower()
    if host not in APPLE_PODCAST_HOSTS:
        raise ValueError("Only standard Apple Podcasts episode URLs are supported.")

    query = parse_qs(parsed.query)
    episode_id = query.get("i", [None])[0]
    if not episode_id or not APPLE_ID_PATTERN.match(str(episode_id)):
        raise ValueError("Could not extract a valid Apple Podcasts episode id.")

    path = parsed.path or "/"
    show_id = None
    for segment in reversed([part for part in path.split("/") if part]):
        if segment.startswith("id") and APPLE_ID_PATTERN.match(segment[2:]):
            show_id = segment[2:]
            break

    return {
        "source": "apple_podcasts",
        "content_id": str(episode_id),
        "episode_id": str(episode_id),
        "show_id": show_id,
        "video_id": None,
        "normalized_url": urlunparse(("https", host, path, "", f"i={episode_id}", "")),
    }


def normalize_supported_url(url: str) -> Dict[str, Optional[str]]:
    source = detect_source(url)
    if source == "youtube":
        return normalize_youtube_url(url)
    return normalize_apple_podcast_url(url)


def fetch_url_text(
    url: str,
    *,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    headers: Optional[Dict[str, str]] = None,
) -> Tuple[str, Optional[str]]:
    request = Request(url, headers=headers or {})
    with urlopen(request, timeout=timeout) as response:
        payload = response.read()
        content_type = response.headers.get("Content-Type")
        charset = response.headers.get_content_charset() or "utf-8"
    return payload.decode(charset, errors="replace"), content_type


def fetch_title(normalized_url: str, timeout: int = DEFAULT_TIMEOUT_SECONDS) -> Optional[str]:
    request_url = TITLE_ENDPOINT.format(url=quote(normalized_url, safe=""))
    try:
        payload_text, _ = fetch_url_text(request_url, timeout=timeout)
        payload = json.loads(payload_text)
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


def describe_podcast_transcript(candidate: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "language": candidate.get("language"),
        "language_code": candidate.get("language_code"),
        "is_generated": False,
        "mime_type": candidate.get("type"),
        "url": candidate.get("url"),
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
    preferred_languages: Sequence[str],
    output_dir: Optional[Path] = None,
    source: str = "youtube",
    content_id: Optional[str] = None,
    video_id: Optional[str] = None,
) -> Path:
    resolved_content_id = content_id or video_id
    if not resolved_content_id:
        raise ValueError("content_id is required to build a transcript artifact directory.")

    output_dir = output_dir or DEFAULT_OUTPUT_DIR
    return output_dir / source / resolved_content_id / build_cache_key(preferred_languages)


def load_cached_payload(
    *,
    preferred_languages: Sequence[str],
    output_dir: Optional[Path] = None,
    ttl_seconds: int = CACHE_TTL_SECONDS,
    source: str = "youtube",
    content_id: Optional[str] = None,
    video_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    artifact_dir = build_artifact_dir(
        preferred_languages=preferred_languages,
        output_dir=output_dir,
        source=source,
        content_id=content_id,
        video_id=video_id,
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
    preferred_languages: Sequence[str],
    output_dir: Optional[Path] = None,
    source: str = "youtube",
    content_id: Optional[str] = None,
    video_id: Optional[str] = None,
) -> Dict[str, Any]:
    target_dir = build_artifact_dir(
        preferred_languages=preferred_languages,
        output_dir=output_dir,
        source=source,
        content_id=content_id,
        video_id=video_id,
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


def iter_dicts(value: Any) -> Iterable[Dict[str, Any]]:
    if isinstance(value, dict):
        yield value
        for nested in value.values():
            yield from iter_dicts(nested)
    elif isinstance(value, list):
        for item in value:
            yield from iter_dicts(item)


def find_nested_string(value: Any, keys: Sequence[str]) -> Optional[str]:
    key_set = set(keys)
    for node in iter_dicts(value):
        for key, nested_value in node.items():
            if key in key_set and isinstance(nested_value, str) and nested_value.strip():
                return nested_value.strip()
    return None


def parse_apple_serialized_server_data(page_html: str) -> Any:
    match = APPLE_SERIALIZED_DATA_PATTERN.search(page_html)
    if match is None:
        raise TranscriptFetchError(
            "apple_podcast_metadata_unavailable",
            "Could not locate Apple Podcasts episode metadata on the public page.",
        )

    raw_json = match.group(1).strip()
    try:
        return json.loads(raw_json)
    except json.JSONDecodeError:
        try:
            return json.loads(html.unescape(raw_json))
        except json.JSONDecodeError as error:
            raise TranscriptFetchError(
                "apple_podcast_metadata_unavailable",
                "Could not parse Apple Podcasts episode metadata from the public page.",
            ) from error


def score_apple_episode_candidate(node: Dict[str, Any]) -> int:
    score = 0
    if find_nested_string(node, ("guid",)):
        score += 4
    if find_nested_string(node, ("feedUrl",)):
        score += 3
    if find_nested_string(node, ("title", "name")):
        score += 2
    if find_nested_string(node, ("storeUrl", "url", "shareUrl")):
        score += 1
    return score


def extract_apple_episode_metadata(page_html: str, episode_id: str) -> Dict[str, Optional[str]]:
    server_data = parse_apple_serialized_server_data(page_html)
    candidates = [
        node
        for node in iter_dicts(server_data)
        if any(str(node.get(key)) == episode_id for key in ("contentId", "adamId", "id", "offerAdamId"))
    ]
    if not candidates:
        raise TranscriptFetchError(
            "apple_podcast_metadata_unavailable",
            "Could not find this Apple Podcasts episode in the public page metadata.",
        )

    episode_node = max(candidates, key=score_apple_episode_candidate)
    title = find_nested_string(episode_node, ("title", "name"))
    guid = find_nested_string(episode_node, ("guid",))
    feed_url = find_nested_string(episode_node, ("feedUrl",))
    show_id = None
    for node in iter_dicts(episode_node):
        if isinstance(node.get("feedUrl"), str):
            for key in ("adamId", "contentId", "id"):
                candidate_id = node.get(key)
                if candidate_id is not None and str(candidate_id).isdigit() and str(candidate_id) != episode_id:
                    show_id = str(candidate_id)
                    break
        if show_id:
            break

    if not guid:
        raise TranscriptFetchError(
            "apple_podcast_metadata_unavailable",
            "Could not determine the episode guid from the Apple Podcasts page.",
        )
    if not feed_url:
        raise TranscriptFetchError(
            "podcast_feed_unavailable",
            "Could not determine the podcast feed for this Apple Podcasts episode.",
        )

    return {
        "episode_id": episode_id,
        "title": title,
        "guid": guid,
        "feed_url": feed_url,
        "show_id": show_id,
    }


def local_name(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def clean_caption_text(text: str) -> str:
    without_tags = TAG_PATTERN.sub("", text)
    return re.sub(r"\s+", " ", html.unescape(without_tags)).strip()


def parse_timed_value(raw_value: str) -> float:
    value = raw_value.strip().split(" ", 1)[0]
    match = TIMESTAMP_PATTERN.match(value)
    if not match:
        raise ValueError(f"Unsupported timestamp: {raw_value}")

    hours = int(match.group(1) or 0)
    minutes = int(match.group(2))
    seconds = int(match.group(3))
    fractional = match.group(4) or "0"
    milliseconds = int(fractional.ljust(3, "0")[:3])
    return (hours * 3600) + (minutes * 60) + seconds + (milliseconds / 1000)


def parse_ttml_duration(raw_value: str) -> float:
    value = raw_value.strip()
    if value.endswith("ms"):
        return float(value[:-2]) / 1000
    if value.endswith("s"):
        return float(value[:-1])
    if value.endswith("m"):
        return float(value[:-1]) * 60
    if value.endswith("h"):
        return float(value[:-1]) * 3600
    return parse_timed_value(value)


def parse_vtt_transcript(raw_text: str) -> List[Dict[str, Any]]:
    normalized_text = raw_text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    snippets: List[Dict[str, Any]] = []

    for block in re.split(r"\n{2,}", normalized_text):
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        if lines[0].startswith(("WEBVTT", "NOTE", "STYLE", "REGION")):
            continue

        timestamp_index = next((index for index, line in enumerate(lines) if "-->" in line), None)
        if timestamp_index is None:
            continue

        start_raw, end_raw = [part.strip() for part in lines[timestamp_index].split("-->", 1)]
        try:
            start_seconds = parse_timed_value(start_raw)
            end_seconds = parse_timed_value(end_raw)
        except ValueError:
            continue

        text = clean_caption_text(" ".join(lines[timestamp_index + 1 :]))
        if not text:
            continue

        snippets.append(
            {
                "text": text,
                "start": start_seconds,
                "duration": max(end_seconds - start_seconds, 0.0),
            }
        )

    return snippets


def parse_srt_transcript(raw_text: str) -> List[Dict[str, Any]]:
    normalized_text = raw_text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    snippets: List[Dict[str, Any]] = []

    for block in re.split(r"\n{2,}", normalized_text):
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines:
            continue

        timestamp_index = next((index for index, line in enumerate(lines) if "-->" in line), None)
        if timestamp_index is None:
            continue

        start_raw, end_raw = [part.strip() for part in lines[timestamp_index].split("-->", 1)]
        try:
            start_seconds = parse_timed_value(start_raw)
            end_seconds = parse_timed_value(end_raw)
        except ValueError:
            continue

        text = clean_caption_text(" ".join(lines[timestamp_index + 1 :]))
        if not text:
            continue

        snippets.append(
            {
                "text": text,
                "start": start_seconds,
                "duration": max(end_seconds - start_seconds, 0.0),
            }
        )

    return snippets


def parse_ttml_transcript(raw_text: str) -> List[Dict[str, Any]]:
    try:
        root = ET.fromstring(raw_text)
    except ET.ParseError as error:
        raise TranscriptFetchError(
            "transcript_fetch_failed",
            "Could not parse the TTML transcript file.",
        ) from error

    snippets: List[Dict[str, Any]] = []
    for element in root.iter():
        if local_name(element.tag) != "p":
            continue

        begin = element.attrib.get("begin")
        end = element.attrib.get("end")
        duration = element.attrib.get("dur")
        if not begin:
            continue

        try:
            start_seconds = parse_timed_value(begin)
            if end:
                end_seconds = parse_timed_value(end)
            elif duration:
                end_seconds = start_seconds + parse_ttml_duration(duration)
            else:
                end_seconds = start_seconds
        except ValueError:
            continue

        text = clean_caption_text(" ".join(element.itertext()))
        if not text:
            continue

        snippets.append(
            {
                "text": text,
                "start": start_seconds,
                "duration": max(end_seconds - start_seconds, 0.0),
            }
        )

    return snippets


def parse_plaintext_transcript(raw_text: str) -> List[Dict[str, Any]]:
    snippets: List[Dict[str, Any]] = []
    for index, line in enumerate(raw_text.splitlines()):
        cleaned = clean_caption_text(line)
        if cleaned:
            snippets.append({"text": cleaned, "start": float(index), "duration": 0.0})

    if snippets:
        return snippets

    cleaned = clean_caption_text(raw_text)
    if cleaned:
        return [{"text": cleaned, "start": 0.0, "duration": 0.0}]
    return []


def infer_transcript_format(
    *,
    url: str,
    declared_type: Optional[str],
    content_type: Optional[str],
    raw_text: str,
) -> str:
    candidates = " ".join(
        part.lower()
        for part in (declared_type or "", content_type or "", url.lower())
        if part
    )
    stripped = raw_text.lstrip()
    stripped_lower = stripped.lower()

    if "vtt" in candidates or stripped.startswith("WEBVTT"):
        return "vtt"
    if "srt" in candidates:
        return "srt"
    if "ttml" in candidates or (stripped_lower.startswith("<?xml") and "<tt" in stripped_lower[:500]):
        return "ttml"
    if stripped_lower.startswith("<tt"):
        return "ttml"
    return "text"


def parse_external_transcript(
    raw_text: str,
    *,
    url: str,
    declared_type: Optional[str] = None,
    content_type: Optional[str] = None,
) -> List[Dict[str, Any]]:
    transcript_format = infer_transcript_format(
        url=url,
        declared_type=declared_type,
        content_type=content_type,
        raw_text=raw_text,
    )
    if transcript_format == "vtt":
        return parse_vtt_transcript(raw_text)
    if transcript_format == "srt":
        return parse_srt_transcript(raw_text)
    if transcript_format == "ttml":
        return parse_ttml_transcript(raw_text)
    return parse_plaintext_transcript(raw_text)


def podcast_transcript_rank(candidate: Dict[str, Any]) -> Tuple[int, str]:
    mime_type = str(candidate.get("type") or "").lower()
    if "vtt" in mime_type:
        rank = 0
    elif "srt" in mime_type:
        rank = 1
    elif mime_type.startswith("text/"):
        rank = 2
    elif "ttml" in mime_type or "xml" in mime_type:
        rank = 3
    else:
        rank = 4
    return rank, str(candidate.get("url") or "")


def language_matches(candidate_language: Optional[str], requested_language: str) -> bool:
    if not candidate_language:
        return False
    if candidate_language == requested_language:
        return True
    return candidate_language.split("-", 1)[0] == requested_language.split("-", 1)[0]


def select_podcast_transcript(
    candidates: Sequence[Dict[str, Any]],
    *,
    preferred_languages: Sequence[str],
) -> Tuple[Dict[str, Any], str]:
    for preferred_language in preferred_languages:
        match = next(
            (
                candidate
                for candidate in candidates
                if language_matches(candidate.get("language_code"), preferred_language)
            ),
            None,
        )
        if match is not None:
            return match, "preferred_feed_language"

    if candidates:
        return candidates[0], "first_available_feed_transcript"
    raise LookupError("No transcript is available for this episode.")


def extract_feed_channel(root: ET.Element) -> Optional[ET.Element]:
    if local_name(root.tag) == "channel":
        return root
    for child in root:
        if local_name(child.tag) == "channel":
            return child
    return None


def child_text(parent: Optional[ET.Element], tag_name: str) -> Optional[str]:
    if parent is None:
        return None
    for child in parent:
        if local_name(child.tag) == tag_name and child.text and child.text.strip():
            return child.text.strip()
    return None


def find_feed_item(
    root: ET.Element,
    *,
    guid: str,
    title: Optional[str],
) -> Optional[ET.Element]:
    matching_title = (title or "").strip()
    for element in root.iter():
        if local_name(element.tag) != "item":
            continue
        item_guid = child_text(element, "guid")
        if item_guid == guid:
            return element
        if matching_title and child_text(element, "title") == matching_title:
            return element
    return None


def extract_feed_transcript_candidates(
    feed_xml: str,
    *,
    guid: str,
    title: Optional[str],
) -> Tuple[Optional[str], List[Dict[str, Any]]]:
    try:
        root = ET.fromstring(feed_xml)
    except ET.ParseError as error:
        raise TranscriptFetchError(
            "podcast_feed_unavailable",
            "Could not parse the podcast RSS feed.",
        ) from error

    channel = extract_feed_channel(root)
    feed_language = normalize_language_code(child_text(channel, "language"))
    item = find_feed_item(root, guid=guid, title=title)
    if item is None:
        raise TranscriptFetchError(
            "podcast_feed_unavailable",
            "Could not locate this episode in the podcast feed.",
        )

    candidates: List[Dict[str, Any]] = []
    for child in item:
        child_name = local_name(child.tag)
        if child_name == "transcript":
            transcript_url = child.attrib.get("url")
            if not transcript_url:
                continue
            language = (
                child.attrib.get(XML_LANG_ATTR)
                or child.attrib.get("language")
                or child.attrib.get("lang")
            )
            normalized_language = normalize_language_code(language) or feed_language
            candidates.append(
                {
                    "url": transcript_url,
                    "type": child.attrib.get("type"),
                    "language_code": normalized_language,
                    "language": language or normalized_language,
                }
            )

    candidates.sort(key=podcast_transcript_rank)
    return feed_language, candidates


def build_base_payload(url: str, preferred_languages: Sequence[str]) -> Dict[str, Any]:
    return {
        "ok": False,
        "source": None,
        "input_url": url,
        "normalized_url": None,
        "content_id": None,
        "video_id": None,
        "episode_id": None,
        "show_id": None,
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
        "preferred_languages": list(preferred_languages),
        "cache_hit": False,
        "error_code": None,
        "error_message": None,
    }


def finalize_payload_with_transcript(
    payload: Dict[str, Any],
    *,
    transcript_snippets: Sequence[Dict[str, Any]],
    preferred_languages: Sequence[str],
    transcript_language: Optional[str],
    transcript_language_name: Optional[str],
    selection_reason: str,
    selected_transcript_is_generated: bool,
) -> Dict[str, Any]:
    artifact_payload = persist_transcript_artifacts(
        transcript_snippets,
        preferred_languages=preferred_languages,
        source=payload["source"],
        content_id=payload["content_id"],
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
            "transcript_language": transcript_language,
            "transcript_language_name": transcript_language_name,
            "transcript_text": inline_text,
            "transcript_preview": timestamped_transcript_text[:500].strip() or None,
            "transcript_char_count": len(timestamped_transcript_text),
            "transcript_snippet_count": len(transcript_snippets),
            "selected_transcript_is_generated": selected_transcript_is_generated,
            "selection_reason": selection_reason,
            **artifact_payload,
        }
    )
    write_cache_manifest(
        manifest_path=Path(payload["transcript_manifest_path"]),
        preferred_languages=preferred_languages,
        payload=payload,
        chunk_metadata=chunk_metadata,
    )
    return payload


def fetch_youtube_transcript_payload(
    payload: Dict[str, Any],
    *,
    preferred_languages: Sequence[str],
) -> Dict[str, Any]:
    payload["title"] = fetch_title(payload["normalized_url"])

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
        transcript_list = api.list(payload["video_id"])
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
            preferred_languages=preferred_languages,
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
    if not transcript_snippets:
        payload.update(
            {
                "error_code": "transcript_unavailable",
                "error_message": "The retrieved YouTube transcript was empty.",
            }
        )
        return payload

    return finalize_payload_with_transcript(
        payload,
        transcript_snippets=transcript_snippets,
        preferred_languages=preferred_languages,
        transcript_language=getattr(fetched, "language_code", None),
        transcript_language_name=getattr(fetched, "language", None),
        selection_reason=selection_reason,
        selected_transcript_is_generated=bool(getattr(fetched, "is_generated", False)),
    )


def fetch_apple_podcast_transcript_payload(
    payload: Dict[str, Any],
    *,
    preferred_languages: Sequence[str],
) -> Dict[str, Any]:
    try:
        page_html, _ = fetch_url_text(payload["normalized_url"], headers=DEFAULT_HEADERS)
        metadata = extract_apple_episode_metadata(page_html, payload["episode_id"])
        payload["title"] = metadata.get("title")
        payload["show_id"] = payload["show_id"] or metadata.get("show_id")

        feed_xml, _ = fetch_url_text(metadata["feed_url"], headers=DEFAULT_HEADERS)
        feed_language, candidates = extract_feed_transcript_candidates(
            feed_xml,
            guid=metadata["guid"] or "",
            title=payload["title"],
        )
        payload["available_transcripts"] = [describe_podcast_transcript(candidate) for candidate in candidates]

        candidate, selection_reason = select_podcast_transcript(
            candidates,
            preferred_languages=preferred_languages,
        )
        transcript_body, transcript_content_type = fetch_url_text(
            candidate["url"],
            headers=DEFAULT_HEADERS,
        )
        transcript_snippets = parse_external_transcript(
            transcript_body,
            url=candidate["url"],
            declared_type=candidate.get("type"),
            content_type=transcript_content_type,
        )
        if not transcript_snippets:
            raise TranscriptFetchError(
                "transcript_unavailable",
                "The podcast transcript file was empty.",
            )
        transcript_language = candidate.get("language_code") or feed_language
        transcript_language_name = candidate.get("language") or transcript_language
        selected_transcript_is_generated = False
    except LookupError:
        payload.update(
            {
                "error_code": "transcript_unavailable",
                "error_message": "No transcript is available for this episode.",
            }
        )
        return payload
    except TranscriptFetchError as error:
        payload.update(
            {
                "error_code": error.error_code,
                "error_message": error.error_message,
            }
        )
        return payload
    except (HTTPError, URLError, TimeoutError) as error:
        payload.update(
            {
                "error_code": "transcript_fetch_failed",
                "error_message": str(error).strip() or "Podcast request failed.",
            }
        )
        return payload

    return finalize_payload_with_transcript(
        payload,
        transcript_snippets=transcript_snippets,
        preferred_languages=preferred_languages,
        transcript_language=transcript_language,
        transcript_language_name=transcript_language_name,
        selection_reason=selection_reason,
        selected_transcript_is_generated=selected_transcript_is_generated,
    )


def fetch_transcript_payload(
    url: str,
    *,
    preferred_languages: Optional[Sequence[str]] = None,
    refresh: bool = False,
) -> Dict[str, Any]:
    normalized_languages = normalize_preferred_languages(preferred_languages)
    payload = build_base_payload(url, normalized_languages)

    try:
        normalized = normalize_supported_url(url)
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
            preferred_languages=normalized_languages,
            source=payload["source"],
            content_id=payload["content_id"],
        )
        if cached_payload is not None:
            cached_payload["input_url"] = url
            cached_payload["source"] = payload["source"]
            cached_payload["normalized_url"] = payload["normalized_url"]
            cached_payload["content_id"] = payload["content_id"]
            cached_payload["video_id"] = payload["video_id"]
            cached_payload["episode_id"] = payload["episode_id"]
            cached_payload["show_id"] = payload["show_id"]
            return cached_payload

    if payload["source"] == "youtube":
        return fetch_youtube_transcript_payload(payload, preferred_languages=normalized_languages)
    return fetch_apple_podcast_transcript_payload(payload, preferred_languages=normalized_languages)


def parse_args(argv: Optional[Iterable[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Fetch a YouTube or Apple Podcasts transcript as JSON.")
    parser.add_argument("url", help="A YouTube or Apple Podcasts episode URL.")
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
        args.url,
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
