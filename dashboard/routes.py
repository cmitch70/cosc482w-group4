
from datetime import date

from flask import (
    Response, current_app, flash, g,
    redirect, render_template, request, url_for
)

from . import dashboard_bp, service
from inventory.db import get_db
from finances import service as finance_service


def show_dashboard(ai_summary=None):
    inventory = service.inventory_data()

    employee_stats = {"total": 0, "current": 0, "former": 0}
    db = get_db()

    employee_table_exists = db.execute(
        "SELECT 1 FROM sqlite_master "
        "WHERE type='table' AND name='employees'"
    ).fetchone()

    if employee_table_exists and g.business is not None:
        counts = db.execute(
            "SELECT COUNT(*) AS total, "
            "COALESCE(SUM(CASE WHEN active = 1 THEN 1 ELSE 0 END), 0) AS current, "
            "COALESCE(SUM(CASE WHEN active = 0 THEN 1 ELSE 0 END), 0) AS former "
            "FROM employees WHERE business_id = ?",
            (g.business["id"],),
        ).fetchone()

        employee_stats = dict(counts)

    return render_template(
        "index.html",
        inventory_stats=inventory["summary"] if inventory else None,
        employee_stats=employee_stats,
        finance_stats=(
            finance_service.finances_summary(db, g.business["id"])
            if g.business is not None else None
        ),
        business_name=g.business["name"] if g.business is not None else None,
        dashboard_period=date.today().strftime("%B %Y"),
        ai_summary=ai_summary,
    )


def homepage():
    return show_dashboard()


@dashboard_bp.post("/import")
def import_csv():
    upload = request.files.get("csv_file")

    if not upload or not upload.filename or not upload.filename.lower().endswith(".csv"):
        flash("Choose a CSV file.", "error")
        return redirect(url_for("homepage"))

    raw = upload.read(service.MAX_CSV_BYTES + 1)

    if len(raw) > service.MAX_CSV_BYTES:
        flash("CSV must be smaller than 250 KB.", "error")
        return redirect(url_for("homepage"))

    try:
        report = service.save_report(raw)
        flash(
            f"Imported {report['count']} report rows. Inventory was not changed.",
            "success"
        )
    except ValueError as error:
        flash(str(error), "error")

    return redirect(url_for("homepage"))


@dashboard_bp.get("/export-report")
def export_report():
    data = service.business_report_csv()

    return Response(
        data,
        mimetype="text/csv",
        headers={
            "Content-Disposition": "attachment; filename=business-report.csv"
        }
    )


@dashboard_bp.post("/analyze")
def analyze():
    try:
        answer = service.analyze()

    except ValueError as error:
        flash(str(error), "error")
        return redirect(url_for("homepage"))

    except Exception:
        current_app.logger.exception("Gemini analysis failed")
        flash(
            "Gemini analysis failed. Check the terminal for details.",
            "error"
        )
        return redirect(url_for("homepage"))

    return show_dashboard(ai_summary=answer)
