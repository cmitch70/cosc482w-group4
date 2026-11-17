"""Creating the finances tables.

Connections come from inventory.db (connect / get_db / close_db) so the whole
app shares one SQLite connection per request. If db.py ever moves to the
project root as a shared module, only the import below changes.
"""

from pathlib import Path

SCHEMA_PATH = Path(__file__).with_name("models.sql")


def init_db(conn):
    """Create any missing tables. Safe to call on every start-up."""
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
