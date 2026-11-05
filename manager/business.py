from time import time

class BusinessLocation:
	def __init__(self, name, address, phone):
		self.name = name
		self.address = address
		self.phone = phone

class Business:
	def __init__(self, name):
		self.creation_date = int(time())
		
		self.name = name
		self.locations = []
		self.roles = []
		
		self.users = []
		self.employees = []
		
		# setup...
		self.modification_date = int(time())
	
	def get_sales_report(self, from, to):
		pass
