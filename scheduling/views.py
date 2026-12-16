from datetime import datetime, timedelta

from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from .models import EmployeeProfile, Location, Organization, Role, Shift, TimeEntry


def get_active_location(request):
    if request.user.is_authenticated and hasattr(request.user, 'profile'):
        return Location.objects.filter(organization=request.user.profile.organization).first()
    return Location.objects.first()


def signup_view(request):
    """Creates a new Organization, default Location, starter Roles, and Manager account."""
    if request.user.is_authenticated:
        return redirect('weekly_schedule')

    if request.method == 'POST':
        org_name = request.POST.get('org_name', '').strip()
        location_name = request.POST.get('location_name', '').strip() or "Main Location"
        username = request.POST.get('username', '').strip().lower()
        password = request.POST.get('password', '')
        pin_code = request.POST.get('pin_code', '1111').strip()

        if not org_name or not username or not password:
            messages.error(request, "Please fill out business name, username, and password.")
            return redirect('signup')

        if User.objects.filter(username__iexact=username).exists():
            messages.error(request, "That username is already taken.")
            return redirect('signup')

        user = User.objects.create_user(
            username=username,
            password=password,
            first_name=username.capitalize(),
        )
        org = Organization.objects.create(name=org_name)
        Location.objects.create(organization=org, name=location_name)

        Role.objects.create(organization=org, name="Staff", color_hex="#3B82F6")
        Role.objects.create(organization=org, name="Shift Lead", color_hex="#10B981")

        EmployeeProfile.objects.create(
            user=user,
            organization=org,
            pin_code=pin_code,
            is_manager=True,
            pay_type='hourly',
            default_hourly_rate=20.00,
        )

        login(request, user)
        messages.success(request, f"Welcome to Shifter! {org.name} is ready.")
        return redirect('weekly_schedule')

    return render(request, 'scheduling/signup.html')


def login_view(request):
    if request.user.is_authenticated:
        return redirect('weekly_schedule')

    if request.method == 'POST':
        raw_username = request.POST.get('username', '').strip()
        password = request.POST.get('password', '')

        matched_user = User.objects.filter(username__iexact=raw_username).first()
        lookup_username = matched_user.username if matched_user else raw_username.lower()
        user = authenticate(request, username=lookup_username, password=password)

        if user:
            login(request, user)
            return redirect('weekly_schedule')
        messages.error(request, "Invalid username or password.")

    return render(request, 'scheduling/login.html')


def logout_view(request):
    logout(request)
    return redirect('login')


