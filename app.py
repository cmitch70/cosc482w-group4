import os

from flask import Flask, g, render_template, session

import inventory
from extensions import csrf
from inventory.db import get_db
from modules import dashboard_cards


def create_app(test_config=None):
	"""Application factory. Tests pass test_config to use a temporary database."""
	app = Flask(__name__, instance_relative_config=True)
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

	@app.before_request
	def load_business():
		# TEMPORARY until the team's login exists: everyone is business 1 (Demo Shop).
		business_id = session.get("business_id", 1)
		g.business = get_db().execute(
			"SELECT * FROM businesses WHERE id = ?", (business_id,)
		).fetchone()

	@app.context_processor
	def inject_modules():
		# Template globals (shows/hides the Inventory nav link).
		return {"inventory_on": inventory.inventory_enabled(g.get("business"))}

	inventory.init_app(app)

	@app.route("/")
	def homepage():
		return render_template("index.html", cards=dashboard_cards(app, g.business))

	@app.route("/finances/")
	def finances():
		return render_template("finances.html")

	@app.route("/employees/")
	def employees():
		return render_template("employees.html")

	@app.route("/business/")
	def business():
		return render_template("business.html")

	return app
