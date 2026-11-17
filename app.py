
import os

from flask import Flask, g, render_template, send_from_directory, session
from dashboard import dashboard_bp
from dashboard.routes import homepage as dashboard_homepage
import inventory
import business as business_profile
from markdown_it import MarkdownIt
from markupsafe import Markup
from extensions import csrf
from inventory.db import get_db


def create_app(test_config=None):
    """Application factory. Tests pass test_config to use a temporary database."""
    app = Flask(__name__, instance_relative_config=True)

    markdown = MarkdownIt("commonmark", {"html": False})

    @app.template_filter("markdown")
    def render_markdown(text):
        return Markup(markdown.render(text or ""))

    app.config.from_mapping(
        # Signs session cookies. Set SECRET_KEY in the environment before deploying.
        SECRET_KEY=os.environ.get("SECRET_KEY", "dev-only-change-me"),
        # instance/ is git-ignored.
        DATABASE=os.path.join(app.instance_path, "business.db"),
    )

    if test_config:
        app.config.update(test_config)

    os.makedirs(app.instance_path, exist_ok=True)
    csrf.init_app(app)

    @app.get("/spark-ui/assets/<path:filename>")
    def spark_assets(filename):
        return send_from_directory(
            os.path.join(app.root_path, "spark-ui", "assets"), filename
        )

    @app.before_request
    def load_business():
        # TEMPORARY until the team's login exists: everyone is business 1 (Demo Shop).
        business_id = session.get("business_id", 1)
        g.business = get_db().execute(
            "SELECT * FROM businesses WHERE id = ?", (business_id,)
        ).fetchone()

    @app.context_processor
    def inject_modules():
        from business import service as business_service

        current_business = g.get("business")

        if current_business is None:
            return {
                "inventory_on": False,
                "available_locations": [],
                "active_location": None
            }

        business_id = current_business["id"]

        return {
            "inventory_on": inventory.inventory_enabled(current_business),
            "available_locations": business_service.get_locations(business_id),
            "active_location": business_service.get_active_location(
                business_id,
                session.get("location_id")
            )
        }

    inventory.init_app(app)
    business_profile.init_app(app)
    app.register_blueprint(dashboard_bp)

    @app.route("/")
    def homepage():
        return dashboard_homepage()

    @app.route("/finances/")
    def finances():
        return render_template("finances.html")

    @app.route("/employees/")
    def employees():
        return render_template("employees.html")

    return app
