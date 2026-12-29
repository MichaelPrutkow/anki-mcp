import asyncio
import json
import os
import re
import subprocess
import tomllib
from pathlib import Path

import pytest
from packaging import tags
from packaging.markers import Marker
from packaging.utils import parse_wheel_filename

from anki_mcp import collection, drafts, images, stats, youtube  # noqa: F401  importing registers the tools
from anki_mcp.server import mcp

ROOT = Path(__file__).parents[1]
EXPORT = ["uv", "export", "--frozen", "--no-dev", "--no-emit-project", "--format", "requirements-txt", "--quiet"]


def test_requirements_match_the_lockfile() -> None:
    # server.py installs from requirements.txt when only Anki's Python is there.
    exported = subprocess.run(EXPORT, cwd=ROOT, capture_output=True, text=True, check=True).stdout
    assert (ROOT / "requirements.txt").read_text() == exported, f"Run: {' '.join(EXPORT)} > requirements.txt"


@pytest.mark.parametrize(
    ("system", "machine"), [("darwin", "arm64"), ("darwin", "x86_64"), ("linux", "x86_64"), ("linux", "aarch64")]
)
def test_every_pinned_version_comes_ready_built_for_ankis_python(system: str, machine: str) -> None:
    # Without uv the launcher installs prebuilt wheels only, and nobody should need a compiler with uv either.
    if system == "darwin":
        platforms = list(tags.mac_platforms((13, 0), machine))  # the oldest macOS that Anki runs on
    else:
        platforms = [f"manylinux_2_{minor}_{machine}" for minor in range(17, 36)] + [f"manylinux2014_{machine}"]
    fits = {*tags.cpython_tags((3, 13), platforms=platforms), *tags.compatible_tags((3, 13), platforms=platforms)}
    here = {
        "sys_platform": system,
        "platform_machine": machine,
        "python_version": "3.13",
        "python_full_version": "3.13.0",
    }
    here |= {"platform_python_implementation": "CPython", "implementation_name": "cpython"}
    locked = tomllib.loads((ROOT / "uv.lock").read_text())["package"]
    wheels = {(p["name"], p["version"]): [w["url"].rsplit("/", 1)[-1] for w in p.get("wheels", [])] for p in locked}
    pins = re.findall(r"^([\w.-]+)==(\S+)(?: ; (.+?))? \\$", (ROOT / "requirements.txt").read_text(), re.MULTILINE)
    needed = {(name, version) for name, version, marker in pins if not marker or Marker(marker).evaluate(here)}
    assert len(needed) > 25 and len({name for name, _ in needed}) == len(needed)
    assert [pin for pin in sorted(needed) if not any(parse_wheel_filename(w)[3] & fits for w in wheels[pin])] == []


def test_the_evals_mock_the_tools_the_server_has() -> None:
    # `claude plugin eval` shows Claude the tools listed in _tools.json, so it has to be the server's own list.
    tools = [tool.model_dump(by_alias=True, exclude_none=True) for tool in asyncio.run(mcp.list_tools())]
    live = json.dumps({"tools": tools}, indent=1, ensure_ascii=False) + "\n"
    listed = ROOT / "evals" / "mocks" / "anki" / "_tools.json"
    update = "UPDATE_TOOLS=1 uv run pytest tests/test_packaging.py"
    if os.environ.get("UPDATE_TOOLS"):
        listed.write_text(live, encoding="utf-8")
    assert listed.read_text(encoding="utf-8") == live, f"The tools changed. Run: {update}"


def test_the_drawing_helpers_of_the_visuals_skill_are_python_in_the_colours_of_its_table() -> None:
    # The directory takes no scripts, so figstyle.py is a block of text that Claude saves as a file.
    skill = ROOT / "skills" / "visuals"
    blocks = re.findall(r"```python\n(.*?)```", (skill / "figstyle.md").read_text(encoding="utf-8"), re.DOTALL)
    assert len(blocks) == 2
    for block in blocks:
        compile(block, "figstyle.md", "exec")
    colours = re.findall(r"`(#[0-9a-f]{6})`", (skill / "SKILL.md").read_text(encoding="utf-8"))
    assert len(colours) == 7 and all(f'"{colour}"' in blocks[0] for colour in colours)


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
