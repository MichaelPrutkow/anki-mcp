import importlib.util
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).parents[1]
SHELL = {  # what the server and Anki need from the user's shell; everything else stays behind
    "PATH": "/usr/bin",
    "HOME": "/home/me",
    "LC_ALL": "de_DE.UTF-8",
    "https_proxy": "http://proxy.example:3128",
    "UV_SYSTEM_CERTS": "1",
    "ANKI_CONNECT_URL": "http://127.0.0.1:9999",
    "DISPLAY": ":0",
    "XMODIFIERS": "@im=fcitx",  # the place of X11's cookie file is kept by the same rule
    "XDG_RUNTIME_DIR": "/run/user/1000",
    "QT_IM_MODULE": "fcitx",
}
A_MONTH = 31 * 24 * 3600


@pytest.fixture
def launcher(tmp_path, monkeypatch):
    """server.py of the plugin root, with the plugin's data folder in tmp_path and no real commands run."""
    others = {"NOT_ON_THE_LIST": "1", "XLIB_SOMETHING": "1", "PYTHONPATH": "x"}
    monkeypatch.setattr(os, "environ", {**SHELL, **others, "CLAUDE_PLUGIN_DATA": str(tmp_path / "data")})
    monkeypatch.chdir(tmp_path)
    spec = importlib.util.spec_from_file_location("launcher", ROOT / "server.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ANKI_PYTHONS", [tmp_path / "missing", python_at(tmp_path / "anki/python3")])
    module.look_for_uv = module.find_uv
    monkeypatch.setattr(module, "find_uv", lambda: None)
    module.commands = []
    module.fails = ""  # a word of the command that does not work

    def start(command, **kwargs):
        assert Path.cwd() == ROOT and "env" not in kwargs
        assert kwargs["stdin"] == subprocess.DEVNULL and kwargs["stdout"] == sys.stderr  # the others are Claude's
        # The lock goes to the steps by pass_fds, to nothing else; signals to the launcher do not reach them.
        assert not os.get_inheritable(*kwargs["pass_fds"]) and kwargs["start_new_session"]
        module.commands.append((command, dict(os.environ)))
        if module.fails and module.fails in command:
            return SimpleNamespace(wait=lambda: 2)
        if "venv" in command or "sync" in command:
            environment = Path(command[-1] if "venv" in command else os.environ["UV_PROJECT_ENVIRONMENT"])
            python_at(environment / "bin/python")
            (environment / "pyvenv.cfg").touch()
        return SimpleNamespace(wait=lambda: 0)

    monkeypatch.setattr(module.subprocess, "Popen", start)
    return module


