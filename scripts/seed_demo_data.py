"""Add repeatable 2026 sales, expenses, and products to each location."""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import create_app
from finances.service import create_expense, record_sale
from inventory.db import connect
from inventory.service import apply_movement, count_stock


class SaleForm(dict):
    def getlist(self, key):
        value = self.get(key, [])
        return value if isinstance(value, list) else [value]


PRODUCTS = (
    ("SEASONAL-COFFEE", "Seasonal Coffee Blend", 1850, 820, 8),
    ("REUSABLE-CUP", "Reusable Travel Cup", 1450, 540, 6),
    ("BAKERY-BOX", "Assorted Bakery Box", 2200, 1050, 5),
    ("GIFT-CARD-25", "$25 Gift Card", 2500, 0, 4),
)
MONTHS = (
    ("2026-01-18", "January"),
    ("2026-02-15", "February"),
    ("2026-03-15", "March"),
    ("2026-04-19", "April"),
    ("2026-05-17", "May"),
    ("2026-06-21", "June"),
)
ADDITIONAL_SALES = (
    ("2026-06-07", "June"),
    ("2026-07-19", "July"),
    ("2026-08-16", "August"),
    ("2026-09-20", "September"),
    ("2026-10-18", "October"),
)
EXPENSES = (
    ("Utilities", "145.20"),
    ("Supplies", "86.40"),
    ("Marketing", "125.00"),
    ("Stock purchase", "310.75"),
    ("Transport", "42.50"),
    ("Equipment", "79.99"),
)


def main():
    app = create_app()
    with app.app_context():
        db = connect(app.config["DATABASE"])
        try:
            businesses = db.execute(
                "SELECT id, name FROM businesses ORDER BY id"
            ).fetchall()
            if not businesses:
                raise RuntimeError("Create at least one business location before seeding.")

            for business in businesses:
                business_id = business["id"]
                prefix = "DT" if business_id == businesses[0]["id"] else f"L{business_id}"
                product_ids = []
                with db:
                    for index, (suffix, name, price, cost, reorder) in enumerate(PRODUCTS, 1):
                        sku = f"DEMO26-{prefix}-{index:02d}"
                        product = db.execute(
                            "SELECT id FROM products WHERE business_id=? AND sku=?",
                            (business_id, sku),
                        ).fetchone()
                        if product is None:
                            product_id = db.execute(
                                "INSERT INTO products "
                                "(business_id, sku, name, price_cents, cost_cents, reorder_point) "
                                "VALUES (?, ?, ?, ?, ?, ?)",
                                (business_id, sku, f"{name} ({business['name']})",
                                 price, cost, reorder),
                            ).lastrowid
                            apply_movement(
                                db, business_id, product_id, 32, "import",
                                "demo-seed-2026", None,
                            )
                        else:
                            product_id = product["id"]
                        product_ids.append(product_id)

                for month_index, (sold_on, month_name) in enumerate(MONTHS):
                    sale_note = f"Sample data: {month_name} 2026"
                    if db.execute(
                        "SELECT 1 FROM sales WHERE business_id=? AND note=?",
                        (business_id, sale_note),
                    ).fetchone() is None:
                        first = (month_index + business_id) % len(product_ids)
                        second = (first + 1) % len(product_ids)
                        record_sale(
                            db, business_id,
                            SaleForm({
                                "sold_on": sold_on,
                                "payment_method": ("cash", "card", "transfer")[month_index % 3],
                                "note": sale_note,
                                "line_product": [str(product_ids[first]), str(product_ids[second])],
                                "line_name": ["", ""],
                                "line_qty": ["2", "1"],
                                "line_price": ["", ""],
                            }),
                        )

                    expense_note = f"Sample data: {month_name} 2026"
                    if db.execute(
                        "SELECT 1 FROM expenses WHERE business_id=? AND note=?",
                        (business_id, expense_note),
                    ).fetchone() is None:
                        create_expense(
                            db, business_id,
                            {
                                "spent_on": sold_on,
                                "category": EXPENSES[month_index][0],
                                "amount": EXPENSES[month_index][1],
                                "note": expense_note,
                            },
                        )
                for month_index, (sold_on, month_name) in enumerate(ADDITIONAL_SALES):
                    sale_note = f"Sample data: Additional sale: {month_name} 2026"
                    if db.execute(
                        "SELECT 1 FROM sales WHERE business_id=? AND note=?",
                        (business_id, sale_note),
                    ).fetchone() is None:
                        first = 2 + month_index % 2
                        second = 3 - month_index % 2
                        record_sale(
                            db, business_id,
                            SaleForm({
                                "sold_on": sold_on,
                                "payment_method": ("card", "cash", "transfer")[month_index % 3],
                                "note": sale_note,
                                "line_product": [str(product_ids[first]), str(product_ids[second])],
                                "line_name": ["", ""],
                                "line_qty": ["1", "2"],
                                "line_price": ["", ""],
                            }),
                        )
                alert_seeded = db.execute(
                    "SELECT 1 FROM stock_movements m JOIN products p ON p.id=m.product_id "
                    "WHERE p.business_id=? AND m.source='demo-seed-alerts-2026' LIMIT 1",
                    (business_id,),
                ).fetchone()
                if alert_seeded is None:
                    for product_index, quantity in ((0, PRODUCTS[0][4]), (1, 0)):
                        count_stock(
                            db, business_id, product_ids[product_index], quantity,
                            source="demo-seed-alerts-2026",
                        )
            print(f"Seeded 2026 sample history through October for {len(businesses)} location(s).")
        finally:
            db.close()


if __name__ == "__main__":
    main()
