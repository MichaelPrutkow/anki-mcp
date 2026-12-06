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
        await asyncio.to_thread(fcntl.flock, file, fcntl.LOCK_EX)
        yield


def write_atomic(path: Path, text: str) -> None:
    """Replace a file in one step. The temporary file has its own name, so two writers cannot mix their lines."""
    tmp = path.with_name(f"{path.name}.{uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
