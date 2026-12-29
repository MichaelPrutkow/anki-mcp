def main(args: list[str] | None = None) -> None:
    """Run the MCP server. With arguments: one call of a tool from the shell, see cli.py."""
    # Importing registers the tools.
    from anki_mcp import collection, decks, drafts, images, look, stats, undo, youtube  # noqa: F401
    from anki_mcp.server import mcp

    if args:
        from anki_mcp import cli

        raise SystemExit(cli.run(args))
    mcp.run()
