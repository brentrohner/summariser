from __future__ import annotations

import json
import os
import subprocess
import unittest
from pathlib import Path


class LiveTranscriptFetchTests(unittest.TestCase):
    def test_fetch_public_video_with_captions(self) -> None:
        if os.environ.get("RUN_LIVE_TESTS") != "1":
            self.skipTest("Set RUN_LIVE_TESTS=1 to run live transcript integration tests.")

        repo_root = Path(__file__).resolve().parents[1]
        python_path = repo_root / ".venv" / "bin" / "python"
        result = subprocess.run(
            [
                str(python_path),
                str(repo_root / "fetch_transcript.py"),
                "https://www.youtube.com/watch?v=jNQXAC9IVRw",
                "--json",
            ],
            check=False,
            capture_output=True,
            text=True,
        )

        self.assertEqual(result.returncode, 0, msg=result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["ok"], msg=result.stdout)
        self.assertEqual(payload["source"], "youtube")
        self.assertEqual(payload["video_id"], "jNQXAC9IVRw")
        self.assertTrue(payload["transcript_text"])
        self.assertIn("transcript_language", payload)

    def test_fetch_public_apple_podcast_episode_with_feed_transcript(self) -> None:
        if os.environ.get("RUN_LIVE_TESTS") != "1":
            self.skipTest("Set RUN_LIVE_TESTS=1 to run live transcript integration tests.")

        repo_root = Path(__file__).resolve().parents[1]
        python_path = repo_root / ".venv" / "bin" / "python"
        result = subprocess.run(
            [
                str(python_path),
                str(repo_root / "fetch_transcript.py"),
                (
                    "https://podcasts.apple.com/us/podcast/apple-news-today/id1473872585"
                    "?i=1000652964684"
                ),
                "--json",
            ],
            check=False,
            capture_output=True,
            text=True,
        )

        self.assertEqual(result.returncode, 0, msg=result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["ok"], msg=result.stdout)
        self.assertEqual(payload["source"], "apple_podcasts")
        self.assertEqual(payload["episode_id"], "1000652964684")
        self.assertTrue(payload["transcript_text"] or payload["transcript_path"])
        self.assertIn("transcript_language", payload)


if __name__ == "__main__":
    unittest.main()
