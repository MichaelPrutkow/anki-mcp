"""Starts the plugin's MCP server on macOS and Linux, with nothing to install beyond Anki.

The plugin runs this file with whatever `python3` there is (it only needs the standard library, Python 3.8 or
newer). It then starts the server again with a Python that has the server's dependencies:

1. An environment made by uv, which is also looked for where apps started from the Dock do not look (their PATH
   lacks Homebrew and ~/.local/bin).
2. Without uv, or if uv cannot make it, a venv on the Python that comes with Anki (inside the app since 26.05,
   installed by the launcher in 25.07 to 25.09), filled from requirements.txt: pinned versions with hashes,
   prebuilt wheels only. Nothing is written into Anki's own folders.

Both live in the plugin's data folder, one for each set of pinned versions: an update that changes them makes a new
one and leaves the old one to the sessions that are still open. The first start needs the internet.

Everything but the MCP protocol goes to stderr: stdout belongs to Claude.
"""

import fcntl
import hashlib
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SERVE = "serve"  # the argument of the second start, which runs the server itself
HOME = Path.home()
DATA = Path(os.environ.get("CLAUDE_PLUGIN_DATA") or HOME / ".anki-mcp")
UV_PLACES = [
    HOME / ".local/bin/uv",
    Path("/opt/homebrew/bin/uv"),
    Path("/usr/local/bin/uv"),
    HOME / ".cargo/bin/uv",
]
BUNDLED = "Anki.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3"
ANKI_PYTHONS = [
    # Anki 26.05 and newer carries its Python: the macOS app, the Linux install.sh (default and ~/.local prefix)
    Path("/Applications") / BUNDLED,
    HOME / "Applications" / BUNDLED,
    Path("/usr/local/share/anki/python/bin/python3"),
    HOME / ".local/share/anki/python/bin/python3",
    # the launcher of Anki 25.07 to 25.09; updating Anki leaves this venv behind, so it comes last
    HOME / "Library/Application Support/AnkiProgramFiles/.venv/bin/python",
    Path(os.environ.get("XDG_DATA_HOME") or HOME / ".local/share") / "AnkiProgramFiles/.venv/bin/python",
]
# The only variables of the user's shell that the server and the programs it starts (uv, pip, Graphviz, Anki) see.
KEEP = {
    *("PATH", "HOME", "USER", "LOGNAME", "SHELL", "TMPDIR", "LANG", "LANGUAGE", "TZ"),
    *("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS"),  # Anki's window on Linux
    *("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE"),
    *("UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR", "UV_NATIVE_TLS", "UV_SYSTEM_CERTS"),
}
# X11's own variables are one word (where its cookie file is, XMODIFIERS). Qt reads scaling and input method from QT_*.
KEEP_TOO = re.compile(r"(LC|XDG|ANKI|QT)_\w+|X[A-Z]+")
UNUSED = 30 * 24 * 3600  # seconds after which an environment no session has started from is deleted


def say(message: str) -> None:
    print(f"anki-mcp: {message}", file=sys.stderr, flush=True)


def forget_the_rest() -> None:
    """Take all other variables out of the environment before anything is started. Proxies count in lower case too."""
    for name in list(os.environ):
        if name.upper() not in KEEP and not KEEP_TOO.fullmatch(name):
            del os.environ[name]


def find_uv():
    on_path = shutil.which("uv")
    for uv in ([Path(on_path)] if on_path else []) + UV_PLACES:
        if uv.is_file() and os.access(uv, os.X_OK):
            return uv
    return None


def environment(kind: str, base: str = "") -> Path:
    """The folder of the environment for the pinned versions, and for the Python it is made on."""
    pins = (ROOT / "requirements.txt").read_bytes()
    return DATA / f"{kind}-{hashlib.sha256(pins + base.encode()).hexdigest()[:8]}"


