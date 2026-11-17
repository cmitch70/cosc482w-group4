"""Finances service unit tests. Run: python -m unittest discover -s tests -t ."""

import unittest

from finances.db import init_db as init_finances
from finances.service import (
    FinanceError, InsufficientStock, create_expense, delete_expense,
    finances_summary, list_expenses, list_sales, percent_change, record_sale,
    sale_lines, update_prices,
)
from inventory.db import connect, init_db as init_inventory


class FakeForm(dict):
    """Stands in for a Werkzeug MultiDict: .get plus .getlist."""

    def getlist(self, key):
        value = self.get(key, [])
        return value if isinstance(value, list) else [value]


class SaleTests(unittest.TestCase):
    def setUp(self):
        # Fresh in-memory database per test.
        self.db = connect(":memory:")
        init_inventory(self.db)
        init_finances(self.db)
        with self.db:
            self.db.execute("INSERT INTO businesses (id, name) VALUES (1, 'Shop A'), (2, 'Shop B')")
            self.db.execute(
                "INSERT INTO products (id, business_id, sku, name, price_cents, current_inventory) "
                "VALUES (10, 1, 'MUG-01', 'Mug', 500, 5)"
            )
            self.db.execute(
                "INSERT INTO products (id, business_id, sku, name, price_cents, current_inventory) "
                "VALUES (11, 1, 'PEN-01', 'Pen', 150, 20)"
            )

    def tearDown(self):
        self.db.close()

    def stock(self, product_id=10):
        return self.db.execute(
            "SELECT current_inventory FROM products WHERE id = ?", (product_id,)
        ).fetchone()[0]

    def count(self, table):
        return self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def form(self, **kwargs):
        base = {"line_product": [""], "line_name": [""], "line_qty": [""],
                "line_price": [""], "payment_method": "cash"}
        base.update(kwargs)
        return FakeForm(base)

    # -- recording ---------------------------------------------------------

    def test_sale_writes_receipt_lines_and_stock_movement(self):
        sale_id = record_sale(self.db, 1, self.form(
            line_product=["10"], line_name=[""], line_qty=["2"], line_price=[""]))
        sale = self.db.execute("SELECT * FROM sales WHERE id = ?", (sale_id,)).fetchone()
        self.assertEqual(sale["total_cents"], 1000)          # 2 x $5.00
        line = sale_lines(self.db, sale_id)[0]
        self.assertEqual((line["name"], line["quantity"], line["unit_price_cents"]),
                         ("Mug", 2, 500))
        self.assertEqual(self.stock(), 3)                     # 5 - 2
        move = self.db.execute("SELECT * FROM stock_movements").fetchone()
        self.assertEqual((move["delta"], move["reason"]), (-2, "sale"))

    def test_price_is_copied_not_looked_up(self):
        sale_id = record_sale(self.db, 1, self.form(
            line_product=["10"], line_qty=["1"]))
        with self.db:
            self.db.execute("UPDATE products SET price_cents = 900, name = 'Big Mug' WHERE id = 10")
        line = sale_lines(self.db, sale_id)[0]
        self.assertEqual(line["unit_price_cents"], 500)       # old receipt unchanged
        self.assertEqual(line["name"], "Mug")

    def test_several_lines_total_correctly(self):
        sale_id = record_sale(self.db, 1, self.form(
            line_product=["10", "11"], line_name=["", ""],
            line_qty=["2", "3"], line_price=["", ""]))
        sale = self.db.execute("SELECT * FROM sales WHERE id = ?", (sale_id,)).fetchone()
        self.assertEqual(sale["total_cents"], 1000 + 450)
        self.assertEqual((self.stock(10), self.stock(11)), (3, 17))

    def test_one_off_line_needs_no_product(self):
        sale_id = record_sale(self.db, 1, self.form(
            line_product=[""], line_name=["Gift wrapping"],
            line_qty=["1"], line_price=["2.50"]))
        line = sale_lines(self.db, sale_id)[0]
        self.assertIsNone(line["product_id"])
        self.assertEqual(line["line_total_cents"], 250)
        self.assertEqual(self.count("stock_movements"), 0)    # nothing left the shelf

    def test_price_override_is_used(self):
        sale_id = record_sale(self.db, 1, self.form(
            line_product=["10"], line_qty=["1"], line_price=["3.00"]))
        self.assertEqual(sale_lines(self.db, sale_id)[0]["unit_price_cents"], 300)

    def test_blank_rows_are_ignored(self):
        sale_id = record_sale(self.db, 1, self.form(
            line_product=["10", "", ""], line_name=["", "", ""],
            line_qty=["1", "", ""], line_price=["", "", ""]))
        self.assertEqual(len(sale_lines(self.db, sale_id)), 1)

    # -- refusals ----------------------------------------------------------

    def test_overselling_rolls_back_the_whole_sale(self):
        with self.assertRaises(InsufficientStock):
            record_sale(self.db, 1, self.form(line_product=["10"], line_qty=["6"]))
        self.assertEqual(self.stock(), 5)
        self.assertEqual(self.count("sales"), 0)              # no half-written receipt
        self.assertEqual(self.count("sale_items"), 0)
        self.assertEqual(self.count("stock_movements"), 0)

    def test_second_line_failing_rolls_back_the_first(self):
        with self.assertRaises(InsufficientStock):
            record_sale(self.db, 1, self.form(
                line_product=["11", "10"], line_name=["", ""],
                line_qty=["1", "99"], line_price=["", ""]))
        self.assertEqual((self.stock(10), self.stock(11)), (5, 20))
        self.assertEqual(self.count("sales"), 0)

    def test_empty_sale_is_refused(self):
        with self.assertRaises(FinanceError):
            record_sale(self.db, 1, self.form())

    def test_zero_quantity_is_refused(self):
        with self.assertRaises(FinanceError):
            record_sale(self.db, 1, self.form(line_product=["10"], line_qty=["0"]))

    def test_one_off_line_without_price_or_name_is_refused(self):
        with self.assertRaises(FinanceError):
            record_sale(self.db, 1, self.form(line_name=["Thing"], line_qty=["1"]))

    def test_other_business_product_is_refused(self):
        with self.assertRaises(FinanceError):
            record_sale(self.db, 2, self.form(line_product=["10"], line_qty=["1"]))
        self.assertEqual(self.stock(), 5)

    def test_bad_payment_method_is_refused(self):
        with self.assertRaises(FinanceError):
            record_sale(self.db, 1, self.form(
                line_product=["10"], line_qty=["1"], payment_method="bitcoin"))

    def test_sales_are_scoped_to_their_business(self):
        record_sale(self.db, 1, self.form(line_product=["10"], line_qty=["1"]))
        self.assertEqual(len(list_sales(self.db, 1)), 1)
        self.assertEqual(len(list_sales(self.db, 2)), 0)


