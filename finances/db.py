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
    columns = {
        row[1] for row in conn.execute("PRAGMA table_info(sale_items)")
    }
    if "unit_cost_cents" not in columns:
        conn.execute(
            "ALTER TABLE sale_items ADD COLUMN unit_cost_cents "
            "INTEGER NOT NULL DEFAULT 0 CHECK (unit_cost_cents >= 0)"
        )
    sale_columns = {row[1] for row in conn.execute("PRAGMA table_info(sales)")}
    if "import_ref" not in sale_columns:
        conn.execute("ALTER TABLE sales ADD COLUMN import_ref TEXT")
    conn.commit()
