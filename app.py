from flask import Flask, render_template, url_for

app = Flask(__name__)


@app.route("/")
def homepage():
	return render_template("index.html")

@app.route("/inventory/")
def inventory():
	return render_template("inventory.html")

@app.route("/finances/")
def finances():
	return render_template("finances.html")

@app.route("/employees/")
def employees():
	return render_template("employees.html")

@app.route("/business/")
def business():
	return render_template("business.html")
