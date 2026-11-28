import io
import unittest

from data_transfer import DataTransferError, export_table, parse_upload
from werkzeug.datastructures import FileStorage


class TableTransferTests(unittest.TestCase):
    headers = ("sku", "name", "price")
    rows = [{"sku": "MUG-01", "name": "Mug, ceramic", "price": "12.50"}]

    def test_csv_json_and_excel_round_trip_in_order(self):
        for format_name in ("csv", "json", "xlsx"):
            with self.subTest(format=format_name):
                filename, _, content = export_table(
                    "products", format_name, self.headers, self.rows,
                )
                upload = FileStorage(
                    stream=io.BytesIO(content), filename=filename,
                )
                self.assertEqual(parse_upload(upload, self.headers), self.rows)

    def test_rejects_reordered_columns_with_expected_format(self):
        upload = FileStorage(
            stream=io.BytesIO(b"name,sku,price\nMug,MUG-01,12.50\n"),
            filename="products.csv",
        )
        with self.assertRaisesRegex(DataTransferError, "Correct format, in order: sku, name, price"):
            parse_upload(upload, self.headers)


if __name__ == "__main__":
    unittest.main()
