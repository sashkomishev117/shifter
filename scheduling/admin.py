from django.contrib import admin
from .models import Organization, Location, Role, EmployeeProfile, Shift, TimeEntry

admin.site.register([Organization, Location, Role, EmployeeProfile, Shift, TimeEntry])