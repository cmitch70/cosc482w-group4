"""Opening SQLite connections and creating the inventory tables."""

import sqlite3
from pathlib import Path

from flask import current_app, g

SCHEMA_PATH = Path(__file__).with_name("models.sql")


def connect(path):
    """Open a configured connection. path may be ":memory:" (tests)."""
    conn = sqlite3.connect(path)
    # Rows indexable by column name.
    conn.row_factory = sqlite3.Row
    # Enforce REFERENCES (off by default, per connection).
    conn.execute("PRAGMA foreign_keys = ON")
    # WAL: the sync worker's reads and Flask's writes don't block each other.
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db(conn):
    """Create any missing tables. Safe to call on every start-up."""
    _migrate(conn)
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    product_columns = {
        row[1] for row in conn.execute("PRAGMA table_info(products)")
    }
    if "image_filename" not in product_columns:
        conn.execute("ALTER TABLE products ADD COLUMN image_filename TEXT")
    business_columns = {
        row[1] for row in conn.execute("PRAGMA table_info(businesses)")
    }
    channel_columns = {
        row[1] for row in conn.execute("PRAGMA table_info(channels)")
    }
    for column, definition in (
        ("config", "TEXT NOT NULL DEFAULT '{}'"),
        ("needs_reconnect", "INTEGER NOT NULL DEFAULT 0"),
        ("last_error", "TEXT"),
    ):
        if column not in channel_columns:
            conn.execute(f"ALTER TABLE channels ADD COLUMN {column} {definition}")
    for column in ("address", "phone", "email"):
        if column not in business_columns:
            conn.execute(
                f"ALTER TABLE businesses ADD COLUMN {column} TEXT NOT NULL DEFAULT ''"
            )
    conn.commit()


def _migrate(conn):
    """Bring databases made by older versions of models.sql up to date.
    Made this because I was sick of remaking business.db each time I changed something about column names.
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(products)")}
    if "on_hand" in columns:
        # SQLite also rewrites the CHECK constraint to use the new name.
        conn.execute("ALTER TABLE products RENAME COLUMN on_hand TO current_inventory")
        conn.commit()


def get_db():
    """This request's connection, opened on first use and cached in g."""
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


def close_db(exc=None):
    """Close the request's connection (app teardown)."""
    db = g.pop("db", None)
    if db is not None:
        db.close()
