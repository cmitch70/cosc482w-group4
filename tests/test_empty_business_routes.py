import os
import tempfile
import unittest

from app import create_app
from inventory.db import connect


class EmptyBusinessRoutesTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        database = os.path.join(self.temp_dir.name, "empty.db")
        self.app = create_app({
            "TESTING": True,
            "DATABASE": database,
            "WTF_CSRF_ENABLED": False,
        })
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_module_pages_explain_missing_business(self):
        for path, module_name in (
            ("/finances/", "Finances"),
            ("/employees/", "Employees"),
        ):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn(b"No business profile is configured", response.data)
                self.assertIn(module_name.encode(), response.data)

    def test_module_writes_are_blocked_without_business(self):
        responses = (
            self.client.post("/finances/expenses/new", data={"amount": "5"}),
            self.client.post("/employees/add", data={"first_name": "Test"}),
        )
        for response in responses:
            self.assertEqual(response.status_code, 200)
            self.assertIn(b"No business profile is configured", response.data)

    def test_module_writes_do_not_add_database_rows_without_business(self):
        database = self.app.config["DATABASE"]
        db = connect(database)
        try:
            tables = db.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
            for (table,) in tables:
                count = db.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
                self.assertEqual(count, 0, f"{table} should remain empty")
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