class ExpenseTests(unittest.TestCase):
    def setUp(self):
        self.db = connect(":memory:")
        init_inventory(self.db)
        init_finances(self.db)
        with self.db:
            self.db.execute("INSERT INTO businesses (id, name) VALUES (1, 'Shop A'), (2, 'Shop B')")

    def tearDown(self):
        self.db.close()

    def test_expense_is_stored_in_cents(self):
        create_expense(self.db, 1, FakeForm({"category": "Rent", "amount": "450.75"}))
        row = list_expenses(self.db, 1)[0]
        self.assertEqual((row["category"], row["amount_cents"]), ("Rent", 45075))

    def test_expense_needs_a_category(self):
        with self.assertRaises(FinanceError):
            create_expense(self.db, 1, FakeForm({"category": "  ", "amount": "5"}))

    def test_expense_rejects_zero_and_bad_amounts(self):
        with self.assertRaises(FinanceError):
            create_expense(self.db, 1, FakeForm({"category": "Rent", "amount": "0"}))
        with self.assertRaises(FinanceError):
            create_expense(self.db, 1, FakeForm({"category": "Rent", "amount": "-5"}))
        with self.assertRaises(FinanceError):
            create_expense(self.db, 1, FakeForm({"category": "Rent", "amount": "1.234"}))

    def test_expense_delete_respects_business(self):
        create_expense(self.db, 1, FakeForm({"category": "Rent", "amount": "10"}))
        expense_id = list_expenses(self.db, 1)[0]["id"]
        with self.assertRaises(FinanceError):
            delete_expense(self.db, 2, expense_id)
        self.assertEqual(len(list_expenses(self.db, 1)), 1)
        self.assertEqual(delete_expense(self.db, 1, expense_id), "Rent")
        self.assertEqual(len(list_expenses(self.db, 1)), 0)


class PricingAndSummaryTests(unittest.TestCase):
    def setUp(self):
        self.db = connect(":memory:")
        init_inventory(self.db)
        init_finances(self.db)
        with self.db:
            self.db.execute("INSERT INTO businesses (id, name) VALUES (1, 'Shop A'), (2, 'Shop B')")
            self.db.execute(
                "INSERT INTO products (id, business_id, sku, name, price_cents, cost_cents, current_inventory) "
                "VALUES (10, 1, 'MUG-01', 'Mug', 500, 200, 50)"
            )

    def tearDown(self):
        self.db.close()

    def test_update_prices_only_counts_real_changes(self):
        form = FakeForm({"product_id": ["10"], "price": ["5.00"]})
        self.assertEqual(update_prices(self.db, 1, form), 0)
        form = FakeForm({"product_id": ["10"], "price": ["7.25"]})
        self.assertEqual(update_prices(self.db, 1, form), 1)
        price = self.db.execute("SELECT price_cents FROM products WHERE id = 10").fetchone()[0]
        self.assertEqual(price, 725)

    def test_update_prices_respects_business(self):
        with self.assertRaises(FinanceError):
            update_prices(self.db, 2, FakeForm({"product_id": ["10"], "price": ["9.99"]}))

    def test_percent_change(self):
        self.assertEqual(percent_change(150, 100), 50.0)
        self.assertEqual(percent_change(50, 100), -50.0)
        self.assertIsNone(percent_change(100, 0))          # nothing to compare against

    def test_summary_adds_up_sales_and_expenses(self):
        form = FakeForm({"line_product": ["10"], "line_name": [""],
                         "line_qty": ["2"], "line_price": [""], "payment_method": "cash"})
        record_sale(self.db, 1, form)
        create_expense(self.db, 1, FakeForm({"category": "Rent", "amount": "4.00"}))
        summary = finances_summary(self.db, 1)
        self.assertEqual(summary["sales_this_month_cents"], 1000)
        self.assertEqual(summary["expenses_this_month_cents"], 400)
        self.assertEqual(summary["profit_this_month_cents"], 600)
        self.assertEqual(summary["sale_count_this_month"], 1)
        self.assertEqual(summary["top_items"][0]["name"], "Mug")
        self.assertEqual(summary["top_items"][0]["units"], 2)

    def test_summary_is_empty_for_a_business_with_nothing(self):
        summary = finances_summary(self.db, 2)
        self.assertEqual(summary["sales_this_month_cents"], 0)
        self.assertEqual(summary["profit_this_month_cents"], 0)
        self.assertIsNone(summary["sales_change_percent"])
        self.assertEqual(summary["top_items"], [])


if __name__ == "__main__":
    unittest.main()
