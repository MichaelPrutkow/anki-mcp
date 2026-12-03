import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]


@pytest.fixture
def launcher(tmp_path, monkeypatch):
    """server.py of the plugin root, with the plugin data folder in tmp_path and no real commands run."""
    spec = importlib.util.spec_from_file_location("launcher", ROOT / "server.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(tmp_path / "data"))
    module.commands = []

    def run(command, env, **kwargs):
        module.commands.append((command, env))
        if "venv" in command:
            python = Path(command[-1]) / "bin/python"
            python.parent.mkdir(parents=True)
            python.touch()

    monkeypatch.setattr(module.subprocess, "run", run)
    return module


def python_at(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    return path


def test_the_python_inside_anki_comes_before_the_old_launcher_venv(launcher) -> None:
    pythons = [str(python) for python in launcher.ANKI_PYTHONS]
    assert pythons[0] == "/Applications/Anki.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3"
    assert "/usr/local/share/anki/python/bin/python3" in pythons
    first_old = next(i for i, python in enumerate(pythons) if "AnkiProgramFiles" in python)
    assert all("AnkiProgramFiles" in python for python in pythons[first_old:])


def test_without_uv_the_server_starts_on_ankis_python_and_leaves_no_bytecode(launcher, tmp_path, monkeypatch) -> None:
    anki = python_at(tmp_path / "anki/python3")
    monkeypatch.setattr(launcher, "find_uv", lambda: None)
    monkeypatch.setattr(launcher, "ANKI_PYTHONS", [tmp_path / "missing", anki])
    started = []

    def execve(path, args, env):
        started.append((path, env))
        raise SystemExit(0)  # the real one never returns

    monkeypatch.setattr(launcher.os, "execve", execve)

    with pytest.raises(SystemExit):
        launcher.start_again()

    venv = tmp_path / "data/venv"
    assert started[0][0] == str(venv / "bin/python")
    assert launcher.commands[0][0] == [str(anki), "-m", "venv", "--without-pip", str(venv)]
    assert all(env["PYTHONDONTWRITEBYTECODE"] == "1" for _, env in launcher.commands + started)


def test_the_venv_is_kept_until_ankis_python_changes(launcher, tmp_path) -> None:
    old = python_at(tmp_path / "3.13/python3")
    new = python_at(tmp_path / "3.14/python3")
    current = tmp_path / "Current"
    current.symlink_to(old.parent)

    launcher.anki_venv(current / "python3", {})
    first = len(launcher.commands)
    launcher.anki_venv(current / "python3", {})
    assert len(launcher.commands) == first

    current.unlink()
    current.symlink_to(new.parent)
    launcher.anki_venv(current / "python3", {})
    assert len(launcher.commands) == 2 * first


def test_a_venv_whose_python_is_gone_is_made_again(launcher, tmp_path) -> None:
    anki = python_at(tmp_path / "anki/python3")
    venv = launcher.anki_venv(anki, {})
    first = len(launcher.commands)
    (venv / "bin/python").unlink()
    launcher.anki_venv(anki, {})
    assert len(launcher.commands) == 2 * first
