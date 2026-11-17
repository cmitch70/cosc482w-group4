import sqlite3

from flask import (
    abort, flash, g, redirect,
    render_template, request, url_for
)

from . import employees_bp, service
from inventory.db import get_db


def show_employees(editing=None):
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
        editing=editing
    )


@employees_bp.get("/")
def index():
    return show_employees()


@employees_bp.post("/add")
def add():
    try:
        service.add_employee(
            get_db(),
            g.business["id"],
            request.form
        )

        flash("Employee added.", "success")

    except ValueError as error:
        flash(str(error), "error")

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

    return show_employees(editing=person)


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