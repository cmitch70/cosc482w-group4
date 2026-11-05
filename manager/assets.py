from datetime import datetime

class Expense:
	def __init__(self, category, amount, date=datetime.now(), note="No note added."):
		self.category = category
		self.amount = amount
		self.date = date
		self.note = note

class SaleItem:
	def __init__(self, name, quantity, unit_price):
		self.name = name
		self.quantity = quantity
		self.price = unit_price
	
	def subtotal(self):
		return round(self.price * self.quantity, 2)

class Sale:
	def __init__(self, amount, date=datetime.now()):
		self.amount = amount
		self.date = date
		
		self.items = []
	
	def add_item(self, item):
		self.items.append(item)

