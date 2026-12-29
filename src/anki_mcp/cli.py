"""The tools from a shell, for sessions that do not start the plugin's MCP server: cloud sessions and threads of a
project. Claude calls them there through the launcher, with the arguments it would give the tool:

    python3 server.py tools                      the tools, a line each
    python3 server.py help deck_export           one tool and its parameters
    python3 server.py call deck_export '{"to": "/work/os.apkg", "cards": "/work/os/cards", "deck": "OS"}'
    python3 server.py call draft_add < arguments.json

A call prints what the tool answers. A picture is saved and named by its path, for Claude to read. Nobody is asked
in a dialog here: what the user said in the chat is the approval, as in every app that shows no dialogs.
"""

import asyncio
import base64
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

USAGE = (__doc__ or "").split("\n\n")[1]


def _parameters(schema: dict[str, Any], indent: str = "  ") -> list[str]:
    """A line for each parameter. Where one is a list of objects, or an object, its fields follow a step further in."""
    required = set(schema.get("required", []))
    lines = []
    for name, about in schema.get("properties", {}).items():
        shapes = [about] if "type" in about else about.get("anyOf", [])
        kind = " or ".join(str(one["type"]) for one in shapes if one.get("type") not in (None, "null")) or "any"
        choices = f", one of {', '.join(map(str, about['enum']))}" if "enum" in about else ""
        need = "required" if name in required else f"default {json.dumps(about.get('default'))}"
        lines.append(f"{indent}{name} ({kind}{choices}, {need}): {about.get('description', '')}".rstrip(": "))
        for one in shapes:
            inner = one.get("items", one)
            if inner.get("properties"):
                lines.append(f"{indent}  {'each of them' if 'items' in one else 'it'} has:")
                lines += _parameters(inner, indent + "    ")
    return lines


def _arguments(given: list[str]) -> dict[str, Any]:
    """The arguments of a call: a JSON object after the name of the tool, or on stdin."""
    text = given[0] if given else "" if sys.stdin.isatty() else sys.stdin.read()
    try:
        arguments = json.loads(text) if text.strip() else {}
    except ValueError as e:
        raise SystemExit(
            f'The arguments are no JSON ({e}). They are one object, like \'{{"deck": "Biology"}}\'.'
        ) from e
    if not isinstance(arguments, dict):
        raise SystemExit('The arguments are one JSON object, like \'{"deck": "Biology"}\'.')
    return arguments


async def _run(command: str, name: str, arguments: dict[str, Any]) -> int:
    from mcp.client import Client

    from anki_mcp.server import mcp

    async with Client(mcp) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        if command == "tools":
            for tool in tools.values():
                print(f"{tool.name}: {(tool.description or '').split('. ')[0].split(chr(10))[0].strip()}")
            return 0
        if name not in tools:
            print(f"There is no tool '{name}'. There are: {', '.join(tools)}", file=sys.stderr)
            return 2
        if command == "help":
            print(tools[name].description, "", "Parameters:", *_parameters(tools[name].input_schema), sep="\n")
            return 0
        result = await client.call_tool(name, arguments)
        folder = None
        for number, part in enumerate(result.content, start=1):
            if part.type == "text":
                print(part.text)
            elif part.type == "image":
                folder = folder or Path(tempfile.mkdtemp(prefix="anki-mcp-"))
                picture = folder / f"{name}-{number}.{part.mime_type.split('/')[-1]}"
                picture.write_bytes(base64.b64decode(part.data))
                print(f"[picture: {picture}]")
        return 1 if result.is_error else 0


def run(args: list[str]) -> int:
    command, name = args[0], args[1] if len(args) > 1 else ""
    if command not in ("tools", "help", "call") or (command != "tools" and not name):
        print(USAGE, file=sys.stderr)
        return 2
    return asyncio.run(_run(command, name, _arguments(args[2:]) if command == "call" else {}))
