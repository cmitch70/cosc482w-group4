"""Small, strict CSV/JSON/XLSX helpers for table imports and exports."""

import csv
import io
import json
import os
import zipfile
from xml.etree.ElementTree import ParseError

from openpyxl import Workbook, load_workbook
from openpyxl.utils.exceptions import InvalidFileException


MAX_UPLOAD_BYTES = 2_000_000
MAX_UPLOAD_ROWS = 5_000
FORMATS = {
    "csv": ("text/csv; charset=utf-8", ".csv"),
    "json": ("application/json; charset=utf-8", ".json"),
    "xlsx": (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".xlsx",
    ),
}


class DataTransferError(ValueError):
    """A user-correctable file or table-format error."""


def _normalise_cell(value):
    if value is None:
        return ""
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _validate_headers(actual, expected):
    if list(actual or ()) != list(expected):
        found = ", ".join(str(value) for value in (actual or ())) or "(none)"
        correct = ", ".join(expected)
        raise DataTransferError(
            f"Column names or order do not match. Found: {found}. "
            f"Correct format, in order: {correct}."
        )


def parse_upload(upload, expected_headers):
    """Parse an uploaded CSV, JSON, or XLSX file and validate ordered headers."""
    filename = os.path.basename(upload.filename or "")
    extension = os.path.splitext(filename)[1].lower()
    formats_by_extension = {details[1]: key for key, details in FORMATS.items()}
    format_name = formats_by_extension.get(extension)
    if format_name is None:
        raise DataTransferError("Choose a CSV, JSON, or Excel (.xlsx) file.")

    content = upload.stream.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise DataTransferError("Import files must be 2 MB or smaller.")
    if not content:
        raise DataTransferError("The import file is empty.")

    if format_name == "csv":
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise DataTransferError("CSV files must use UTF-8 encoding.") from None
        try:
            reader = csv.reader(io.StringIO(text, newline=""))
            actual = next(reader, None)
            _validate_headers(actual, expected_headers)
            rows = []
            for line_number, values in enumerate(reader, start=2):
                if not values or all(not value for value in values):
                    continue
                if len(values) != len(expected_headers):
                    raise DataTransferError(
                        f"Row {line_number} has {len(values)} values; "
                        f"expected {len(expected_headers)}."
                    )
                rows.append(dict(zip(expected_headers, values)))
                if len(rows) > MAX_UPLOAD_ROWS:
                    raise DataTransferError(
                        f"Imports can contain at most {MAX_UPLOAD_ROWS} rows."
                    )
            return rows
        except csv.Error:
            raise DataTransferError("The CSV file could not be read.") from None

    if format_name == "json":
        try:
            document = json.loads(content.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
            raise DataTransferError("The JSON file is not valid UTF-8 JSON.") from None
        if not isinstance(document, dict) or not isinstance(document.get("rows"), list):
            raise DataTransferError(
                "JSON must contain an object with ordered 'columns' and a 'rows' array."
            )
        _validate_headers(document.get("columns"), expected_headers)
        rows = document["rows"]
        for index, row in enumerate(rows, start=1):
            if not isinstance(row, dict):
                raise DataTransferError(f"JSON row {index} must be an object.")
            _validate_headers(row.keys(), expected_headers)
            rows[index - 1] = {
                key: _normalise_cell(row[key]) for key in expected_headers
            }
            if index > MAX_UPLOAD_ROWS:
                raise DataTransferError(f"Imports can contain at most {MAX_UPLOAD_ROWS} rows.")
        return rows

    try:
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        sheet = workbook.active
        if sheet is None:
            raise DataTransferError("The Excel workbook has no active worksheet.")
        iterator = sheet.iter_rows(values_only=True)
        actual = next(iterator, None)
        actual = [_normalise_cell(value) for value in actual] if actual else None
        _validate_headers(actual, expected_headers)
        rows = []
        for line_number, values in enumerate(iterator, start=2):
            values = list(values)
            if not values or all(value is None for value in values):
                continue
            if len(values) != len(expected_headers):
                raise DataTransferError(
                    f"Row {line_number} has {len(values)} values; "
                    f"expected {len(expected_headers)}."
                )
            rows.append({
                key: _normalise_cell(value)
                for key, value in zip(expected_headers, values)
            })
            if len(rows) > MAX_UPLOAD_ROWS:
                raise DataTransferError(f"Imports can contain at most {MAX_UPLOAD_ROWS} rows.")
        return rows
    except DataTransferError:
        raise
    except (
        InvalidFileException, zipfile.BadZipFile, ParseError,
        OSError, ValueError, IndexError,
    ):
        raise DataTransferError("The Excel file could not be read.") from None
    finally:
        if "workbook" in locals():
            workbook.close()


def export_table(filename, format_name, headers, rows):
    """Return filename and bytes for a CSV, JSON, or XLSX table."""
    if format_name not in FORMATS:
        raise DataTransferError("Choose CSV, JSON, or Excel (.xlsx).")
    mime_type, extension = FORMATS[format_name]
    output_name = f"{filename}{extension}"
    if format_name == "csv":
        stream = io.StringIO(newline="")
        writer = csv.writer(stream)
        writer.writerow(headers)
        writer.writerows(
            [_normalise_cell(row.get(column)) for column in headers]
            for row in rows
        )
        return output_name, mime_type, stream.getvalue().encode("utf-8")
    if format_name == "json":
        document = {
            "columns": list(headers),
            "rows": [
                {column: _normalise_cell(row.get(column)) for column in headers}
                for row in rows
            ],
        }
        return output_name, mime_type, json.dumps(
            document, ensure_ascii=False, indent=2
        ).encode("utf-8")

    workbook = Workbook()
    sheet = workbook.active
    sheet.append(list(headers))
    for row in rows:
        sheet.append([_normalise_cell(row.get(column)) for column in headers])
    stream = io.BytesIO()
    workbook.save(stream)
    workbook.close()
    return output_name, mime_type, stream.getvalue()