@login_required(login_url='/login/')
def weekly_schedule(request):
    if not hasattr(request.user, 'profile'):
        return redirect('/admin/')

    if not request.user.profile.is_manager:
        return redirect('my_shifts')

    location = get_active_location(request)
    if not location:
        return render(request, 'scheduling/no_data.html')

    today = timezone.localdate()
    week_param = request.GET.get('week')
    if week_param:
        try:
            anchor_date = datetime.strptime(week_param, "%Y-%m-%d").date()
        except ValueError:
            anchor_date = today
    else:
        anchor_date = today

    start_of_week = anchor_date - timedelta(days=anchor_date.weekday())
    week_days = [start_of_week + timedelta(days=i) for i in range(7)]
    prev_week = (start_of_week - timedelta(days=7)).strftime("%Y-%m-%d")
    next_week = (start_of_week + timedelta(days=7)).strftime("%Y-%m-%d")

    if request.method == 'POST':
        action = request.POST.get('action', 'add_shift')

        if action == 'delete_shift':
            shift = get_object_or_404(Shift, id=request.POST.get('shift_id'), location=location)
            shift.delete()
            messages.success(request, "Shift removed.")

        elif action == 'copy_prev_week':
            prev_start = start_of_week - timedelta(days=7)
            prev_end = start_of_week - timedelta(days=1)
            prev_shifts = Shift.objects.filter(
                location=location,
                start_time__date__gte=prev_start,
                start_time__date__lte=prev_end,
            )
            copied_count = 0
            for s in prev_shifts:
                Shift.objects.create(
                    location=location,
                    employee=s.employee,
                    role=s.role,
                    start_time=s.start_time + timedelta(days=7),
                    end_time=s.end_time + timedelta(days=7),
                    hourly_rate=s.hourly_rate,
                    is_published=True,
                    notes=s.notes,
                )
                copied_count += 1
            messages.success(request, f"Copied {copied_count} shifts from last week!")

        else:
            emp_id = request.POST.get('employee')
            role_id = request.POST.get('role')
            date_str = request.POST.get('date')
            start_str = request.POST.get('start_time')
            end_str = request.POST.get('end_time')

            role = get_object_or_404(Role, id=role_id, organization=location.organization)
            employee = (
                EmployeeProfile.objects.filter(id=emp_id, organization=location.organization).first()
                if emp_id
                else None
            )

            start_dt = timezone.make_aware(datetime.strptime(f"{date_str} {start_str}", "%Y-%m-%d %H:%M"))
            end_dt = timezone.make_aware(datetime.strptime(f"{date_str} {end_str}", "%Y-%m-%d %H:%M"))
            if end_dt <= start_dt:
                end_dt += timedelta(days=1)

            rate = employee.default_hourly_rate if employee else 15.00
            Shift.objects.create(
                location=location,
                employee=employee,
                role=role,
                start_time=start_dt,
                end_time=end_dt,
                hourly_rate=rate,
                is_published=True,
            )
            messages.success(request, "Shift assigned!")

        return redirect(f"/?week={start_of_week.strftime('%Y-%m-%d')}")

    employees = EmployeeProfile.objects.filter(organization=location.organization).select_related('user')
    roles = Role.objects.filter(organization=location.organization)
    shifts = Shift.objects.filter(
        location=location,
        start_time__date__gte=week_days[0],
        start_time__date__lte=week_days[-1],
    ).select_related('employee__user', 'role')

    schedule_rows = []
    for emp in employees:
        emp_shifts = [s for s in shifts if s.employee_id == emp.id]
        total_hours = sum(s.scheduled_hours for s in emp_shifts)
        days_cells = []
        for day in week_days:
            day_shifts = [s for s in emp_shifts if timezone.localtime(s.start_time).date() == day]
            days_cells.append({'date': day, 'shifts': day_shifts})
        schedule_rows.append({
            'employee': emp,
            'total_hours': round(total_hours, 1),
            'days': days_cells,
        })

    return render(request, 'scheduling/weekly_schedule.html', {
        'location': location,
        'week_days': week_days,
        'start_of_week': start_of_week,
        'prev_week': prev_week,
        'next_week': next_week,
        'schedule_rows': schedule_rows,
        'employees': employees,
        'roles': roles,
        'today': today,
    })


@login_required(login_url='/login/')
def my_shifts(request):
    if not hasattr(request.user, 'profile'):
        return redirect('/admin/')

    profile = request.user.profile
    now = timezone.now()
    upcoming_shifts = Shift.objects.filter(
        employee=profile,
        end_time__gte=now - timedelta(hours=12),
    ).select_related('role', 'location').order_by('start_time')

    recent_entries = TimeEntry.objects.filter(employee=profile).order_by('-clock_in')[:10]
    total_upcoming_hours = round(sum(s.scheduled_hours for s in upcoming_shifts), 1)

    return render(request, 'scheduling/my_shifts.html', {
        'profile': profile,
        'upcoming_shifts': upcoming_shifts,
        'recent_entries': recent_entries,
        'total_upcoming_hours': total_upcoming_hours,
    })


