
import os
import sqlite3

from flask import (
	Flask, flash, g, redirect, render_template, request,
	send_from_directory, session, url_for,
)
from dashboard import dashboard_bp
from dashboard.routes import homepage as dashboard_homepage
import inventory
import finances
import employees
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
		db = get_db()
		business_id = session.get("business_id")
		g.business = (
			db.execute("SELECT * FROM businesses WHERE id = ?", (business_id,)).fetchone()
			if business_id is not None else None
		)
		if g.business is None:
			g.business = db.execute(
				"SELECT * FROM businesses ORDER BY id LIMIT 1"
			).fetchone()
			if g.business is not None:
				session["business_id"] = g.business["id"]

	@app.context_processor
	def inject_modules():
		db = get_db()
		notifications = []
		business = g.get("business")
		if business is not None:
			business_id = business["id"]
			sale = db.execute(
				"SELECT total_cents FROM sales WHERE business_id=? "
				"ORDER BY sold_at DESC, id DESC LIMIT 1",
				(business_id,),
			).fetchone()
			if sale is not None:
				notifications.append({
					"message": f"New sale received: ${sale['total_cents'] / 100:,.2f}",
					"kind": "sale",
				})
			employee = db.execute(
				"SELECT first_name, last_name FROM employees WHERE business_id=? "
				"ORDER BY created_at DESC, id DESC LIMIT 1",
				(business_id,),
			).fetchone()
			if employee is not None:
				notifications.append({
					"message": "Employee registered: "
					+ " ".join(part for part in (
						employee["first_name"], employee["last_name"]
					) if part),
					"kind": "employee",
				})
			for product in db.execute(
				"SELECT name, current_inventory FROM products "
				"WHERE business_id=? AND is_active=1 AND current_inventory<=reorder_point "
				"ORDER BY current_inventory, name",
				(business_id,),
			):
				notifications.append({
					"message": f"Stock running low: {product['name']} "
					+ f"({product['current_inventory']} left)",
					"kind": "stock-empty" if product["current_inventory"] == 0 else "stock-low",
				})
		return {
			"inventory_on": inventory.inventory_enabled(g.get("business")),
			"business_locations": db.execute(
				"SELECT id, name FROM businesses ORDER BY name COLLATE NOCASE"
			).fetchall(),
			"current_business": g.get("business"),
			"notifications": notifications,
		}

	inventory.init_app(app)
	# After inventory: our foreign keys point at its tables.
	finances.init_app(app)
	app.register_blueprint(dashboard_bp)
	employees.init_app(app)

	@app.route("/")
	def homepage():
		return dashboard_homepage()


	@app.route("/business/")
	def business():
		db = get_db()
		return render_template(
			"business.html",
			businesses=db.execute(
				"SELECT * FROM businesses ORDER BY name COLLATE NOCASE"
			).fetchall(),
			form={},
		)

	@app.post("/business/switch")
	def switch_business():
		business_id = request.form.get("business_id", type=int)
		business = get_db().execute(
			"SELECT id FROM businesses WHERE id = ?", (business_id,)
		).fetchone()
		if business is None:
			flash("Choose an existing business location.", "error")
		else:
			session["business_id"] = business["id"]
		return redirect(url_for("homepage"))

	@app.post("/business/locations")
	def create_business_location():
		name = (request.form.get("name") or "").strip()
		kind = (request.form.get("type") or "retail").strip().lower()
		if not name or len(name) > 200:
			flash("Enter a location name up to 200 characters.", "error")
			return redirect(url_for("business"))
		if kind not in {"retail", "sales", "market", "ecommerce", "wholesale", "hybrid", "service"}:
			flash("Choose a valid business type.", "error")
			return redirect(url_for("business"))
		db = get_db()
		with db:
			cursor = db.execute(
				"INSERT INTO businesses (name, type, address, phone, email) VALUES (?, ?, ?, ?, ?)",
				(name, kind, (request.form.get("address") or "").strip(),
				 (request.form.get("phone") or "").strip(),
				 (request.form.get("email") or "").strip()),
			)
		session["business_id"] = cursor.lastrowid
		flash("Business location added.", "success")
		return redirect(url_for("business"))

	@app.post("/business/locations/<int:business_id>/edit")
	def update_business_location(business_id):
		name = (request.form.get("name") or "").strip()
		kind = (request.form.get("type") or "").strip().lower()
		if not name or len(name) > 200:
			flash("Enter a location name up to 200 characters.", "error")
		elif kind not in {"retail", "sales", "market", "ecommerce", "wholesale", "hybrid", "service"}:
			flash("Choose a valid business type.", "error")
		else:
			db = get_db()
			with db:
				result = db.execute(
					"UPDATE businesses SET name=?, type=?, address=?, phone=?, email=? WHERE id=?",
					(name, kind, (request.form.get("address") or "").strip(),
					 (request.form.get("phone") or "").strip(),
					 (request.form.get("email") or "").strip(), business_id),
				)
			flash("Location updated." if result.rowcount else "Location not found.", "success" if result.rowcount else "error")
		return redirect(url_for("business"))

	@app.post("/business/locations/<int:business_id>/delete")
	def delete_business_location(business_id):
		db = get_db()
		if db.execute("SELECT 1 FROM businesses WHERE id=?", (business_id,)).fetchone() is None:
			flash("Location not found.", "error")
			return redirect(url_for("business"))
		try:
			with db:
				db.execute("DELETE FROM employee_time_entries WHERE business_id=?", (business_id,))
				db.execute("DELETE FROM employee_leave WHERE business_id=?", (business_id,))
				db.execute("DELETE FROM employees WHERE business_id=?", (business_id,))
				db.execute("DELETE FROM sale_items WHERE sale_id IN (SELECT id FROM sales WHERE business_id=?)", (business_id,))
				db.execute("DELETE FROM sales WHERE business_id=?", (business_id,))
				db.execute("DELETE FROM expenses WHERE business_id=?", (business_id,))
				db.execute("DELETE FROM sync_audit WHERE channel_id IN (SELECT id FROM channels WHERE business_id=?) OR outbox_id IN (SELECT id FROM sync_outbox WHERE channel_id IN (SELECT id FROM channels WHERE business_id=?))", (business_id, business_id))
				db.execute("DELETE FROM credentials WHERE channel_id IN (SELECT id FROM channels WHERE business_id=?)", (business_id,))
				db.execute("DELETE FROM channel_orders WHERE channel_id IN (SELECT id FROM channels WHERE business_id=?)", (business_id,))
				db.execute("DELETE FROM stock_movements WHERE product_id IN (SELECT id FROM products WHERE business_id=?)", (business_id,))
				db.execute("DELETE FROM sync_outbox WHERE product_id IN (SELECT id FROM products WHERE business_id=?) OR channel_id IN (SELECT id FROM channels WHERE business_id=?)", (business_id, business_id))
				db.execute("DELETE FROM channel_listings WHERE product_id IN (SELECT id FROM products WHERE business_id=?) OR channel_id IN (SELECT id FROM channels WHERE business_id=?)", (business_id, business_id))
				db.execute("DELETE FROM channels WHERE business_id=?", (business_id,))
				db.execute("DELETE FROM product_custom_values WHERE product_id IN (SELECT id FROM products WHERE business_id=?)", (business_id,))
				db.execute("DELETE FROM products WHERE business_id=?", (business_id,))
				db.execute("DELETE FROM inventory_custom_columns WHERE business_id=?", (business_id,))
				db.execute("DELETE FROM businesses WHERE id=?", (business_id,))
			if session.get("business_id") == business_id:
				next_business = db.execute("SELECT id FROM businesses ORDER BY id LIMIT 1").fetchone()
				if next_business:
					session["business_id"] = next_business["id"]
				else:
					session.pop("business_id", None)
			try:
				os.remove(os.path.join(app.instance_path, f"dashboard_{business_id}.csv"))
			except FileNotFoundError:
				# No imported report is the usual case; the delete still succeeded.
				flash("Location and its records were deleted.", "success")
			except OSError:
				flash(
					"Location and database records were deleted, but its imported report file could not be removed.",
					"error",
				)
			else:
				flash("Location and its records were deleted.", "success")
		except sqlite3.IntegrityError:
			flash("This location still has linked records and could not be deleted.", "error")
		return redirect(url_for("business"))

	return app
