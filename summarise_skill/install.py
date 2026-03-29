#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import subprocess
import venv
from pathlib import Path
from typing import Iterable, Optional

SKILL_NAME = "summarise"
HOST_CHOICES = ("codex", "claude", "both")


def package_root() -> Path:
    return Path(__file__).resolve().parent


def detect_project_root() -> Path:
    candidate = package_root().parent
    if (candidate / "pyproject.toml").exists():
        return candidate
    return package_root()


def parse_args(argv: Optional[Iterable[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Install the summarise skill for Codex and Claude Code.")
    parser.add_argument(
        "--host",
        choices=HOST_CHOICES,
        default="both",
        help="Install the skill for Codex, Claude Code, or both. Defaults to both.",
    )
    return parser.parse_args(argv)


def ensure_venv(venv_dir: Path) -> Path:
    if not venv_dir.exists():
        builder = venv.EnvBuilder(with_pip=True)
        builder.create(venv_dir)

    python_path = venv_dir / "bin" / "python"
    if not python_path.exists():
        raise RuntimeError(f"Virtualenv python not found at {python_path}")
    return python_path


def install_requirements(python_path: Path, project_root: Path) -> None:
    env = os.environ.copy()
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    subprocess.run(
        [str(python_path), "-m", "pip", "install", "--upgrade", "pip", "setuptools", "wheel"],
        check=True,
        env=env,
    )
    subprocess.run(
        [str(python_path), "-m", "pip", "install", "youtube-transcript-api==1.2.4"],
        check=True,
        env=env,
    )


def write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def render_template(template_path: Path, *, python_path: Path, repo_root: Path) -> str:
    fetch_script = repo_root / "fetch_transcript.py"
    if not fetch_script.exists():
        fetch_script = package_root() / "fetch_transcript.py"

    return (
        template_path.read_text(encoding="utf-8")
        .replace("__PYTHON__", str(python_path))
        .replace("__REPO_ROOT__", str(repo_root))
        .replace("__FETCH_SCRIPT__", str(fetch_script))
    )


def install_codex_wrapper(home_dir: Path, *, python_path: Path, repo_root: Path) -> Path:
    target_root = home_dir / ".codex" / "skills" / SKILL_NAME
    template_root = package_root() / "templates" / "codex"
    write_text(
        target_root / "SKILL.md",
        render_template(template_root / "SKILL.md.tmpl", python_path=python_path, repo_root=repo_root),
    )
    write_text(
        target_root / "agents" / "openai.yaml",
        render_template(
            template_root / "agents" / "openai.yaml.tmpl",
            python_path=python_path,
            repo_root=repo_root,
        ),
    )
    return target_root


def install_claude_wrapper(home_dir: Path, *, python_path: Path, repo_root: Path) -> Path:
    target_root = home_dir / ".claude" / "skills" / SKILL_NAME
    template_root = package_root() / "templates" / "claude"
    write_text(
        target_root / "SKILL.md",
        render_template(template_root / "SKILL.md.tmpl", python_path=python_path, repo_root=repo_root),
    )
    return target_root


def install_wrappers(
    host: str,
    *,
    home_dir: Path,
    repo_root: Path,
    python_path: Path,
) -> list[Path]:
    installed_paths: list[Path] = []
    if host in ("codex", "both"):
        installed_paths.append(
            install_codex_wrapper(home_dir, python_path=python_path, repo_root=repo_root)
        )
    if host in ("claude", "both"):
        installed_paths.append(
            install_claude_wrapper(home_dir, python_path=python_path, repo_root=repo_root)
        )
    return installed_paths


def main(argv: Optional[Iterable[str]] = None) -> int:
    args = parse_args(argv)
    project_root = detect_project_root()
    venv_dir = project_root / ".venv"

    python_path = ensure_venv(venv_dir)
    install_requirements(python_path, project_root)
    installed_paths = install_wrappers(
        args.host,
        home_dir=Path.home(),
        repo_root=project_root,
        python_path=python_path,
    )

    lines = [f"Installed `{SKILL_NAME}` skill wrapper(s):"]
    lines.extend(f"- {path}" for path in installed_paths)
    lines.extend(
        [
            "",
            "Runtime:",
            f"- Python: {python_path}",
            f"- Project root: {project_root}",
            "",
            "Re-run `python3 install.py` if you move this repository.",
        ]
    )
    message = "\n".join(lines)
    print(message)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
