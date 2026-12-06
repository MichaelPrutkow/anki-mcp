"""Starts the plugin's MCP server on macOS and Linux, with nothing to install beyond Anki.

The plugin runs this file with whatever `python3` there is (it only needs the standard library, Python 3.8 or
newer). It then starts the server again with a Python that has the server's dependencies:

1. uv, also where apps started from the Dock do not look (their PATH lacks Homebrew and ~/.local/bin). Its
   environment lives in the plugin's data folder, so a plugin update does not build it again.
2. Without uv, or if uv cannot set up the environment (no network on the first start, say), the Python that
   comes with Anki (inside the app since 26.05, installed by the launcher in 25.07 to
   25.09): a venv on it in the plugin's data folder, filled once from requirements.txt (pinned versions with
   hashes, prebuilt wheels only). Nothing is written into Anki's own folders.

Everything but the MCP protocol goes to stderr: stdout belongs to Claude.
"""

import filecmp
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STARTED = "ANKI_MCP_STARTED"  # set for the second start, which runs the server itself
HOME = Path.home()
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
# All the server and the programs it starts (uv, pip, Graphviz, Anki) get from the user's environment.
# Whatever else is set there, such as keys and tokens, stays behind.
KEEP = {
    *("PATH", "HOME", "USER", "LOGNAME", "SHELL", "TMPDIR", "LANG", "LANGUAGE", "TZ"),
    *("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS"),  # Anki's window on Linux
    *("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE"),
    *("UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR", "UV_NATIVE_TLS"),
}
KEEP_PREFIXES = ("LC_", "XDG_", "ANKI_", "CLAUDE_PLUGIN_")


def say(message: str) -> None:
    print(f"anki-mcp: {message}", file=sys.stderr, flush=True)


def find_uv():
    on_path = shutil.which("uv")
    for uv in ([Path(on_path)] if on_path else []) + UV_PLACES:
        if uv.is_file() and os.access(uv, os.X_OK):
            return uv
    return None


def anki_venv(python: Path, env: dict) -> Path:
    """A venv on Anki's Python with the server's dependencies, made once per requirements.txt and Python."""
    venv = Path(os.environ.get("CLAUDE_PLUGIN_DATA") or HOME / ".anki-mcp") / "venv"
    requirements = ROOT / "requirements.txt"
    installed = venv / "requirements.txt"
    base = venv / "base-python"  # an Anki update can bring another Python, and the venv only links to it
    wanted = str(python.resolve())
    if (
        installed.is_file()
        and filecmp.cmp(requirements, installed, shallow=False)
        and base.is_file()
        and base.read_text() == wanted
        and (venv / "bin/python").is_file()
    ):
        return venv
    say(f"installing dependencies into {venv} (first start only)")
    shutil.rmtree(venv, ignore_errors=True)
    venv_python = str(venv / "bin/python")
    pip = [venv_python, "-m", "pip", "install", "--quiet", "--disable-pip-version-check"]
    pip += ["--require-hashes", "--only-binary", ":all:", "-r", str(requirements)]
    # pip is added in a step of its own: venv would run ensurepip with -I, which ignores PYTHONDONTWRITEBYTECODE
    steps = [
        [str(python), "-m", "venv", "--without-pip", str(venv)],
        [venv_python, "-m", "ensurepip", "--default-pip"],
        pip,
    ]
    try:
        for step in steps:
            subprocess.run(step, check=True, stdout=sys.stderr, env=env)
    except (OSError, subprocess.CalledProcessError):
        shutil.rmtree(venv, ignore_errors=True)
        say("could not install the dependencies with Anki's Python. Install uv instead.")
        sys.exit(1)
    base.write_text(wanted)
    shutil.copyfile(requirements, installed)
    return venv


def kept_environment() -> dict:
    """The variables in KEEP; proxies also count in lower case, the way curl spells them."""
    return {name: value for name, value in os.environ.items() if name.upper() in KEEP or name.startswith(KEEP_PREFIXES)}


def uv_environment(uv: Path, env: dict) -> bool:
    """Let uv install the dependencies, as locked in uv.lock. False if it could not."""
    data = os.environ.get("CLAUDE_PLUGIN_DATA")
    if data:
        # The plugin's own folder is new with every version; the data folder stays.
        env["UV_PROJECT_ENVIRONMENT"] = str(Path(data) / "uv-venv")
    sync = [str(uv), "sync", "--directory", str(ROOT), "--frozen", "--no-dev", "--quiet"]
    try:
        done = subprocess.run(sync, stdout=sys.stderr, env=env, check=False)
    except OSError:
        return False
    return done.returncode == 0


def start_again() -> None:
    env = {**kept_environment(), STARTED: "1"}
    uv = find_uv()
    if uv and uv_environment(uv, env):
        args = [str(uv), "run", "--directory", str(ROOT), "--no-sync", "--quiet", str(ROOT / "server.py")]
        os.execve(str(uv), args, env)
    if uv:
        say("uv could not set up the dependencies, trying the Python that comes with Anki")
        env.pop("UV_PROJECT_ENVIRONMENT", None)
    for python in ANKI_PYTHONS:
        if python.is_file():
            # Python would put __pycache__ folders into Anki.app, which breaks the app's code signature
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            venv_python = anki_venv(python, env) / "bin/python"
            env["PYTHONPATH"] = str(ROOT / "src")
            os.execve(str(venv_python), [str(venv_python), str(ROOT / "server.py")], env)
    say("found neither a working uv nor Anki's own Python. Install uv, or Anki 25.07 or newer in its usual place.")
    sys.exit(1)


if __name__ == "__main__":
    if os.environ.get(STARTED) != "1":
        start_again()
    from anki_mcp import main

    main()
