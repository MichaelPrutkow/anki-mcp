"""The tools from a shell, for sessions without the MCP server."""

import io
import json
from pathlib import Path

import pytest
from fake_anki import FakeAnki
from test_decks import DECK, MEMORY

from anki_mcp import cli


def test_the_tools_are_listed_and_described(anki: FakeAnki, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.run(["tools"]) == 0
    listed = capsys.readouterr().out.splitlines()
    assert len(listed) >= 25 and any(line.startswith("deck_export: Write cards into an .apkg file") for line in listed)
    assert cli.run(["help", "deck_export"]) == 0
    told = capsys.readouterr().out
    assert "Parameters:" in told and "  to (string, required): What to write" in told
    assert '  format (string, one of apkg, text, default "apkg")' in told
    assert cli.run(["help", "draft_edit"]) == 0  # what a list holds is described too
    told = capsys.readouterr().out
    assert "  replace (array, default null): Find and replace across the draft" in told
    assert "    each of them has:\n      find (string, required): Text to find" in told
    assert "      remove (boolean, default false): Remove the card from the draft" in told


def test_a_call_prints_what_the_tool_answers(
    anki: FakeAnki, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "memory.md").write_text(MEMORY, encoding="utf-8")
    arguments = {"path": str(tmp_path / "memory.md"), "deck": DECK, "confirm": False}
    assert cli.run(["call", "deck_apply", json.dumps(arguments)]) == 0
    assert "added 1 note." in capsys.readouterr().out and len(anki.notes) == 1
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"path": str(tmp_path / "memory.md")})))
    assert cli.run(["call", "deck_check"]) == 0  # the arguments on stdin
    assert "1 the same" in capsys.readouterr().out


def test_a_picture_is_saved_and_named(
    anki: FakeAnki, tmp_path: Path, capsys: pytest.CaptureFixture[str], camera: list[str]
) -> None:
    (tmp_path / "memory.md").write_text(MEMORY, encoding="utf-8")
    arguments = {"path": str(tmp_path / "memory.md"), "deck": DECK, "preview_cards": ["all"]}
    assert cli.run(["call", "deck_check", json.dumps(arguments)]) == 0
    out = capsys.readouterr().out
    picture = Path(out.split("[picture: ")[1].split("]")[0])
    assert picture.suffix == ".png" and picture.read_bytes().startswith(b"\x89PNG")


def test_what_goes_wrong_ends_with_an_error(
    anki: FakeAnki, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert cli.run(["call", "deck_check", '{"path": "relative"}']) == 1
    assert "pass the absolute path" in capsys.readouterr().out
    assert cli.run(["call", "no_such_tool"]) == 2
    assert "There is no tool 'no_such_tool'. There are: " in capsys.readouterr().err
    assert cli.run(["frobnicate"]) == 2 and cli.run(["call"]) == 2
    assert "python3 server.py call deck_export" in capsys.readouterr().err
    with pytest.raises(SystemExit, match="The arguments are no JSON"):
        cli.run(["call", "overview", "{deck: Biology}"])
    with pytest.raises(SystemExit, match="one JSON object"):
        cli.run(["call", "overview", "[1]"])
