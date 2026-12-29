"""Files that several servers share: every Claude session runs its own server on the same folders."""

import asyncio
import fcntl
import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4


@asynccontextmanager
async def locked(path: Path) -> AsyncGenerator[None, None]:
    """Hold a lock file, so that one server at a time works on what it guards."""
    with path.open("w") as file:
        while True:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            # Asking again instead of waiting in a thread: closing the file of a call that was cancelled would
            # stop the whole server until the lock is free.
            except BlockingIOError:
                await asyncio.sleep(0.05)
        yield


def write_atomic(path: Path, text: str) -> None:
    """Replace a file in one step. The temporary file has its own name, so two writers cannot mix their lines."""
    tmp = path.with_name(f"{path.name}.{uuid4().hex[:8]}.tmp")
    try:
        with tmp.open("w", encoding="utf-8") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())  # or a power cut could leave an empty file under the name
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def data_folder() -> Path:
    """Where drafts, the undo log and backups are kept: ~/.anki-mcp, or the folder ANKI_MCP_HOME names (for a
    cloud session, whose home folder is gone with the session)."""
    folder = Path(os.environ.get("ANKI_MCP_HOME") or Path.home() / ".anki-mcp").expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    return folder
