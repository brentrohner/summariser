from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import install


class InstallWrapperTests(unittest.TestCase):
    def test_install_wrappers_in_temp_home(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temp_home:
            home_dir = Path(temp_home)
            installed_paths = install.install_wrappers(
                "both",
                home_dir=home_dir,
                repo_root=repo_root,
                python_path=Path("/tmp/fake-python"),
            )

            self.assertEqual(len(installed_paths), 2)

            codex_skill = home_dir / ".codex" / "skills" / install.SKILL_NAME / "SKILL.md"
            claude_skill = home_dir / ".claude" / "skills" / install.SKILL_NAME / "SKILL.md"
            codex_yaml = (
                home_dir
                / ".codex"
                / "skills"
                / install.SKILL_NAME
                / "agents"
                / "openai.yaml"
            )

            self.assertTrue(codex_skill.exists())
            self.assertTrue(claude_skill.exists())
            self.assertTrue(codex_yaml.exists())

            codex_content = codex_skill.read_text(encoding="utf-8")
            claude_content = claude_skill.read_text(encoding="utf-8")
            yaml_content = codex_yaml.read_text(encoding="utf-8")

            self.assertIn(str(repo_root), codex_content)
            self.assertIn(str(repo_root), claude_content)
            self.assertIn("/tmp/fake-python", codex_content)
            self.assertIn("/tmp/fake-python", claude_content)
            self.assertIn("$summarise", yaml_content)


if __name__ == "__main__":
    unittest.main()
