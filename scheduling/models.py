from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone


class Organization(models.Model):
    name = models.CharField(max_length=120)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name


class Location(models.Model):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name='locations')
    name = models.CharField(max_length=120)
    address = models.CharField(max_length=255, blank=True)

    def __str__(self):
        return f"{self.name} ({self.organization.name})"


class Role(models.Model):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name='roles')
    name = models.CharField(max_length=80)
    color_hex = models.CharField(max_length=7, default='#3B82F6')

    def __str__(self):
        return f"{self.name} ({self.organization.name})"


class EmployeeProfile(models.Model):
    PAY_TYPE_CHOICES = [
        ('hourly', 'Hourly'),
        ('fixed', 'Fixed Salary'),
    ]

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile')
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name='employees')
    pin_code = models.CharField(max_length=4, help_text="4-digit PIN for tablet kiosk clock-in")
    is_manager = models.BooleanField(default=False)
    pay_type = models.CharField(max_length=10, choices=PAY_TYPE_CHOICES, default='hourly')
    default_hourly_rate = models.DecimalField(max_digits=6, decimal_places=2, default=15.00)
    fixed_monthly_salary = models.DecimalField(max_digits=8, decimal_places=2, default=0.00)

    def save(self, *args, **kwargs):
        if not self.is_manager:
            self.pay_type = 'hourly'
            self.fixed_monthly_salary = 0
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.user.get_full_name() or self.user.username} ({self.organization.name})"


class Shift(models.Model):
    location = models.ForeignKey(Location, on_delete=models.CASCADE, related_name='shifts')
    employee = models.ForeignKey(
        EmployeeProfile,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='shifts',
    )
    role = models.ForeignKey(Role, on_delete=models.CASCADE, related_name='shifts')
    start_time = models.DateTimeField()
    end_time = models.DateTimeField()
    hourly_rate = models.DecimalField(max_digits=6, decimal_places=2, default=15.00)
    is_published = models.BooleanField(default=True)
    notes = models.CharField(max_length=255, blank=True)

    @property
    def scheduled_hours(self):
        delta = self.end_time - self.start_time
        return round(max(delta.total_seconds(), 0) / 3600, 2)

    def __str__(self):
        emp_label = self.employee.user.username if self.employee else "Open Shift"
        return f"{emp_label} - {self.role.name} ({self.start_time:%Y-%m-%d %H:%M})"


class TimeEntry(models.Model):
    employee = models.ForeignKey(EmployeeProfile, on_delete=models.CASCADE, related_name='time_entries')
    location = models.ForeignKey(Location, on_delete=models.CASCADE, related_name='time_entries')
    clock_in = models.DateTimeField()
    clock_out = models.DateTimeField(null=True, blank=True)

    @property
    def worked_hours(self):
        end_dt = self.clock_out or timezone.now()
        delta = end_dt - self.clock_in
        return round(max(delta.total_seconds(), 0) / 3600, 2)

    def __str__(self):
        return f"{self.employee.user.username} ({self.clock_in:%Y-%m-%d %H:%M})"