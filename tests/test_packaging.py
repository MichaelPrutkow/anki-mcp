import asyncio
import json
import os
import subprocess
from pathlib import Path

import pytest

from anki_mcp import collection, drafts, images, review, stats, youtube  # noqa: F401  importing registers the tools
from anki_mcp.server import app_only, mcp

ROOT = Path(__file__).parents[1]
EXPORT = ["uv", "export", "--frozen", "--no-dev", "--no-emit-project", "--format", "requirements-txt", "--quiet"]


def test_requirements_match_the_lockfile() -> None:
    # server.py installs from requirements.txt when only Anki's Python is there.
    exported = subprocess.run(EXPORT, cwd=ROOT, capture_output=True, text=True, check=True).stdout
    assert (ROOT / "requirements.txt").read_text() == exported, f"Run: {' '.join(EXPORT)} > requirements.txt"


def test_the_evals_mock_the_tools_the_server_has() -> None:
    # `claude plugin eval` shows Claude the tools listed in _tools.json, so it has to be the server's own list:
    # the one for a client without the review view, as the evals have none.
    listed_tools = [tool for tool in asyncio.run(mcp.list_tools()) if not app_only(tool)]
    tools = [tool.model_dump(by_alias=True, exclude_none=True) for tool in listed_tools]
    live = json.dumps({"tools": tools}, indent=1, ensure_ascii=False) + "\n"
    listed = ROOT / "evals" / "mocks" / "anki" / "_tools.json"
    update = "UPDATE_TOOLS=1 uv run pytest tests/test_packaging.py"
    if os.environ.get("UPDATE_TOOLS"):
        listed.write_text(live, encoding="utf-8")
    assert listed.read_text(encoding="utf-8") == live, f"The tools changed. Run: {update}"


def test_versions_agree() -> None:
    manifest = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
    pyproject = (ROOT / "pyproject.toml").read_text()
    assert f'version = "{manifest["version"]}"' in pyproject


def test_the_launcher_runs_on_old_pythons() -> None:
    # The plugin starts server.py with whatever python3 the computer has, on macOS often 3.9.
    import ast

    ast.parse((ROOT / "server.py").read_text(), feature_version=(3, 8))


def test_files_fit_the_plugin_directory() -> None:
    # The repository root is the plugin, so every committed file is submitted to the plugin directory.
    # It stops at a file of 5 MiB, refuses system files, and holds scripts, npm projects, binaries that
    # are not images or fonts, and other files of 256 KiB or more.
    listed = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=False)
    if listed.returncode != 0:
        pytest.skip("not a git checkout")
    files = [ROOT / name for name in listed.stdout.split("\0") if name and (ROOT / name).is_file()]
    assert len(files) <= 512
    images_and_fonts = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".woff", ".woff2", ".ttf", ".otf"}
    scripts = {".sh", ".js", ".mjs", ".cjs", ".ts", ".tsx"}
    for file in files:
        name = file.relative_to(ROOT).as_posix()
        size = file.stat().st_size
        assert file.name not in {".DS_Store", "Thumbs.db", "desktop.ini"}, name
        assert file.suffix not in scripts, f"{name}: scripts stay out of the plugin, see CONTRIBUTING.md"
        assert name not in {"package.json", "package-lock.json"}, name
        assert size < 5 * 1024 * 1024, f"{name} is {size} bytes, the directory stops at 5 MiB"
        if file.suffix.lower() not in images_and_fonts:
            assert size < 256 * 1024, f"{name} is {size} bytes, the limit for such files is 256 KiB"
            assert b"\0" not in file.read_bytes()[:8192], f"{name} is a binary the directory cannot inspect"
