"""Regression tests for bugs #2, #3 and #8-#10 in the Dec 2026 bug report."""

import os
import tempfile
import unittest
from datetime import date, timedelta

from app import create_app
from finances.service import finances_summary, wage_costs_by_month
from inventory.db import connect


EMPLOYEE = {
    "first_name": "Ann", "last_name": "Lee", "position": "Clerk",
    "employment_type": "Full-time", "email": "ann@example.com",
    "phone": "7345551234", "address_line1": "1 Main St", "city": "Ypsilanti",
    "state": "Michigan", "zip_code": "48197", "hourly_rate": "20.00",
    "hire_date": "2025-01-01", "birth_date": "2000-01-01",
}


class RemainingFixTests(unittest.TestCase):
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

    def _product(self, stock=10):
        self.client.post("/inventory/products/new", data={
            "sku": "MUG", "name": "Mug", "price": "5.00", "cost": "2.00",
            "reorder_point": "0",
        })
        if stock:
            self.client.post("/inventory/products/1/adjust",
                             data={"mode": "receive", "amount": str(stock)})

    # Bug 2: huge numbers get a form message, never a 500.
    def test_huge_numbers_are_rejected_not_crashing(self):
        self._product()
        requests = [
            ("/inventory/products/new", {"sku": "B1", "name": "X",
                                         "price": "99999999999999999", "cost": "0"}),
            ("/inventory/products/new", {"sku": "B2", "name": "X", "price": "1",
                                         "cost": "0", "reorder_point": "99999999999999999999"}),
            ("/inventory/products/1/adjust", {"mode": "receive",
                                              "amount": "99999999999999999999"}),
            ("/finances/sales/new", {"line_product": "1", "line_name": "",
                                     "line_qty": "99999999999999999999", "line_price": "",
                                     "payment_method": "cash"}),
            ("/finances/expenses/new", {"category": "Rent", "amount": "1e20",
                                        "spent_on": "2026-11-01"}),
            ("/finances/pricing", {"product_id": "1", "price": "99999999999999999"}),
        ]
        for url, data in requests:
            with self.subTest(url=url, data=data):
                response = self.client.post(url, data=data)
                self.assertLess(response.status_code, 500)

    # Bug 3: stock bought and then sold is only counted once in profit.
    def test_stock_purchase_is_not_counted_twice_in_profit(self):
        self._product(stock=10)
        today = self.db.execute("SELECT date('now', 'localtime')").fetchone()[0]
        self.client.post("/finances/expenses/new", data={
            "category": "Stock purchase", "amount": "20.00", "spent_on": today,
        })
        self.client.post("/finances/sales/new", data={
            "line_product": "1", "line_name": "", "line_qty": "10", "line_price": "",
            "payment_method": "cash",
        })
        summary = finances_summary(self.db, 1)
        # $50 sales - $20 cost of goods = $30; the $20 stock purchase isn't taken off again.
        self.assertEqual(summary["profit_this_month_cents"], 3000)
        self.assertEqual(summary["monthly_trend"][-1]["net_cents"], 3000)

    # Bug 8: deleting a location shows a confirmation.
    def test_deleting_location_confirms(self):
        with self.db:
            self.db.execute("INSERT INTO businesses (id, name, type) VALUES (2, 'Second', 'retail')")
        response = self.client.post("/business/locations/2/delete", follow_redirects=True)
        self.assertIn(b"Location and its records were deleted.", response.data)

    # Bug 9: archived products can't be sold.
    def test_archived_product_cannot_be_sold(self):
        self._product(stock=5)
        self.client.post("/inventory/products/1/edit", data={
            "name": "Mug", "price": "5.00", "cost": "2.00", "reorder_point": "0",
        })  # no is_active field = archived
        response = self.client.post("/finances/sales/new", data={
            "line_product": "1", "line_name": "", "line_qty": "1", "line_price": "",
            "payment_method": "cash",
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.db.execute(
            "SELECT current_inventory FROM products WHERE id=1").fetchone()[0], 5)

    # Bug 10: attendance dates are checked and overnight shifts work.
    def _time(self, **overrides):
        data = {"employee_id": "1", "work_date": "2026-11-02", "clock_in": "09:00",
                "clock_out": "17:00", "overtime_minutes": "0"}
        data.update(overrides)
        return self.client.post("/employees/time/add", data=data, follow_redirects=True)

    def test_attendance_dates_must_fit_employment(self):
        self.client.post("/employees/add", data=EMPLOYEE)
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        self.assertIn(b"cannot be in the future", self._time(work_date=tomorrow).data)
        self.assertIn(b"before the employee", self._time(work_date="2024-12-31").data)
        self.assertEqual(self.db.execute(
            "SELECT COUNT(*) FROM employee_time_entries").fetchone()[0], 0)

    def test_overnight_shift_is_recorded_and_paid(self):
        self.client.post("/employees/add", data=EMPLOYEE)
        self._time(clock_in="22:00", clock_out="06:00")
        wages = wage_costs_by_month(self.db, 1)["2026-11"]
        self.assertEqual(wages["hours_worked"], 8.0)
        self.assertEqual(wages["amount_cents"], 16000)


if __name__ == "__main__":
    unittest.main()
