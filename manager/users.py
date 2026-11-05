from datetime import datetime

class TimesheetShift:
	def __init__(self, start, end):
		self.start = start
		self.end = end

class Timesheet:
	def __init__(self):
		self.shifts = []
	
	def clock_in(self, time=datetime.now()):
		pass
	
	def clock_out(self, time=datetime.now()):
		pass

class Employee:
	def __init__(self, name, position, rate):
		self.name = name
		self.position = position
		self.rate = rate
		self.active = True
		
		self.timesheets = []
	
	def set_active(self, active):
		self.active = active
	
	def get_weekly_hours(self):
		pass

class User:
	def __init__(self, name, email):
		self.name = name
		self.email = email
		
		self.roles = []
	
	def login(self, password):
		pass
