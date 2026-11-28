# VentureSuite

A Flask application for a manager to review and maintain multiple business
locations. It uses the Spark Admin Bootstrap assets included in `spark-ui/`.

## Run locally

Install Python 3.9 or newer, then:

```powershell
pip install -r requirements.txt
flask --app app run
```

To add repeatable sample products, sales, and expenses from January through
June 2026 to each existing location, run:

```powershell
python scripts/seed_demo_data.py
```

The seed command skips records it has already added.

Run the automated tests with:

```powershell
python -m unittest discover -s tests -t .
```

## Locations and data

The app uses one SQLite database. A location is a row in `businesses`, and
location-owned records carry that row's `business_id`. Inventory, sales,
expenses, employees, attendance, leave, and custom inventory fields are
filtered by the selected location. This provides location separation using the
existing SQLite architecture; locations are not separate SQL schemas.

Use **Business Profile** to create, edit, switch between, or remove locations.
Removing a location permanently removes its associated records after the
confirmation step.

## Features

- **Dashboard:** inventory and finance summaries plus charts based on the
  selected location's recorded stock, sales, and expenses. The dark-green
  analysis card runs an AI summary using inventory, finance, and employee
  aggregates for the selected location.
- **Inventory:** search, product edit/archive, confirmed deletion of unused
  products, custom columns, and CSV import/export. Imports must use the exact
  header names and order provided by the export; an import is atomic and
  limited to 500 rows.
- **Finances:** dated sales with inventory-linked items, dated expenses,
  monthly sales/expense/net summaries, and edit/delete actions. Deleting a sale
  returns stocked items and preserves stock movement history.
- **Employees:** contact, employment, legal-reference, and onboarding records,
  plus compensation/benefit notes, attendance, time off, and remote schedules.
  Tax fields are notes only; do not enter Social Security numbers or bank
  account details.

This project does not record manager activity logs. Configure a strong
`SECRET_KEY` before deployment. The app currently has no user authentication,
so keep it on a trusted local network until access control is added.

## Optional Gemini analysis

To enable dashboard analysis locally:

1. Copy `config/.env.example` to `config/.env`.
2. Replace the placeholder with your key on the `GEMINI_API_KEY` line.
3. Restart Flask, then use **Business analysis** on the dashboard.

The `config/.env` file is ignored by Git. Never commit or share it. You can
also set `GEMINI_API_KEY` in the local process environment instead. Analysis
sends the selected business name, inventory details, financial summaries, and
employee aggregates to Gemini; individual employee records and uploaded report
files are not included.
