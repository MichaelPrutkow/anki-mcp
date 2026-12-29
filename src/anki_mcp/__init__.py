def main() -> None:
    # Importing registers the tools.
    from anki_mcp import collection, decks, drafts, images, look, stats, undo, youtube  # noqa: F401
    from anki_mcp.server import mcp

    mcp.run()
