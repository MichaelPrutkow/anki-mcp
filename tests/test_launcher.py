import importlib.util
from pathlib import Path
from types import SimpleNamespace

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
    module.uv_works = True

    def run(command, env, **kwargs):
        module.commands.append((command, dict(env)))
        if "venv" in command:
            python = Path(command[-1]) / "bin/python"
            python.parent.mkdir(parents=True)
            python.touch()
        return SimpleNamespace(returncode=0 if module.uv_works or "sync" not in command else 2)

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


def test_the_server_gets_what_it_needs_from_the_environment_and_no_keys(launcher, monkeypatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "not-for-the-server")
    monkeypatch.setenv("ANKI_CONNECT_URL", "http://127.0.0.1:9999")
    monkeypatch.setenv("https_proxy", "http://proxy.example:3128")
    monkeypatch.setenv("LC_ALL", "de_DE.UTF-8")
    monkeypatch.setattr(launcher, "find_uv", lambda: Path("/somewhere/uv"))
    started = []

    def execve(path, args, env):
        started.append(env)
        raise SystemExit(0)  # the real one never returns

    monkeypatch.setattr(launcher.os, "execve", execve)

    with pytest.raises(SystemExit):
        launcher.start_again()

    env = started[0]
    assert "GITHUB_TOKEN" not in env
    assert env["ANKI_CONNECT_URL"] == "http://127.0.0.1:9999"
    assert env["https_proxy"] == "http://proxy.example:3128"
    assert env["LC_ALL"] == "de_DE.UTF-8"
    assert env["PATH"] == launcher.os.environ["PATH"]
    assert env["CLAUDE_PLUGIN_DATA"] == launcher.os.environ["CLAUDE_PLUGIN_DATA"]
    assert env[launcher.STARTED] == "1"


def started_with(launcher, monkeypatch) -> list:
    """What start_again() starts in place of this process: (program, arguments, environment)."""
    started = []

    def execve(path, args, env):
        started.append((path, args, env))
        raise SystemExit(0)  # the real one never returns

    monkeypatch.setattr(launcher.os, "execve", execve)
    with pytest.raises(SystemExit):
        launcher.start_again()
    return started


def test_uv_builds_its_environment_once_in_the_data_folder(launcher, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(launcher, "find_uv", lambda: Path("/somewhere/uv"))
    [(program, args, env)] = started_with(launcher, monkeypatch)
    [(sync, _)] = launcher.commands
    assert sync[:2] == ["/somewhere/uv", "sync"] and "--frozen" in sync and "--no-dev" in sync
    assert program == "/somewhere/uv" and args[1] == "run" and "--no-sync" in args
    # not in the plugin's folder, which is a new one with every version of the plugin
    assert env["UV_PROJECT_ENVIRONMENT"] == str(tmp_path / "data/uv-venv")


def test_when_uv_cannot_install_ankis_python_takes_over(launcher, tmp_path, monkeypatch) -> None:
    anki = python_at(tmp_path / "anki/python3")
    monkeypatch.setattr(launcher, "find_uv", lambda: Path("/somewhere/uv"))
    monkeypatch.setattr(launcher, "ANKI_PYTHONS", [anki])
    launcher.uv_works = False
    [(program, _, env)] = started_with(launcher, monkeypatch)
    assert program == str(tmp_path / "data/venv/bin/python")
    assert "UV_PROJECT_ENVIRONMENT" not in env and env["PYTHONPATH"].endswith("src")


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
