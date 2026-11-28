"""Inventory page tests via Flask's test client (no server or browser)."""

import os
import re
import tempfile
import unittest

from app import create_app
from inventory.db import connect


class RoutesTestBase(unittest.TestCase):
    """Shared set-up and helpers; no tests of its own."""
    csrf_enabled = False

    def setUp(self):
        # File, not :memory:, so every request's connection sees the same data.
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = os.path.join(self.tmp.name, "test.db")
        # CSRF off for direct form posts; CsrfTests turns it back on.
        self.app = create_app({"TESTING": True, "DATABASE": self.db_path,
                               "WTF_CSRF_ENABLED": self.csrf_enabled})
        self.client = self.app.test_client()
        db = connect(self.db_path)
        with db:
            db.execute("INSERT INTO businesses (id, name, type) VALUES (1, 'Shop', 'retail')")
            db.execute("INSERT INTO businesses (id, name, type) VALUES (2, 'Salon', 'service')")
            db.execute("INSERT INTO businesses (id, name, type) VALUES (3, 'Other shop', 'retail')")
        db.close()

    def tearDown(self):
        self.tmp.cleanup()

    def act_as(self, business_id):
        with self.client.session_transaction() as session:
            session["business_id"] = business_id

    def create(self, sku="MUG-01", name="Mug", price="12.50"):
        return self.client.post("/inventory/products/new", data={
            "sku": sku, "name": name, "price": price, "cost": "4", "reorder_point": "3",
        })


