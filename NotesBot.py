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

@mcp.tool
def read_note(title: str) -> str:
    """Read the full text of a single saved note by its title"""
    return _fetch_note(title)

@mcp.tool 
def search_notes(keyword: str) -> str:
    """Search all saved notes for a keyboard in either the title or body text. """
    pattern = f"%{keyword.strip().lower()}%"
    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute(
            """
            SELECT title, content FROM notes
            WHERE LOWER(title) LIKE ? or LOWER(content) LIKE ?
            ORDER BY title
            """,
            (pattern, pattern),
        ).fetchall()
    if not rows:
        return f"No notes matched '{keyword}'."
    return "\n".join(f"- {title}: {content}" for title, content in rows)

@mcp.tool
def delete_note(title: str) -> str:
    """Permanently delete a saved note by its title."""
    clean_title = title.strip().lower()
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.execute(
            "DELETE FROM notes WHERE title = ?",
            (clean_title,),
            )
    if cursor.rowcount == 0:
        return f"Error: No note named '{clean_title} exists to delete."
    return f"Deleted note '{clean_title}'."


#RESOURCES (Read only data by URI)

@mcp.resource("notes://all")
def all_notes_resource() -> str:
    """Expose every saved ntoe as one read-only document."""
    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute(
            "SELECT title, content, updated_at FROM notes ORDER BY title"
        ).fetchall()
    if not rows:
        return "no notes saved yet."
    return "\n\n".join(
        f"## {title} (updated {updated_at})\n{content}"
        for title, content, updated_at in rows 
    )

@mcp.resource("notes://{title}")
def single_note_resource(title: str) -> str:
    """Expose a single note by URI, such as notes://mcp-ideas. """
    return _fetch_note(title)

#PROMPT

@mcp.prompt
def review_notes() -> str:
    """Ask the AI to read all saved notes and organize them into a clean summary."""
    return( 
        "List all my saved notes, read each one, and organize them into a "
        "clear bullet-point summary by topic."
    )



if __name__ == "__main__":
    mcp.run()

