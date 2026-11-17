from pathlib import Path

from flask import Blueprint

business_bp = Blueprint(
    "business_profile",
    __name__,
    url_prefix="/business"
)

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def init_app(app):
    from inventory.db import get_db

    with app.app_context():
        db = get_db()
        db.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))

    app.register_blueprint(business_bp)


from . import routes