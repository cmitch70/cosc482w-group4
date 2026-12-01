"""DEMO ONLY: simulated Shopify, Etsy and custom-site stores served at /sandbox.

They answer the same HTTP calls as the real APIs (only the parts our adapters
use), so a demo exercises the real adapter code end to end. Turn off with
INVENTORY_SANDBOX=0 (or config) for a real deployment.
"""

from pathlib import Path

from flask import Blueprint

sandbox_bp = Blueprint("sandbox", __name__, url_prefix="/sandbox", template_folder="templates")

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def init_app(app, db):
    from extensions import csrf
    db.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    # A stand-in for another company's site: its API calls carry no CSRF token.
    csrf.exempt(sandbox_bp)
    app.register_blueprint(sandbox_bp)


from . import routes  # noqa: E402,F401
