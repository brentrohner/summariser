from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path

import fetch_transcript as ft


class NormalizeYoutubeUrlTests(unittest.TestCase):
    def test_watch_url(self) -> None:
        result = ft.normalize_youtube_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        self.assertEqual(result["video_id"], "dQw4w9WgXcQ")
        self.assertEqual(result["normalized_url"], "https://www.youtube.com/watch?v=dQw4w9WgXcQ")

    def test_short_url(self) -> None:
        result = ft.normalize_youtube_url("https://youtu.be/dQw4w9WgXcQ?t=43")
        self.assertEqual(result["video_id"], "dQw4w9WgXcQ")

    def test_shorts_url(self) -> None:
        result = ft.normalize_youtube_url("https://www.youtube.com/shorts/dQw4w9WgXcQ")
        self.assertEqual(result["video_id"], "dQw4w9WgXcQ")

    def test_embed_url(self) -> None:
        result = ft.normalize_youtube_url("https://www.youtube.com/embed/dQw4w9WgXcQ")
        self.assertEqual(result["video_id"], "dQw4w9WgXcQ")

    def test_invalid_host(self) -> None:
        with self.assertRaises(ValueError):
            ft.normalize_youtube_url("https://example.com/watch?v=dQw4w9WgXcQ")

    def test_invalid_video_id(self) -> None:
        with self.assertRaises(ValueError):
            ft.normalize_youtube_url("https://www.youtube.com/watch?v=short")


class PreferredLanguageTests(unittest.TestCase):
    def test_normalizes_and_deduplicates_languages(self) -> None:
        normalized = ft.normalize_preferred_languages(["EN, es", "de", "en"])
        self.assertEqual(normalized, ["en", "es", "de"])


class TranscriptErrorDetailsTests(unittest.TestCase):
    def test_maps_disabled_error(self) -> None:
        class TranscriptsDisabled(Exception):
            pass

        result = ft.transcript_error_details(TranscriptsDisabled("captions disabled"))
        self.assertEqual(result["error_code"], "transcripts_disabled")

    def test_maps_missing_transcript_error(self) -> None:
        class NoTranscriptFound(Exception):
            pass

        result = ft.transcript_error_details(NoTranscriptFound("missing"))
        self.assertEqual(result["error_code"], "transcript_unavailable")

    def test_falls_back_to_generic_code(self) -> None:
        result = ft.transcript_error_details(RuntimeError("boom"))
        self.assertEqual(result["error_code"], "transcript_fetch_failed")


class FlattenTranscriptTests(unittest.TestCase):
    def test_joins_non_empty_snippets(self) -> None:
        class Snippet:
            def __init__(self, text: str) -> None:
                self.text = text

        flattened = ft.flatten_transcript(
            [Snippet("  Hello   world "), Snippet(""), Snippet("Second line")]
        )
        self.assertEqual(flattened, "Hello world\nSecond line")


