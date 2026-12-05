# in settings.json test is just a custom nickname you give that MCP server so you and gemini cli 
#can recognize it.
import sqlite3
from datetime import datetime
from pathlib import Path 
from fastmcp import FastMCP

#Saving notes.db in the same folder as NotesBot.py file (this file)

DB_PATH = Path(__file__).parent / "notes.db"

mcp = FastMCP("NotesBot")

def init_db() -> None: 
    """Creating the notes table on disk if it does not already exist. """
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS notes (
            title TEXT PRIMARY KEY,
            content TEXT NOT NULL,
            updated_at TEXT NOT NULL
            )
            """
        )

def _fetch_note(title: str) -> str:
    """Internal helper used by both read_note (tool) and notes://{title} (Resource)."""
    clean_title = title.strip().lower() 
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute(
            "SELECT content, updated_at FROM notes WHERE title = ?",
            (clean_title,),
        ).fetchone()

    if not row:
        return f"Error: No note found with title '{clean_title}'."
    return f"[{clean_title}] (updated {row[1]}):\n{row[0]}"

#making sure notes.db exists the moment the server boots
init_db()

#MAKING TOOLS NOW, (AI WILL DECIDE WHEN TO CALL THESE.)


@mcp.tool
def save_note(title: str, content:str) -> str:
    """Create a new note, or update an existing note of the title already exists."""
    clean_title = title.strip().lower()
    if not clean_title:
        return "Error: Note title cannot be empty." 

    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            INSERT INTO notes (title, content, updated_at)
            VALUES (?, ? ,?)
            ON CONFLICT(title) DO UPDATE SET
                content = excluded.content,
                updated_at = excluded.updated_at
            """,
            (clean_title, content.strip(), timestamp)
        )
    return f" Saved note '{clean_title}' at {timestamp}"

@mcp.tool
def list_notes() -> list[str]:
    """Return a sorted list of all saved notes title."""
    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute("SELECT title FROM notes ORDER BY title").fetchall()
    return [row[0] for row in rows]




if __name__ == "__main__":
    mcp.run()

