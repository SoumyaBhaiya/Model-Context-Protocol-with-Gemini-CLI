# in settings.json test is just a custom nickname you give that MCP server so you and gemini cli 
#can recognize it.

from fastmcp import FastMCP

mcp = FastMCP("NotesBot")

NOTES = {
    "welcome": "MCP is officially connected!",
}


@mcp.tool
def save_note(title: str, content:str) -> str:
    NOTES[title.lower()] = content 
    return f"Saved note '{title}"


@mcp.tool
def list_nodes() -> list[str]:
    return list(NOTES.keys())

if __name__ == "__main__":
    mcp.run()

    