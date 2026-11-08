"""Inventory service unit tests. Run: python -m unittest discover -s tests -t ."""

import unittest

from inventory.db import connect, init_db
from inventory.service import (
    InsufficientStock, InventoryError, ProductNotFound, apply_movement, count_stock, delete_product,
)


class ApplyMovementTests(unittest.TestCase):
    def setUp(self):
        # Fresh in-memory database per test.
        self.db = connect(":memory:")
        init_db(self.db)
        with self.db:
            self.db.execute("INSERT INTO businesses (id, name) VALUES (1, 'Shop A'), (2, 'Shop B')")
            self.db.execute(
                "INSERT INTO products (id, business_id, sku, name, current_inventory) "
                "VALUES (10, 1, 'MUG-01', 'Mug', 5)"
            )
            self.db.execute(
                "INSERT INTO channels (id, business_id, kind, display_name) "
                "VALUES (100, 1, 'fake', 'Test store')"
            )
            self.db.execute("INSERT INTO channel_listings (channel_id, product_id) VALUES (100, 10)")

    def tearDown(self):
        self.db.close()

    def current_inventory(self):
        return self.db.execute("SELECT current_inventory FROM products WHERE id = 10").fetchone()[0]

    def count(self, table):
        return self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def test_writes_stock_ledger_and_outbox_together(self):
        qty = apply_movement(self.db, 1, 10, 3, "receive", "ui", user_id=7)
        self.assertEqual(qty, 8)
        self.assertEqual(self.current_inventory(), 8)
        move = self.db.execute("SELECT * FROM stock_movements").fetchone()
        self.assertEqual((move["delta"], move["reason"], move["user_id"]), (3, "receive", 7))
        outbox = self.db.execute("SELECT * FROM sync_outbox").fetchone()
        self.assertEqual((outbox["channel_id"], outbox["target_qty"]), (100, 8))

    def test_outbox_collapses_to_newest_target(self):
        apply_movement(self.db, 1, 10, 3, "receive", "ui")
        apply_movement(self.db, 1, 10, -2, "sale", "pos")
        rows = self.db.execute("SELECT target_qty FROM sync_outbox").fetchall()
        self.assertEqual([r[0] for r in rows], [6])  # one row, the latest qty
        self.assertEqual(self.count("stock_movements"), 2)  # ledger keeps both

    def test_overselling_rolls_back_everything(self):
        with self.assertRaises(InsufficientStock):
            apply_movement(self.db, 1, 10, -6, "sale", "pos")
        self.assertEqual(self.current_inventory(), 5)
        self.assertEqual(self.count("stock_movements"), 0)
        self.assertEqual(self.count("sync_outbox"), 0)

    def test_other_business_cannot_touch_product(self):
        with self.assertRaises(ProductNotFound):
            apply_movement(self.db, 2, 10, 1, "adjust", "ui")
        self.assertEqual(self.current_inventory(), 5)

    def test_disabled_channel_gets_no_outbox_row(self):
        with self.db:
            self.db.execute("UPDATE channels SET is_enabled = 0")
        apply_movement(self.db, 1, 10, 1, "adjust", "ui")
        self.assertEqual(self.count("sync_outbox"), 0)

    def test_rejects_bad_input(self):
        with self.assertRaises(ValueError):
            apply_movement(self.db, 1, 10, 0, "adjust", "ui")
        with self.assertRaises(ValueError):
            apply_movement(self.db, 1, 10, 1, "stolen", "ui")

    def test_count_records_the_difference(self):
        qty = count_stock(self.db, 1, 10, 2, user_id=7)
        self.assertEqual(qty, 2)
        move = self.db.execute("SELECT delta, reason FROM stock_movements").fetchone()
        self.assertEqual((move["delta"], move["reason"]), (-3, "count"))   # 5 -> 2

    def test_matching_count_changes_nothing(self):
        self.assertIsNone(count_stock(self.db, 1, 10, 5))
        self.assertEqual(self.count("stock_movements"), 0)
        self.assertFalse(self.db.in_transaction)   # the transaction was closed

    def test_count_respects_business(self):
        with self.assertRaises(ProductNotFound):
            count_stock(self.db, 2, 10, 1)

    def test_delete_unused_product_removes_it_and_its_listing(self):
        self.assertEqual(delete_product(self.db, 1, 10), "Mug")
        self.assertEqual(self.count("products"), 0)
        self.assertEqual(self.count("channel_listings"), 0)

    def test_delete_refused_once_product_has_history(self):
        apply_movement(self.db, 1, 10, 1, "receive", "ui")
        with self.assertRaises(InventoryError):
            delete_product(self.db, 1, 10)
        self.assertEqual(self.count("products"), 1)          # rolled back, still there
        self.assertFalse(self.db.in_transaction)

    def test_delete_respects_business(self):
        with self.assertRaises(ProductNotFound):
            delete_product(self.db, 2, 10)
        self.assertEqual(self.count("products"), 1)


class MigrationTests(unittest.TestCase):
    def test_old_on_hand_column_is_renamed_and_keeps_its_data(self):
        db = connect(":memory:")
        self.addCleanup(db.close)
        # A products table as older versions of models.sql created it.
        db.execute("CREATE TABLE products (id INTEGER PRIMARY KEY, "
                   "on_hand INTEGER NOT NULL DEFAULT 0 CHECK (on_hand >= 0))")
        db.execute("INSERT INTO products (id, on_hand) VALUES (1, 7)")
        db.commit()

        init_db(db)
        init_db(db)  # running it again must be harmless

        row = db.execute("SELECT current_inventory FROM products WHERE id = 1").fetchone()
        self.assertEqual(row[0], 7)


if __name__ == "__main__":
    unittest.main()
