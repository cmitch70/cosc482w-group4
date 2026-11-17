from flask import flash, g, redirect, render_template, request, session, url_for

from . import business_bp
from . import service
@business_bp.get("/")
def profile():
    business = service.get_business(g.business["id"])
    locations = service.get_locations(g.business["id"])

    selected_location = service.get_active_location(
        g.business["id"],
        session.get("location_id")
    )

    return render_template(
        "business.html",
        business=business,
        locations=locations,
        selected_location=selected_location
    )
@business_bp.route("/locations/new", methods=["GET", "POST"])
def new_location():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        address = request.form.get("address", "").strip()
        phone = request.form.get("phone", "").strip()

        if not name:
            flash("Location name is required.", "error")
            return render_template("business/add_location.html")

        service.add_location(g.business["id"], name, address, phone)

        flash("Location added successfully!", "success")
        return redirect(url_for("business_profile.profile"))

    return render_template("business/add_location.html")
@business_bp.route("/locations/<int:location_id>/edit", methods=["GET", "POST"])
def edit_location(location_id):
    location = service.get_location(g.business["id"], location_id)

    if location is None:
        flash("Location not found.", "error")
        return redirect(url_for("business_profile.profile"))

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        address = request.form.get("address", "").strip()
        phone = request.form.get("phone", "").strip()

        if not name:
            flash("Location name is required.", "error")
            return render_template(
                "business/edit_location.html",
                location=location
            )

        service.update_location(
            g.business["id"],
            location_id,
            name,
            address,
            phone
        )

        flash("Location updated successfully!", "success")
        return redirect(url_for("business_profile.profile"))

    return render_template(
        "business/edit_location.html",
        location=location
    )
@business_bp.route("/edit", methods=["GET", "POST"])
def edit_business():
    business = service.get_business(g.business["id"])

    if business is None:
        flash("Business not found.", "error")
        return redirect(url_for("business_profile.profile"))

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        business_type = request.form.get("type", "").strip()

        allowed_types = {
            "retail", "sales", "market",
            "ecommerce", "wholesale", "hybrid"
        }

        if not name:
            flash("Business name is required.", "error")
        elif business_type not in allowed_types:
            flash("Please select a valid business type.", "error")
        else:
            service.update_business(
                g.business["id"],
                name,
                business_type
            )

            flash("Business information updated successfully!", "success")
            return redirect(url_for("business_profile.profile"))

    return render_template(
        "business/edit_business.html",
        business=business
    )
@business_bp.post("/locations/select")
def select_location():
    location_id = request.form.get("location_id", type=int)

    location = service.get_active_location(
        g.business["id"],
        location_id
    )

    if location is None:
        flash("Please select a valid location.", "error")
    else:
        session["location_id"] = location["id"]
        flash("Active location updated successfully!", "success")

    return redirect(url_for("business_profile.profile"))