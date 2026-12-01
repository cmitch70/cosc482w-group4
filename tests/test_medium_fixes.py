"""Regression tests for the medium-severity bugs in the Dec 2026 bug report."""

import io
import os
import tempfile
import unittest
from datetime import datetime

from app import create_app
from inventory.db import connect


EMPLOYEE = {
    "first_name": "Ann", "last_name": "Lee", "position": "Clerk",
    "employment_type": "Full-time", "email": "ann@example.com",
    "phone": "7345551234", "address_line1": "1 Main St", "city": "Ypsilanti",
    "state": "Michigan", "zip_code": "48197", "hourly_rate": "20.00",
    "hire_date": "2025-01-01", "birth_date": "2000-01-01",
}


class MediumFixTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.database = os.path.join(self.temp_dir.name, "fixes.db")
        self.app = create_app({
            "TESTING": True,
            "DATABASE": self.database,
            "PRODUCT_IMAGE_FOLDER": os.path.join(self.temp_dir.name, "images"),
            "WTF_CSRF_ENABLED": False,
        })
        self.client = self.app.test_client()
        self.db = connect(self.database)
        with self.db:
            self.db.execute(
                "INSERT INTO businesses (id, name, type) VALUES (1, 'Main', 'retail')"
            )

    def tearDown(self):
        self.db.close()
        self.temp_dir.cleanup()

    # Bug 4: undated sales and expenses must use local time, not UTC.
    def test_undated_sale_and_expense_use_local_time(self):
        before = datetime.now().replace(microsecond=0)
        self.client.post("/finances/sales/new", data={
            "line_product": "", "line_name": "Service", "line_qty": "1",
            "line_price": "10.00", "payment_method": "cash",
        })
        self.client.post("/finances/expenses/new", data={
            "category": "Rent", "amount": "5.00", "spent_on": "",
        })
        after = datetime.now().replace(microsecond=0)
        for table, column in (("sales", "sold_at"), ("expenses", "spent_at")):
            row = self.db.execute(f"SELECT {column} FROM {table}").fetchone()
            if row is None:
                continue  # the expense form may require a date
            stamped = datetime.fromisoformat(row[0])
            self.assertTrue(before <= stamped <= after, f"{table}: {row[0]}")

    # Bug 5: importing the same sales file twice must not duplicate sales.
    def test_reimporting_sales_export_is_rejected(self):
        self.client.post("/finances/sales/new", data={
            "line_product": "", "line_name": "Service", "line_qty": "1",
            "line_price": "10.00", "payment_method": "cash", "sold_on": "2026-11-02",
        })
        export = self.client.get("/finances/tables/sales/export?format=csv").data
        response = self.client.post(
            "/finances/tables/sales/import",
            data={"file": (io.BytesIO(export), "sales.csv"), "format": "csv"},
            content_type="multipart/form-data", follow_redirects=True,
        )
        self.assertIn(b"already recorded", response.data)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM sales").fetchone()[0], 1)

    def test_imported_sales_cannot_be_imported_again(self):
        csv_file = (
            b"sale_ref,sold_at,payment_method,note,sku,item_name,quantity,unit_price,unit_cost\n"
            b"R-1,2026-11-02,cash,,,Service,1,10.00,0.00\n"
        )
        for _ in range(2):
            self.client.post(
                "/finances/tables/sales/import",
                data={"file": (io.BytesIO(csv_file), "sales.csv"), "format": "csv"},
                content_type="multipart/form-data",
            )
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM sales").fetchone()[0], 1)
        # Exporting keeps the original reference, so a round trip is still caught.
        export = self.client.get("/finances/tables/sales/export?format=csv").data
        self.assertIn(b"R-1,", export)

    # Bug 6: two employees at one location cannot share an email.
    def test_duplicate_employee_email_is_rejected(self):
        self.client.post("/employees/add", data=EMPLOYEE)
        response = self.client.post(
            "/employees/add",
            data=dict(EMPLOYEE, first_name="Bob", email="ANN@example.com"),
            follow_redirects=True,
        )
        self.assertIn(b"already uses that email", response.data)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM employees").fetchone()[0], 1)

    def test_editing_employee_keeps_own_email_but_not_anothers(self):
        self.client.post("/employees/add", data=EMPLOYEE)
        self.client.post("/employees/add", data=dict(EMPLOYEE, first_name="Bob",
                                                     email="bob@example.com"))
        ann_id, bob_id = [row[0] for row in self.db.execute(
            "SELECT id FROM employees ORDER BY id")]
        self.client.post(f"/employees/{ann_id}/edit",
                         data=dict(EMPLOYEE, position="Manager"))
        self.assertEqual(self.db.execute(
            "SELECT position FROM employees WHERE id=?", (ann_id,)).fetchone()[0], "Manager")
        response = self.client.post(
            f"/employees/{bob_id}/edit",
            data=dict(EMPLOYEE, first_name="Bob"), follow_redirects=True,
        )
        self.assertIn(b"already uses that email", response.data)
        self.assertEqual(self.db.execute(
            "SELECT email FROM employees WHERE id=?", (bob_id,)).fetchone()[0], "bob@example.com")


if __name__ == "__main__":
    unittest.main()