class ChunkingTests(unittest.TestCase):
    def test_chunks_respect_boundaries(self) -> None:
        transcript = "\n".join(["alpha", "beta", "gamma", "delta"])
        chunks = ft.chunk_transcript_text(transcript, max_chars=10)
        self.assertEqual(
            chunks,
            ["[00:00] alpha", "[00:00] beta", "[00:00] gamma", "[00:00] delta"],
        )

    def test_chunked_snippets_preserve_timestamps(self) -> None:
        snippets = [
            {"text": "alpha", "start": 0.0, "duration": 1.0},
            {"text": "beta", "start": 65.0, "duration": 1.0},
        ]
        chunks = ft.chunk_transcript_snippets(snippets, max_chars=100)
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0]["start_timestamp"], "00:00")
        self.assertEqual(chunks[0]["end_timestamp"], "01:06")
        self.assertIn("[01:05] beta", chunks[0]["text"])

    def test_persist_artifacts_writes_full_and_chunk_files(self) -> None:
        transcript_snippets = [
            {"text": "line one", "start": 0.0, "duration": 1.0},
            {"text": "line two", "start": 3.0, "duration": 1.0},
            {"text": "line three", "start": 6.0, "duration": 1.0},
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            result = ft.persist_transcript_artifacts(
                transcript_snippets,
                video_id="dQw4w9WgXcQ",
                preferred_languages=[],
                output_dir=Path(temp_dir),
            )

            self.assertTrue(Path(result["transcript_path"]).exists())
            self.assertEqual(result["transcript_chunk_count"], 1)
            self.assertEqual(len(result["transcript_chunk_paths"]), 1)
            self.assertTrue(result["transcript_manifest_path"].endswith("manifest.json"))
            self.assertIn(
                "[00:00] line one",
                Path(result["transcript_path"]).read_text(encoding="utf-8"),
            )
            self.assertEqual(len(result["transcript_chunks"]), 1)


class TranscriptSelectionTests(unittest.TestCase):
    def test_prefers_manual_transcript_for_requested_language(self) -> None:
        class Transcript:
            def __init__(self, language_code: str, is_generated: bool) -> None:
                self.language_code = language_code
                self.language = language_code
                self.is_generated = is_generated

        manual_en = Transcript("en", False)
        generated_en = Transcript("en", True)
        selected, reason = ft.select_transcript(
            [generated_en, manual_en],
            preferred_languages=["en"],
        )
        self.assertIs(selected, manual_en)
        self.assertEqual(reason, "preferred_manual_language")

    def test_falls_back_to_first_manual_then_generated(self) -> None:
        class Transcript:
            def __init__(self, language_code: str, is_generated: bool) -> None:
                self.language_code = language_code
                self.language = language_code
                self.is_generated = is_generated

        manual_fr = Transcript("fr", False)
        generated_en = Transcript("en", True)
        selected, reason = ft.select_transcript(
            [manual_fr, generated_en],
            preferred_languages=["de"],
        )
        self.assertIs(selected, manual_fr)
        self.assertEqual(reason, "first_available_manual")


class FetchPayloadManifestTests(unittest.TestCase):
    def test_long_transcript_uses_manifest_fields(self) -> None:
        original_api = ft.YouTubeTranscriptApi
        original_limit = ft.INLINE_TRANSCRIPT_CHAR_LIMIT
        original_output_dir = ft.DEFAULT_OUTPUT_DIR
        original_fetch_title = ft.fetch_title

        class FakeFetched:
            language_code = "en"
            language = "English"
            is_generated = False

            def __iter__(self):
                for text in ("first line", "second line", "third line"):
                    snippet = type("Snippet", (), {"text": text})()
                    yield snippet

        class FakeTranscript:
            def fetch(self):
                return FakeFetched()

        class FakeApi:
            def list(self, video_id: str):
                return iter([FakeTranscript()])

        try:
            ft.YouTubeTranscriptApi = lambda: FakeApi()
            ft.INLINE_TRANSCRIPT_CHAR_LIMIT = 5
            ft.fetch_title = lambda _: "Test title"
            with tempfile.TemporaryDirectory() as temp_dir:
                ft.DEFAULT_OUTPUT_DIR = Path(temp_dir)
                payload = ft.fetch_transcript_payload(
                    "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
                )
        finally:
            ft.YouTubeTranscriptApi = original_api
            ft.INLINE_TRANSCRIPT_CHAR_LIMIT = original_limit
            ft.DEFAULT_OUTPUT_DIR = original_output_dir
            ft.fetch_title = original_fetch_title

        self.assertTrue(payload["ok"])
        self.assertIsNone(payload["transcript_text"])
        self.assertTrue(payload["transcript_path"])
        self.assertTrue(payload["transcript_manifest_path"])
        self.assertGreater(payload["transcript_chunk_count"], 0)
        self.assertTrue(payload["transcript_preview"])
        self.assertGreater(payload["transcript_char_count"], 0)
        self.assertEqual(payload["selection_reason"], "first_available_manual")
        self.assertEqual(payload["transcript_language_name"], "English")


class CacheTests(unittest.TestCase):
    def test_load_cached_payload_returns_cached_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = Path(temp_dir)
            artifact_dir = ft.build_artifact_dir(
                video_id="dQw4w9WgXcQ",
                preferred_languages=["en"],
                output_dir=output_dir,
            )
            artifact_dir.mkdir(parents=True, exist_ok=True)
            transcript_path = artifact_dir / "transcript.txt"
            chunk_path = artifact_dir / "chunk-001.txt"
            manifest_path = artifact_dir / "manifest.json"
            transcript_path.write_text("hello", encoding="utf-8")
            chunk_path.write_text("chunk", encoding="utf-8")

            payload = {
                "ok": True,
                "video_id": "dQw4w9WgXcQ",
                "transcript_path": str(transcript_path),
                "transcript_manifest_path": str(manifest_path),
                "transcript_chunk_paths": [str(chunk_path)],
            }
            manifest = {
                "manifest_version": ft.CACHE_MANIFEST_VERSION,
                "cached_at": int(time.time()),
                "payload": payload,
                "chunks": [],
            }
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            cached = ft.load_cached_payload(
                video_id="dQw4w9WgXcQ",
                preferred_languages=["en"],
                output_dir=output_dir,
            )

        self.assertIsNotNone(cached)
        assert cached is not None
        self.assertTrue(cached["cache_hit"])


if __name__ == "__main__":
    unittest.main()
