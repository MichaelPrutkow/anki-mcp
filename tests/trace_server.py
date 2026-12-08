"""Run the server and note every message between it and its client, without the content of cards.

For finding out what a client does with the review view: enter this file instead of the server, as in
`"command": ".../.venv/bin/python", "args": [".../tests/trace_server.py"]`, and read `~/.anki-mcp/trace.log`.
"""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import BinaryIO

LOG = Path.home() / ".anki-mcp" / "trace.log"
lock = threading.Lock()
asked: dict[object, str] = {}  # request id -> what was asked, to label the answer


def note(text: str) -> None:
    with lock, LOG.open("a", encoding="utf-8") as log:
        log.write(f"{time.strftime('%H:%M:%S')} pid={os.getpid()} {text}\n")


def describe(direction: str, line: bytes) -> None:
    try:
        message = json.loads(line)
    except ValueError:
        return note(f"{direction} (no JSON, {len(line)} bytes)")
    method, params = message.get("method"), message.get("params") or {}
    if method:
        what = method
        if method == "initialize":
            what += f" client={params.get('clientInfo')} extensions={params.get('capabilities', {}).get('extensions')}"
        elif method == "tools/call":
            arguments, meta = sorted(params.get("arguments") or {}), sorted(params.get("_meta") or {})
            what += f" {params.get('name')} args={arguments} meta={meta}"
        elif method == "resources/read":
            what += f" {params.get('uri')}"
        if "id" in message:
            asked[message["id"]] = what
        return note(f"{direction} {what}")
    label = asked.pop(message.get("id"), "?")
    if "error" in message:
        return note(f"{direction} answer to [{label}]: ERROR {json.dumps(message['error'])[:300]}")
    result = message.get("result") or {}
    facts = [f"{len(line)} bytes"]
    if "isError" in result or "content" in result:
        text = next((b.get("text", "") for b in result.get("content") or [] if b.get("type") == "text"), "")
        facts += [
            f"isError={result.get('isError', False)}",
            f"structured={sorted(result.get('structuredContent') or {})}",
        ]
        facts.append(f"text={text[:70]!r}")
    if "contents" in result:
        facts.append(str([(c.get("mimeType"), len(c.get("text", "")), c.get("_meta")) for c in result["contents"]]))
    if "tools" in result:
        facts.append(f"{len(result['tools'])} tools")
    if "capabilities" in result:
        facts.append(f"server={result.get('serverInfo')} protocol={result.get('protocolVersion')}")
    note(f"{direction} answer to [{label}]: " + " ".join(facts))


def pump(source: BinaryIO, target: BinaryIO, direction: str) -> None:
    for line in iter(source.readline, b""):
        describe(direction, line)
        target.write(line)
        target.flush()
    try:
        target.close()
    except OSError:
        pass


if __name__ == "__main__":
    LOG.parent.mkdir(exist_ok=True)
    note(f"start, parent pid {os.getppid()}")
    server = subprocess.Popen([sys.executable, "-m", "anki_mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert server.stdin and server.stdout
    threading.Thread(target=pump, args=(sys.stdin.buffer, server.stdin, "client ->"), daemon=True).start()
    pump(server.stdout, sys.stdout.buffer, "server ->")
    note(f"server ended with {server.wait()}")