def python_at(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    return path


def started_with(launcher, monkeypatch, *arguments: str) -> tuple:
    """What start_again() starts in place of this process: (program, arguments, environment)."""
    started = []

    def execv(path, args):
        started.append((path, args, dict(os.environ)))
        raise SystemExit(0)  # the real one never returns

    monkeypatch.setattr(launcher.os, "execv", execv)
    with pytest.raises(SystemExit):
        launcher.start_again(arguments)
    [program_args_env] = started
    return program_args_env


def ends_with(launcher, capsys) -> str:
    """What the launcher says before it gives up."""
    with pytest.raises(SystemExit) as end:
        launcher.start_again()
    assert end.value.code == 1
    return capsys.readouterr().err


def test_the_python_inside_anki_comes_before_the_old_launcher_venv() -> None:
    spec = importlib.util.spec_from_file_location("launcher", ROOT / "server.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    pythons = [str(python) for python in module.ANKI_PYTHONS]
    assert pythons[0] == "/Applications/Anki.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3"
    assert "/usr/local/share/anki/python/bin/python3" in pythons
    first_old = next(i for i, python in enumerate(pythons) if "AnkiProgramFiles" in python)
    assert all("AnkiProgramFiles" in python for python in pythons[first_old:])


def test_a_call_from_the_shell_goes_to_the_same_python_with_its_arguments(launcher, monkeypatch):
    program, args, _ = started_with(launcher, monkeypatch, "call", "overview", "{}")
    assert args == [program, str(ROOT / "server.py"), launcher.SERVE, "call", "overview", "{}"]


def test_without_uv_the_server_starts_on_ankis_python_and_leaves_no_bytecode_there(launcher, tmp_path, monkeypatch):
    program, args, env = started_with(launcher, monkeypatch)
    [venv] = tmp_path.glob("data/venv-*")
    assert program == str(venv / "bin/python") and args == [program, str(ROOT / "server.py"), launcher.SERVE]
    assert [command[2] for command, _ in launcher.commands] == ["venv", "ensurepip", "pip"]
    assert launcher.commands[0][0][0] == str(tmp_path / "anki/python3")
    assert {"--require-hashes", "--only-binary"} <= {*launcher.commands[-1][0]}
    assert all(seen["PYTHONPYCACHEPREFIX"] == str(venv / "pycache") for _, seen in [*launcher.commands, (program, env)])


@pytest.mark.parametrize("fails", ["", "sync"])
def test_only_the_listed_variables_reach_the_server_and_what_it_starts(launcher, monkeypatch, fails) -> None:
    monkeypatch.setattr(launcher, "find_uv", lambda: Path("/somewhere/uv"))
    launcher.fails = fails
    program, _, env = started_with(launcher, monkeypatch)
    own = {"UV_PROJECT_ENVIRONMENT", "PYTHONPYCACHEPREFIX"}
    for _, seen in [*launcher.commands, (program, env)]:
        assert {name: value for name, value in seen.items() if name not in own} == SHELL
    assert "UV_PROJECT_ENVIRONMENT" not in env


def test_uv_is_found_on_the_path_and_where_apps_from_the_dock_do_not_look(launcher, tmp_path, monkeypatch) -> None:
    on_path, elsewhere, broken = (python_at(tmp_path / name / "uv") for name in ("path", "homebrew", "broken"))
    monkeypatch.setattr(launcher, "UV_PLACES", [tmp_path / "missing/uv", broken, elsewhere])
    monkeypatch.setitem(os.environ, "PATH", str(on_path.parent))
    elsewhere.chmod(0o755)
    assert launcher.look_for_uv() == elsewhere
    on_path.chmod(0o755)
    assert launcher.look_for_uv() == on_path


def test_uv_builds_its_environment_in_the_data_folder(launcher, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(launcher, "find_uv", lambda: Path("/somewhere/uv"))
    program, args, _ = started_with(launcher, monkeypatch)
    [(sync, env)] = launcher.commands
    assert sync[:2] == ["/somewhere/uv", "sync"] and {"--frozen", "--no-dev", "--no-install-project"} <= {*sync}
    # not in the plugin's folder, which is a new one with every version of the plugin
    assert Path(env["UV_PROJECT_ENVIRONMENT"]).parent == tmp_path / "data"
    assert program == env["UV_PROJECT_ENVIRONMENT"] + "/bin/python"
    assert args == [program, str(ROOT / "server.py"), launcher.SERVE]


def test_an_environment_uv_did_not_finish_is_made_anew(launcher, tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(ROOT)
    launcher.fails = "sync"
    half = python_at(launcher.environment("uv-venv") / "lib/half_a_package")
    python_at(half.parents[1] / "bin/python")
    assert launcher.uv_python(Path("/somewhere/uv")) is None and not half.exists()
    launcher.fails = ""
    python = launcher.uv_python(Path("/somewhere/uv"))
    assert python == launcher.uv_python(Path("/somewhere/uv"))
    assert len(launcher.commands) == 2  # a finished one is used as it is, also by a session without the internet


def test_when_uv_cannot_install_ankis_python_takes_over(launcher, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(launcher, "find_uv", lambda: Path("/somewhere/uv"))
    launcher.fails = "sync"
    program, _, _ = started_with(launcher, monkeypatch)
    assert Path(program).parents[1] in tmp_path.glob("data/venv-*")


def test_the_launcher_says_what_is_missing(launcher, monkeypatch, capsys) -> None:
    launcher.fails = "pip"
    said = ends_with(launcher, capsys)
    assert "could not install the dependencies with Anki's Python" in said and "needs the internet" in said
    monkeypatch.setattr(launcher, "ANKI_PYTHONS", [])
    said = ends_with(launcher, capsys)
    assert "Install uv, or Anki 25.07 or newer" in said and "internet" not in said
    monkeypatch.setattr(launcher, "find_uv", lambda: Path("/somewhere/uv"))
    launcher.fails = "sync"
    said = ends_with(launcher, capsys)
    assert "uv could not set up the dependencies\n" in said and "needs the internet" in said
    assert "nstall uv" not in said


def test_other_pins_get_their_own_folder_and_leave_running_sessions_theirs(launcher, tmp_path, monkeypatch) -> None:
    before = launcher.environment("uv-venv")
    assert before == launcher.environment("uv-venv")
    (tmp_path / "requirements.txt").write_text("other pins")
    monkeypatch.setattr(launcher, "ROOT", tmp_path)
    assert launcher.environment("uv-venv") != before


def test_the_venv_is_kept_until_ankis_python_changes(launcher, tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(ROOT)
    old = python_at(tmp_path / "3.13/python3")
    new = python_at(tmp_path / "3.14/python3")
    current = tmp_path / "Current"
    current.symlink_to(old.parent)

    first = launcher.anki_python(current / "python3")
    assert launcher.anki_python(current / "python3") == first
    assert len(launcher.commands) == 3  # venv, ensurepip and pip, once

    current.unlink()
    current.symlink_to(new.parent)
    assert launcher.anki_python(current / "python3") != first
    assert len(launcher.commands) == 6


def test_a_venv_whose_python_is_gone_is_made_again(launcher, tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(ROOT)
    launcher.anki_python(tmp_path / "anki/python3").unlink()
    assert launcher.anki_python(tmp_path / "anki/python3").is_file()
    assert len(launcher.commands) == 6


def test_an_installation_that_was_cut_off_goes_on_where_it_stopped(launcher, tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(ROOT)
    launcher.fails = "pip"
    with pytest.raises(subprocess.CalledProcessError):
        launcher.anki_python(tmp_path / "anki/python3")
    [venv] = tmp_path.glob("data/venv-*")
    (venv / "downloaded").touch()
    launcher.fails = ""
    launcher.anki_python(tmp_path / "anki/python3")
    assert (venv / "downloaded").is_file() and len(launcher.commands) == 6


def test_two_sessions_that_start_at_once_make_one_venv(launcher, tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(ROOT)
    start = launcher.subprocess.Popen

    def slow(command, **kwargs):
        time.sleep(0.05)
        return start(command, **kwargs)

    monkeypatch.setattr(launcher.subprocess, "Popen", slow)
    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(lambda _: launcher.anki_python(tmp_path / "anki/python3"), range(2))
    assert first == second and len(launcher.commands) == 3


def test_environments_of_earlier_versions_go_a_month_after_the_new_one_came(launcher, tmp_path, monkeypatch) -> None:
    data = tmp_path / "data"
    earlier = [data / "uv-venv", data / "venv", data / "venv-0a1b2c3d", data / "uv-venv-0a1b2c3d"]
    for folder in [*earlier, data / "venv-notes", data / "drafts"]:
        folder.mkdir(parents=True)
        os.utime(folder, (0, 0))
    used = Path(started_with(launcher, monkeypatch)[0]).parents[1]
    assert all(folder.is_dir() for folder in earlier)  # sessions that are still open may use them

    long_ago = time.time() - A_MONTH
    os.utime(used / "pyvenv.cfg", (long_ago, long_ago))
    os.utime(used, (long_ago, long_ago))
    in_use = time.time() - 29 * 24 * 3600
    os.utime(earlier[-1], (in_use, in_use))
    started_with(launcher, monkeypatch)
    assert {folder.name for folder in data.iterdir() if folder.is_dir()} == {
        *(used.name, "uv-venv-0a1b2c3d", "venv-notes", "drafts")
    }
    assert used.stat().st_mtime > long_ago + 3600  # every start counts as use

    monkeypatch.setattr(launcher.shutil, "rmtree", lambda *_, **__: pytest.fail("nothing is left to delete"))
    (used / "pyvenv.cfg").unlink()
    assert started_with(launcher, monkeypatch)  # a clean-up that fails does not keep the server from starting


UV = shutil.which("uv")


@pytest.mark.anyio
@pytest.mark.skipif(not UV, reason="needs uv")
async def test_a_real_start_from_an_empty_data_folder(tmp_path, monkeypatch) -> None:
    """As Claude does it: any python3, another folder, only stdin and stdout."""

    def uv(*args: str) -> str:
        return subprocess.run([str(UV), *args], capture_output=True, text=True, check=True).stdout.strip()

    python_at(tmp_path / "project/random.py").write_text("raise SystemExit('a module of the project was imported')")
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "CLAUDE_PLUGIN_DATA": str(tmp_path / "data"),
        "UV_CACHE_DIR": uv("cache", "dir"),
        "UV_PYTHON_INSTALL_DIR": uv("python", "dir"),
        "ANKI_CONNECT_URL": "http://127.0.0.1:1",
    }
    server = StdioServerParameters(
        command=sys.executable, args=[str(ROOT / "server.py")], env=env, cwd=tmp_path / "project"
    )
    async with Client(stdio_client(server)) as client:
        names = {tool.name for tool in (await client.list_tools()).tools}
    assert {"overview", "draft_add", "undo"} <= names
    assert sorted(entry.name[:8] for entry in (tmp_path / "data").iterdir()) == ["uv-venv-", "venv.loc"]
