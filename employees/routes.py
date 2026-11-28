import sqlite3

from flask import (
    abort, flash, g, redirect,
    render_template, request, url_for, Response
)
from data_transfer import DataTransferError, export_table, parse_upload
from werkzeug.utils import secure_filename
import os

from . import employees_bp, service
from inventory.db import get_db


EMPLOYEE_TRANSFER = {
    "employees": service.EMPLOYEE_TRANSFER_HEADERS,
    "time": service.TIME_TRANSFER_HEADERS,
    "leave": service.LEAVE_TRANSFER_HEADERS,
}
EMPLOYEE_TRANSFER_PAGES = {
    "employees": "employees.index",
    "time": "employees.pay_time",
    "leave": "employees.pay_time",
}


def _employee_dataset_url(dataset):
    return url_for(EMPLOYEE_TRANSFER_PAGES.get(dataset, "employees.index"))


@employees_bp.get("/tables/<dataset>/export")
def export_employee_table(dataset):
    headers = EMPLOYEE_TRANSFER.get(dataset)
    if headers is None:
        abort(404)
    db = get_db()
    if dataset == "employees":
        rows = service.employee_export_rows(db, g.business["id"])
    elif dataset == "time":
        rows = service.time_export_rows(db, g.business["id"])
    else:
        rows = service.leave_export_rows(db, g.business["id"])
    try:
        filename, mime_type, content = export_table(
            secure_filename(f"{dataset}-{g.business['name'].lower()}") or dataset,
            request.args.get("format", "csv"), headers, rows,
        )
    except DataTransferError as error:
        flash(str(error), "error")
        return redirect(_employee_dataset_url(dataset))
    return Response(
        content, mimetype=mime_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@employees_bp.post("/tables/<dataset>/import")
def import_employee_table(dataset):
    headers = EMPLOYEE_TRANSFER.get(dataset)
    if headers is None:
        abort(404)
    upload = request.files.get("file")
    selected_format = (request.form.get("format") or "").strip().lower()
    formats = {".csv": "csv", ".json": "json", ".xlsx": "xlsx"}
    filename = (upload.filename if upload else "") or ""
    file_format = formats.get(os.path.splitext(filename)[1].lower())
    if file_format is None or file_format != selected_format:
        flash("The selected format must match the uploaded CSV, JSON, or Excel (.xlsx) file.", "error")
        return redirect(_employee_dataset_url(dataset))
    try:
        rows = parse_upload(upload, headers)
        db = get_db()
        if dataset == "employees":
            count = service.import_employee_rows(db, g.business["id"], rows)
            message = f"Imported {count} employee records."
        elif dataset == "time":
            count = service.import_time_rows(db, g.business["id"], rows)
            message = f"Imported {count} attendance records."
        else:
            count = service.import_leave_rows(db, g.business["id"], rows)
            message = f"Imported {count} leave records."
    except (DataTransferError, ValueError) as error:
        flash(str(error), "error")
    else:
        flash(message, "success")
    return redirect(_employee_dataset_url(dataset))


def show_employees(editing=None, show_form=False):
    people = service.list_employees(
        get_db(), g.business["id"]
    )

    current = [
        person for person in people
        if person["active"]
    ]

    former = [
        person for person in people
        if not person["active"]
    ]

    return render_template(
        "employees.html",
        current_employees=current,
        former_employees=former,
        editing=editing,
        show_form=show_form,
    )


@employees_bp.get("/")
def index():
    return show_employees()


@employees_bp.get("/pay-time")
def pay_time():
    db = get_db()
    all_people = service.list_employees(db, g.business["id"])
    people = [person for person in all_people if person["active"]]
    return render_template(
        "employees_pay_time.html",
        employees=people,
        all_employees=all_people,
        time_entries=service.employee_time_entries(db, g.business["id"]),
        leave_records=service.employee_leave_records(db, g.business["id"]),
    )


@employees_bp.post("/time/add")
def time_add():
    try:
        service.create_time_entry(get_db(), g.business["id"], request.form)
    except ValueError as error:
        flash(str(error), "error")
    else:
        flash("Attendance record added.", "success")
    return redirect(url_for("employees.pay_time"))


@employees_bp.post("/leave/add")
def leave_add():
    try:
        service.create_leave_record(get_db(), g.business["id"], request.form)
    except ValueError as error:
        flash(str(error), "error")
    else:
        flash("Leave or availability record added.", "success")
    return redirect(url_for("employees.pay_time"))


@employees_bp.post("/time/<int:record_id>/delete")
def time_delete(record_id):
    try:
        service.delete_employee_record(
            get_db(), g.business["id"], "employee_time_entries", record_id
        )
    except ValueError as error:
        flash(str(error), "error")
    else:
        flash("Attendance record deleted.", "success")
    return redirect(url_for("employees.pay_time"))


@employees_bp.post("/time/<int:record_id>/edit")
def time_edit(record_id):
    try:
        service.update_time_entry(
            get_db(), g.business["id"], record_id, request.form
        )
    except ValueError as error:
        flash(str(error), "error")
    else:
        flash("Attendance record updated.", "success")
    return redirect(url_for("employees.pay_time"))


@employees_bp.post("/leave/<int:record_id>/delete")
def leave_delete(record_id):
    try:
        service.delete_employee_record(
            get_db(), g.business["id"], "employee_leave", record_id
        )
    except ValueError as error:
        flash(str(error), "error")
    else:
        flash("Leave record deleted.", "success")
    return redirect(url_for("employees.pay_time"))


@employees_bp.post("/leave/<int:record_id>/edit")
def leave_edit(record_id):
    try:
        service.update_leave_record(
            get_db(), g.business["id"], record_id, request.form
        )
    except ValueError as error:
        flash(str(error), "error")
    else:
        flash("Leave record updated.", "success")
    return redirect(url_for("employees.pay_time"))


@employees_bp.route("/add", methods=["GET", "POST"])
def add():
    if request.method == "GET":
        return show_employees(show_form=True)

    try:
        service.add_employee(
            get_db(),
            g.business["id"],
            request.form
        )

        flash("Employee added.", "success")

    except ValueError as error:
        flash(str(error), "error")
        return redirect(url_for("employees.add"))

    return redirect(url_for("employees.index"))


@employees_bp.route(
    "/<int:employee_id>/edit",
    methods=["GET", "POST"]
)
def edit(employee_id):
    person = service.get_employee(
        get_db(),
        g.business["id"],
        employee_id
    )

    if person is None:
        abort(404)

    if request.method == "POST":
        try:
            service.update_employee(
                get_db(),
                g.business["id"],
                employee_id,
                request.form
            )

            flash("Employee updated.", "success")

            return redirect(url_for("employees.index"))

        except ValueError as error:
            flash(str(error), "error")

    return show_employees(editing=person, show_form=True)


@employees_bp.post("/<int:employee_id>/end")
def end(employee_id):
    if service.get_employee(
        get_db(),
        g.business["id"],
        employee_id
    ) is None:
        abort(404)

    try:
        service.end_employment(
            get_db(),
            g.business["id"],
            employee_id,
            request.form
        )

        flash(
            "Employee moved to Former Employees.",
            "success"
        )

    except ValueError as error:
        flash(str(error), "error")

    return redirect(url_for("employees.index"))


@employees_bp.post("/<int:employee_id>/delete")
def delete(employee_id):
    if service.get_employee(
        get_db(),
        g.business["id"],
        employee_id
    ) is None:
        abort(404)

    try:
        service.delete_employee(
            get_db(),
            g.business["id"],
            employee_id
        )

        flash(
            "Former employee permanently deleted.",
            "success"
        )

    except ValueError as error:
        flash(str(error), "error")

    except sqlite3.IntegrityError:
        flash(
            "Employee is linked to other records "
            "and cannot be deleted.",
            "error"
        )

    return redirect(url_for("employees.index"))