def filled(folder: Path, steps: list, start_over: bool = False) -> Path:
    """The Python of an environment. The steps make it once, later starts find it complete."""
    python, complete = folder / "bin/python", folder / "complete"
    DATA.mkdir(parents=True, exist_ok=True)
    with (DATA / "venv.lock").open("w") as lock:
        # Of two Claude sessions that start at once, the second waits here and finds it done. The steps hold the lock
        # as well: Claude ends a start that takes 30 seconds, and the installation goes on without this process.
        fcntl.flock(lock, fcntl.LOCK_EX)
        if complete.is_file() and python.is_file():
            return python
        say(f"installing dependencies into {folder} (first start only)")
        if start_over:
            shutil.rmtree(folder, ignore_errors=True)
        for step in steps:
            # Not subprocess.run(): it kills the step when Claude interrupts this process.
            options = {"stdin": subprocess.DEVNULL, "stdout": sys.stderr, "pass_fds": [lock.fileno()]}
            failed = subprocess.Popen(step, start_new_session=True, **options).wait()
            if failed:
                raise subprocess.CalledProcessError(failed, step)
        complete.touch()
    return python


def uv_python(uv: Path):
    """The Python of the environment that uv fills as locked in uv.lock. None if uv could not."""
    folder = environment("uv-venv")
    # The server is started from its source folder: installed, it would point all versions to the folder of one.
    sync = [str(uv), "sync", "--frozen", "--no-dev", "--no-install-project", "--quiet"]
    os.environ["UV_PROJECT_ENVIRONMENT"] = str(folder)
    try:
        # Cut off, uv leaves half a package and takes it for a whole one later. Its downloads are safe in its cache.
        return filled(folder, [sync], start_over=True)
    except (OSError, subprocess.CalledProcessError):
        return None
    finally:
        del os.environ["UV_PROJECT_ENVIRONMENT"]


def anki_python(python: Path) -> Path:
    """The Python of a venv on Anki's Python, filled from requirements.txt."""
    venv = environment("venv", str(python.resolve()))  # an Anki update can bring another Python
    venv_python = str(venv / "bin/python")
    # Python would put __pycache__ folders into Anki.app, which breaks the app's code signature.
    os.environ["PYTHONPYCACHEPREFIX"] = str(venv / "pycache")
    pip = [venv_python, "-m", "pip", "install", "--quiet", "--disable-pip-version-check"]
    pip += ["--require-hashes", "--only-binary", ":all:", "-r", str(ROOT / "requirements.txt")]
    steps = [
        # pip comes in a step of its own: venv would run ensurepip with -I, which ignores PYTHONPYCACHEPREFIX
        [str(python), "-m", "venv", "--without-pip", str(venv)],
        [venv_python, "-m", "ensurepip", "--default-pip"],
        pip,
    ]
    return filled(venv, steps)


def clean_up(used: Path) -> None:
    """Delete the environments of earlier versions, 80 MB each, a month after they were last needed."""
    os.utime(used)
    replaced = (used / "pyvenv.cfg").stat().st_mtime  # until then sessions may have started from the others
    others = [f for f in DATA.iterdir() if f != used and re.fullmatch(r"(uv-)?venv(-[0-9a-f]{8})?", f.name)]
    for folder in others:
        if time.time() - max(replaced, folder.stat().st_mtime) > UNUSED:
            shutil.rmtree(folder, ignore_errors=True)


def find_python() -> Path:
    """A Python that has the server's dependencies. Ends the launcher if there is none."""
    uv = find_uv()
    python = uv_python(uv) if uv else None
    if python:
        return python
    base = next((place for place in ANKI_PYTHONS if place.is_file()), None)
    if not uv and not base:
        say("found neither uv nor Anki's own Python. Install uv, or Anki 25.07 or newer in its usual place.")
        sys.exit(1)
    if uv:
        say("uv could not set up the dependencies" + (", trying the Python that comes with Anki" if base else ""))
    try:
        if base:
            return anki_python(base)
    except (OSError, subprocess.CalledProcessError) as e:
        say(f"could not install the dependencies with Anki's Python: {e}")
    say("The first start needs the internet: go online, then start a new session.")
    sys.exit(1)


def start_again(arguments=()) -> None:
    forget_the_rest()
    os.chdir(ROOT)  # "python -m" looks for modules in the current folder first, and Claude was opened in any project
    python = find_python()
    try:
        clean_up(python.parents[1])
    except OSError as e:
        say(f"could not clean up: {e}")
    os.execv(str(python), [str(python), str(ROOT / "server.py"), SERVE, *arguments])


if __name__ == "__main__":
    if sys.argv[1:2] != [SERVE]:
        start_again(sys.argv[1:])
    sys.path.insert(0, str(ROOT / "src"))
    from anki_mcp import main

    main(sys.argv[2:])  # nothing: the server. "call <tool> <arguments>" and the like: one call from a shell