class InventoryRoutesTests(RoutesTestBase):
    # --- gating -----------------------------------------------------------

    def test_retail_business_sees_module(self):
        self.assertEqual(self.client.get("/inventory/").status_code, 200)
        self.assertIn(b'href="/inventory/"', self.client.get("/").data)

    def test_service_business_gets_404_and_no_nav_link(self):
        self.act_as(2)
        self.assertEqual(self.client.get("/inventory/").status_code, 404)
        self.assertNotIn(b'href="/inventory/"', self.client.get("/").data)

    # --- create, adjust, history ------------------------------------------

    def test_create_then_receive_then_history(self):
        r = self.create()
        self.assertEqual(r.status_code, 302)  # redirect = success (Post/Redirect/Get)
        self.assertTrue(r.headers["Location"].endswith("/inventory/products/1/adjust"))

        r = self.client.post("/inventory/products/1/adjust",
                             data={"mode": "receive", "amount": "10"}, follow_redirects=True)
        self.assertIn(b"stock is now 10", r.data)

        r = self.client.post("/inventory/products/1/adjust",
                             data={"mode": "count", "amount": "7"}, follow_redirects=True)
        self.assertIn(b"stock is now 7", r.data)
        self.assertIn(b"+10", r.data)  # history shows both movements
        self.assertIn(b"-3", r.data)

        listing = self.client.get("/inventory/").data
        self.assertIn(b"$12.50", listing)
        
    def test_sku_is_uppercased(self):
        self.create(sku="mug-12")
        self.assertIn(b"MUG-12", self.client.get("/inventory/").data)

    def test_duplicate_sku_is_rejected(self):
        self.create()
        r = self.create(name="Another mug")
        self.assertEqual(r.status_code, 400)
        self.assertIn(b"already exists", r.data)

    def test_sku_is_saved_uppercase_and_case_insensitively_unique(self):
        self.create(sku="  mug-01 ")
        self.assertIn(b"<code>MUG-01</code>", self.client.get("/inventory/").data)
        r = self.create(sku="MUG-01", name="Another mug")   # same SKU, different case
        self.assertEqual(r.status_code, 400)
        self.assertIn(b"already exists", r.data)

    def test_bad_price_shows_error_and_keeps_input(self):
        r = self.create(price="12.345")
        self.assertEqual(r.status_code, 400)
        self.assertIn(b"at most 2 decimal places", r.data)
        self.assertIn(b'value="MUG-01"', r.data)  # what they typed is kept

    def test_overselling_is_refused(self):
        self.create()
        r = self.client.post("/inventory/products/1/adjust", data={"mode": "adjust", "amount": "-1"})
        self.assertEqual(r.status_code, 400)
        self.assertIn(b"not enough stock", r.data)

    def test_delete_button_only_for_unused_product(self):
        self.create()
        self.assertIn(b"Delete product", self.client.get("/inventory/products/1/edit").data)
        r = self.client.post("/inventory/products/1/delete", follow_redirects=True)
        self.assertIn(b"Deleted Mug", r.data)
        self.assertEqual(self.client.get("/inventory/products/1/edit").status_code, 404)

    def test_delete_refused_after_stock_movement(self):
        self.create()
        self.client.post("/inventory/products/1/adjust", data={"mode": "receive", "amount": "1"})
        self.assertNotIn(b"Delete product", self.client.get("/inventory/products/1/edit").data)
        r = self.client.post("/inventory/products/1/delete", follow_redirects=True)
        self.assertIn(b"can&#39;t be deleted", r.data)   # Jinja escapes ' as &#39;
        self.assertIn(b"MUG-01", self.client.get("/inventory/").data)

    def test_delete_needs_post_and_right_business(self):
        self.create()
        self.assertEqual(self.client.get("/inventory/products/1/delete").status_code, 405)
        self.act_as(3)
        self.assertEqual(self.client.post("/inventory/products/1/delete").status_code, 404)

    def test_edit_and_archive(self):
        self.create()
        r = self.client.post("/inventory/products/1/edit", data={
            "name": "Big mug", "price": "15", "cost": "5", "reorder_point": "2",
        }, follow_redirects=True)  # is_active checkbox left unticked -> archived
        self.assertNotIn(b"Big mug", r.data)
        self.assertIn(b"Big mug", self.client.get("/inventory/?archived=1").data)

    # --- isolation between businesses ---------------------------------------

    def test_other_business_cannot_see_or_change_product(self):
        self.create()
        self.act_as(3)
        self.assertNotIn(b"MUG-01", self.client.get("/inventory/").data)
        self.assertEqual(self.client.get("/inventory/products/1/history").status_code, 404)
        r = self.client.post("/inventory/products/1/adjust", data={"mode": "receive", "amount": "5"})
        self.assertEqual(r.status_code, 404)

    # --- dashboard card and summary API --------------------------------------

    def test_summary_api_reports_totals_and_low_stock(self):
        self.create()                                   # MUG-01, reorder at 3, cost $4
        self.create(sku="TEE-M", name="T-shirt")
        self.client.post("/inventory/products/1/adjust", data={"mode": "receive", "amount": "10"})
        self.client.post("/inventory/products/2/adjust", data={"mode": "receive", "amount": "2"})
        data = self.client.get("/inventory/api/summary").get_json()
        self.assertEqual(data["products"], 2)
        self.assertEqual(data["units"], 12)
        self.assertEqual(data["stock_value_cents"], 12 * 400)
        self.assertEqual(data["low_stock_count"], 1)
        self.assertEqual(data["low_stock"][0]["sku"], "TEE-M")

    def test_dashboard_shows_card_only_when_enabled(self):
        self.create()
        page = self.client.get("/").data
        # Checked by the card's own heading link, not by class="module-card":
        # other modules register dashboard cards now and share that class.
        self.assertIn(b">Inventory</a>", page)
        self.assertIn(b"1 low on stock", page)          # 0 in inventory <= reorder at 3
        self.act_as(2)                                  # the salon
        self.assertNotIn(b">Inventory</a>", self.client.get("/").data)
        self.assertEqual(self.client.get("/inventory/api/summary").status_code, 404)


class CsrfTests(RoutesTestBase):
    """Same set-up, but with CSRF protection switched ON."""
    csrf_enabled = True

    def test_post_without_token_is_rejected(self):
        r = self.client.post("/inventory/products/new", data={"sku": "X", "name": "X"})
        self.assertEqual(r.status_code, 400)
        self.assertIn(b"CSRF", r.data)

    def test_post_with_token_from_form_succeeds(self):
        page = self.client.get("/inventory/products/new").data.decode()
        token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
        r = self.client.post("/inventory/products/new",
                             data={"csrf_token": token, "sku": "X", "name": "X"})
        self.assertEqual(r.status_code, 302)


class EmptyDatabaseStartupTests(unittest.TestCase):
    def test_startup_creates_empty_tables_and_dashboard_loads(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp_dir:
            db_path = os.path.join(temp_dir, "empty.db")
            app = create_app({"TESTING": True, "DATABASE": db_path})
            db = connect(db_path)
            try:
                tables = db.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
                self.assertTrue(tables)
                for (table_name,) in tables:
                    count = db.execute(
                        f'SELECT COUNT(*) FROM "{table_name}"'
                    ).fetchone()[0]
                    self.assertEqual(count, 0, f"{table_name} should be empty")
            finally:
                db.close()

            self.assertEqual(app.test_client().get("/").status_code, 200)


if __name__ == "__main__":
    unittest.main()