@login_required(login_url='/login/')
def team_management(request):
    if not hasattr(request.user, 'profile') or not request.user.profile.is_manager:
        return redirect('my_shifts')

    location = get_active_location(request)
    if not location:
        return render(request, 'scheduling/no_data.html')

    org = location.organization

    if request.method == 'POST':
        action = request.POST.get('action')

        if action == 'add_employee':
            username = request.POST.get('username', '').strip().lower()
            first_name = request.POST.get('first_name', '').strip()
            last_name = request.POST.get('last_name', '').strip()
            pin_code = request.POST.get('pin_code', '').strip()
            is_manager = request.POST.get('is_manager') == 'on'
            requested_pay_type = request.POST.get('pay_type', 'hourly')
            rate_or_salary = request.POST.get('rate_amount') or 15.00

            if requested_pay_type == 'fixed' and not is_manager:
                messages.error(request, "Only managers can be assigned a fixed salary.")
                return redirect('team_management')

            if User.objects.filter(username__iexact=username).exists():
                messages.error(request, f"Username '{username}' already exists.")
            elif EmployeeProfile.objects.filter(organization=org, pin_code=pin_code).exists():
                messages.error(request, f"PIN '{pin_code}' is already in use.")
            else:
                user = User.objects.create_user(
                    username=username,
                    password='changeme123',
                    first_name=first_name,
                    last_name=last_name,
                )
                pay_type = 'fixed' if is_manager and requested_pay_type == 'fixed' else 'hourly'
                EmployeeProfile.objects.create(
                    user=user,
                    organization=org,
                    pin_code=pin_code,
                    pay_type=pay_type,
                    default_hourly_rate=rate_or_salary if pay_type == 'hourly' else 0,
                    fixed_monthly_salary=rate_or_salary if pay_type == 'fixed' else 0,
                    is_manager=is_manager,
                )
                messages.success(
                    request,
                    f"Added {first_name or username} ({pay_type} pay | Temp password: changeme123)",
                )

        elif action == 'toggle_pay_type':
            emp = get_object_or_404(EmployeeProfile, id=request.POST.get('emp_id'), organization=org)
            if not emp.is_manager and emp.pay_type != 'fixed':
                messages.error(
                    request,
                    f"Promote {emp.user.username} to Manager before setting a fixed salary.",
                )
                return redirect('team_management')

            emp.pay_type = 'fixed' if emp.pay_type == 'hourly' else 'hourly'
            if emp.pay_type == 'fixed' and emp.fixed_monthly_salary == 0:
                emp.fixed_monthly_salary = 2500.00
            emp.save()
            messages.success(request, f"{emp.user.username} switched to {emp.get_pay_type_display()}.")

        elif action == 'toggle_manager':
            emp = get_object_or_404(EmployeeProfile, id=request.POST.get('emp_id'), organization=org)
            emp.is_manager = not emp.is_manager
            emp.save()
            status = "promoted to Manager" if emp.is_manager else "set to Staff (hourly pay)"
            messages.success(request, f"{emp.user.username} {status}.")

        elif action == 'add_role':
            role_name = request.POST.get('role_name', '').strip()
            color_hex = request.POST.get('color_hex', '#3B82F6')
            if role_name:
                Role.objects.create(organization=org, name=role_name, color_hex=color_hex)
                messages.success(request, f"Role '{role_name}' created.")

        return redirect('team_management')

    employees = (
        EmployeeProfile.objects.filter(organization=org)
        .select_related('user')
        .order_by('-is_manager', 'user__first_name')
    )
    roles = Role.objects.filter(organization=org)
    return render(request, 'scheduling/team.html', {
        'location': location,
        'employees': employees,
        'roles': roles,
    })


def kiosk_clock(request):
    location = get_active_location(request)
    if not location:
        return render(request, 'scheduling/no_data.html')

    if request.method == 'POST':
        pin = request.POST.get('pin', '').strip()
        employee = EmployeeProfile.objects.filter(organization=location.organization, pin_code=pin).first()

        if not employee:
            messages.error(request, "Invalid PIN. Please try again.")
            return redirect('kiosk_clock')

        open_entry = TimeEntry.objects.filter(employee=employee, clock_out__isnull=True).first()
        now = timezone.now()

        if open_entry:
            open_entry.clock_out = now
            open_entry.save()
            messages.success(request, f"Clocked OUT: {employee.user.username} ({open_entry.worked_hours} hrs)")
        else:
            TimeEntry.objects.create(employee=employee, location=location, clock_in=now)
            messages.success(
                request,
                f"Clocked IN: {employee.user.username} at {timezone.localtime(now).strftime('%H:%M')}",
            )

        return redirect('kiosk_clock')

    active_entries = TimeEntry.objects.filter(
        location=location,
        clock_out__isnull=True,
    ).select_related('employee__user')
    return render(request, 'scheduling/kiosk.html', {
        'location': location,
        'active_entries': active_entries,
    })