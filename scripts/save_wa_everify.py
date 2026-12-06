import psycopg2
import sqlite3
from pathlib import Path

# Connect to Postgres
pg_conn = psycopg2.connect("postgresql://analytics_ro:analytics_ro_dev_pass@localhost:5432/analytics")
cursor = pg_conn.cursor()

cursor.execute("""
    SELECT employer, doing_business_as, account_status, workforce_size 
    FROM employers 
    WHERE opted_everify_plus = TRUE AND 'WA' = ANY(hiring_states) 
    ORDER BY employer
""")

rows = cursor.fetchall()
cursor.close()
pg_conn.close()

print(f"Found {len(rows)} Washington E-Verify employers.")

# Format content
lines = []
for r in rows:
    employer, dba, status, workforce = r
    dba_str = f" (DBA: {dba})" if dba else ""
    lines.append(f"- {employer}{dba_str} - Status: {status}, Workforce: {workforce}")

content = f"Washington E-Verify Employers (Total: {len(rows)})\n\n" + "\n".join(lines)

# Save to notes.db
db_path = Path("notes.db")
with sqlite3.connect(db_path) as conn:
    conn.execute(
        """
        INSERT INTO notes (title, content, updated_at)
        VALUES (?, ?, datetime('now'))
        ON CONFLICT(title) DO UPDATE SET
            content = excluded.content,
            updated_at = excluded.updated_at
        """,
        ("washington e-verify employers", content)
    )

print("Successfully saved note 'washington e-verify employers' to notes.db")
