from datetime import datetime, timedelta

from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from .models import EmployeeProfile, Location, Organization, Role, Shift, TimeEntry


def _shifts_overlap(start_a, end_a, start_b, end_b):
    """Return True if two [start, end) intervals overlap."""
    return start_a < end_b and end_a > start_b


def _has_day_conflict(
    candidate_start,
    candidate_end,
    existing_shifts,
    employee_id=None,
    ignore_shift_id=None,
    block_same_window_across_staff=False,
):
    """Check if candidate_start..candidate_end conflicts with existing shifts."""
    for s in existing_shifts:
        if ignore_shift_id and s.id == ignore_shift_id:
            continue

        same_employee = employee_id is not None and s.employee_id == employee_id
        same_window_other_staff = (
            block_same_window_across_staff and s.employee_id != employee_id
        )

        if (same_employee or same_window_other_staff) and _shifts_overlap(
            candidate_start, candidate_end, s.start_time, s.end_time
        ):
            return True
    return False


def _is_on_call_manager(emp):
    """Managers (Menadzer / is_manager) make their own hours and stay on-call."""
    return bool(getattr(emp, 'is_manager', False))


def _pick_floor_role(slot_index, default_role, all_roles, previous_role_id=None):
    """Alternate between floor roles (such as Kelner and Shanker) across shifts."""
    floor_roles = [
        r for r in all_roles
        if r.name.strip().lower() not in ('menadzer', 'manager', 'on-call')
    ]
    candidates = floor_roles or all_roles
    if not candidates:
        return default_role

    picked = candidates[slot_index % len(candidates)]
    if len(candidates) > 1 and previous_role_id and picked.id == previous_role_id:
        alt = [r for r in candidates if r.id != previous_role_id]
        if alt:
            picked = alt[0]
    return picked


def _classify_shift_interval(shift_start, shift_end, close_time_obj=None):
    """Classify a shift into 'morning', 'closing', or 'mid' based on time interval."""
    local_start = timezone.localtime(shift_start)
    local_end = timezone.localtime(shift_end)

    if local_start.hour < 12:
        return 'morning'

    if close_time_obj is not None:
        close_dt = local_end.replace(
            hour=close_time_obj.hour,
            minute=close_time_obj.minute,
            second=0,
            microsecond=0,
        )
        if close_dt < local_start:
            close_dt += timedelta(days=1)
        minutes_to_close = (close_dt - local_end).total_seconds() / 60.0
        if minutes_to_close <= 120:
            return 'closing'

    if local_start.hour >= 17 or local_end.hour >= 21:
        return 'closing'

    return 'mid'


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

        Role.objects.create(organization=org, name="Kelner", color_hex="#3B82F6")
        Role.objects.create(organization=org, name="Shanker", color_hex="#10B981")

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

    try:
        open_days_count = int(request.GET.get('open_days', request.POST.get('open_days', '7')))
    except (TypeError, ValueError):
        open_days_count = 7
    open_days_count = max(1, min(7, open_days_count))
    open_days_set = set(week_days[:open_days_count])

    open_time_val = request.GET.get('open_time', request.POST.get('open_time', '09:00'))
    close_time_val = request.GET.get('close_time', request.POST.get('close_time', '23:00'))

    try:
        parsed_close_for_display = datetime.strptime(close_time_val, "%H:%M").time()
    except ValueError:
        parsed_close_for_display = datetime.strptime("23:00", "%H:%M").time()

    if request.method == 'POST':
        action = request.POST.get('action', 'add_shift')

        if action == 'delete_shift':
            shift = get_object_or_404(Shift, id=request.POST.get('shift_id'), location=location)
            shift.delete()
            messages.success(request, "Shift removed.")

        elif action == 'clear_week':
            week_end = start_of_week + timedelta(days=6)
            deleted_count, _ = Shift.objects.filter(
                location=location,
                start_time__date__gte=start_of_week,
                start_time__date__lte=week_end,
            ).delete()
            messages.success(request, f"Cleared {deleted_count} shift(s) for the week of {start_of_week:%b %d}.")

        elif action == 'copy_prev_week':
            prev_start = start_of_week - timedelta(days=7)
            prev_end = start_of_week - timedelta(days=1)
            prev_shifts = Shift.objects.filter(
                location=location,
                start_time__date__gte=prev_start,
                start_time__date__lte=prev_end,
            )
            week_end = start_of_week + timedelta(days=6)
            current_week_shifts = list(
                Shift.objects.filter(
                    location=location,
                    start_time__date__gte=start_of_week,
                    start_time__date__lte=week_end,
                )
            )
            copied_count = 0
            skipped_count = 0
            for s in prev_shifts:
                new_start = s.start_time + timedelta(days=7)
                new_end = s.end_time + timedelta(days=7)
                if _has_day_conflict(
                    new_start,
                    new_end,
                    current_week_shifts,
                    employee_id=s.employee_id,
                    block_same_window_across_staff=False,
                ):
                    skipped_count += 1
                    continue
                created = Shift.objects.create(
                    location=location,
                    employee=s.employee,
                    role=s.role,
                    start_time=new_start,
                    end_time=new_end,
                    hourly_rate=s.hourly_rate,
                    is_published=True,
                    notes=s.notes,
                )
                current_week_shifts.append(created)
                copied_count += 1

            msg = f"Copied {copied_count} shifts from last week!"
            if skipped_count:
                msg += f" Skipped {skipped_count} overlapping shift(s)."
            messages.success(request, msg)

        elif action == 'auto_generate_shifts':
            try:
                target_hours = float(request.POST.get('target_hours', '28'))
                block_hours = float(request.POST.get('block_hours', '7'))
                staff_per_shift = int(request.POST.get('staff_per_shift', '1'))
            except ValueError:
                messages.error(request, "Enter valid numbers for target hours, shift length, and staff per shift.")
                return redirect(
                    f"/?week={start_of_week.strftime('%Y-%m-%d')}&open_days={open_days_count}&open_time={open_time_val}&close_time={close_time_val}"
                )

            if target_hours <= 0 or block_hours <= 0 or staff_per_shift < 1:
                messages.error(request, "Target hours, shift length, and staff per shift must be positive.")
                return redirect(
                    f"/?week={start_of_week.strftime('%Y-%m-%d')}&open_days={open_days_count}&open_time={open_time_val}&close_time={close_time_val}"
                )

            role_id = request.POST.get('auto_role')
            include_on_call_manager = request.POST.get('include_on_call_manager') == 'on'
            prevent_same_slot = request.POST.get('prevent_same_slot') == 'on'

            role = get_object_or_404(Role, id=role_id, organization=location.organization)
            all_roles = list(Role.objects.filter(organization=location.organization))

            try:
                parsed_open = datetime.strptime(open_time_val, "%H:%M").time()
                parsed_close = datetime.strptime(close_time_val, "%H:%M").time()
            except ValueError:
                messages.error(request, "Enter valid opening and closing times.")
                return redirect(
                    f"/?week={start_of_week.strftime('%Y-%m-%d')}&open_days={open_days_count}"
                )

            sample_open = datetime.combine(start_of_week, parsed_open)
            sample_close = datetime.combine(start_of_week, parsed_close)
            if sample_close <= sample_open:
                sample_close += timedelta(days=1)
            operating_hours_per_day = round((sample_close - sample_open).total_seconds() / 3600.0, 2)

            if operating_hours_per_day <= 0:
                messages.error(request, "Closing time must differ from opening time.")
                return redirect(
                    f"/?week={start_of_week.strftime('%Y-%m-%d')}&open_days={open_days_count}"
                )

            week_end = start_of_week + timedelta(days=6)
            week_shifts = list(
                Shift.objects.filter(
                    location=location,
                    start_time__date__gte=start_of_week,
                    start_time__date__lte=week_end + timedelta(days=1),
                )
            )

            staff_qs = list(
                EmployeeProfile.objects.filter(organization=location.organization).select_related('user')
            )
            if not include_on_call_manager:
                staff_qs = [e for e in staff_qs if not _is_on_call_manager(e)]

            if not staff_qs:
                messages.error(
                    request,
                    "No floor staff (Kelner / Shanker) available to cover shifts. Enable 'Include on-call Menadzer' or add staff.",
                )
                return redirect(
                    f"/?week={start_of_week.strftime('%Y-%m-%d')}&open_days={open_days_count}&open_time={open_time_val}&close_time={close_time_val}"
                )

            active_business_days = week_days[:open_days_count]
            max_preferred_days = max(len(active_business_days) - 1, 1) if len(active_business_days) > 1 else 1

            def _is_morning_block(dt_aware):
                return timezone.localtime(dt_aware).hour < 12

            def _emp_hours(emp_id):
                return round(sum(s.scheduled_hours for s in week_shifts if s.employee_id == emp_id), 2)

            def _emp_morning_count(emp_id):
                return sum(
                    1 for s in week_shifts
                    if s.employee_id == emp_id and _is_morning_block(s.start_time)
                )

            def _emp_worked_days(emp_id):
                return {
                    timezone.localtime(s.start_time).date()
                    for s in week_shifts
                    if s.employee_id == emp_id
                }

            required_blocks = []
            for day in active_business_days:
                day_open_dt = timezone.make_aware(datetime.combine(day, parsed_open))
                day_close_dt = timezone.make_aware(datetime.combine(day, parsed_close))
                if day_close_dt <= day_open_dt:
                    day_close_dt += timedelta(days=1)

                cursor_dt = day_open_dt
                block_idx = 0
                while cursor_dt < day_close_dt:
                    next_dt = min(cursor_dt + timedelta(hours=block_hours), day_close_dt)
                    dur_hrs = round((next_dt - cursor_dt).total_seconds() / 3600.0, 2)
                    if dur_hrs > 0:
                        for seat_idx in range(staff_per_shift):
                            required_blocks.append((day, cursor_dt, next_dt, dur_hrs, block_idx + seat_idx))
                    cursor_dt = next_dt
                    block_idx += 1

            created_count = 0
            overtime_shifts_count = 0
            uncovered_count = 0
            staff_touched = set()
            unassigned_blocks = []
            rr_cursor = 0

            # Pass 1: Cover open-to-close blocks within target_hours, 1 free day, and balanced morning shifts
            for day, b_start, b_end, b_hrs, slot_seq in required_blocks:
                placed = False
                morning_slot = _is_morning_block(b_start)

                rotated_staff = [
                    (staff_qs[(rr_cursor + i) % len(staff_qs)], i)
                    for i in range(len(staff_qs))
                ]
                if morning_slot:
                    candidates = sorted(
                        rotated_staff,
                        key=lambda item: (_emp_morning_count(item[0].id), _emp_hours(item[0].id), item[1]),
                    )
                else:
                    candidates = sorted(
                        rotated_staff,
                        key=lambda item: (_emp_hours(item[0].id), _emp_morning_count(item[0].id), item[1]),
                    )

                for emp, offset_idx in candidates:
                    current_hrs = _emp_hours(emp.id)
                    if round(current_hrs + b_hrs, 2) > target_hours:
                        continue

                    worked_days = _emp_worked_days(emp.id)
                    if len(active_business_days) > 1 and day not in worked_days:
                        if len(worked_days) >= max_preferred_days:
                            continue

                    if not _has_day_conflict(
                        b_start,
                        b_end,
                        week_shifts,
                        employee_id=emp.id,
                        block_same_window_across_staff=(prevent_same_slot and staff_per_shift == 1),
                    ):
                        last_emp_shift = max(
                            (s for s in week_shifts if s.employee_id == emp.id),
                            key=lambda x: x.start_time,
                            default=None,
                        )
                        prev_role_id = last_emp_shift.role_id if last_emp_shift else None
                        chosen_role = _pick_floor_role(
                            slot_seq + created_count,
                            role,
                            all_roles,
                            previous_role_id=prev_role_id,
                        )
                        new_shift = Shift.objects.create(
                            location=location,
                            employee=emp,
                            role=chosen_role,
                            start_time=b_start,
                            end_time=b_end,
                            hourly_rate=emp.default_hourly_rate,
                            is_published=True,
                        )
                        week_shifts.append(new_shift)
                        created_count += 1
                        staff_touched.add(emp.id)
                        rr_cursor = (rr_cursor + offset_idx + 1) % len(staff_qs)
                        placed = True
                        break

                if not placed:
                    unassigned_blocks.append((day, b_start, b_end, b_hrs, slot_seq))

            # Pass 2: Overtime fallback so every shift until closing is covered with balanced morning/total hours
            for day, b_start, b_end, b_hrs, slot_seq in unassigned_blocks:
                placed = False
                morning_slot = _is_morning_block(b_start)

                if morning_slot:
                    ordered_candidates = sorted(
                        enumerate(staff_qs),
                        key=lambda pair: (_emp_morning_count(pair[1].id), _emp_hours(pair[1].id), pair[0]),
                    )
                else:
                    ordered_candidates = sorted(
                        enumerate(staff_qs),
                        key=lambda pair: (_emp_hours(pair[1].id), _emp_morning_count(pair[1].id), pair[0]),
                    )

                for _, emp in ordered_candidates:
                    if not _has_day_conflict(
                        b_start,
                        b_end,
                        week_shifts,
                        employee_id=emp.id,
                        block_same_window_across_staff=False,
                    ):
                        last_emp_shift = max(
                            (s for s in week_shifts if s.employee_id == emp.id),
                            key=lambda x: x.start_time,
                            default=None,
                        )
                        prev_role_id = last_emp_shift.role_id if last_emp_shift else None
                        chosen_role = _pick_floor_role(
                            slot_seq + created_count,
                            role,
                            all_roles,
                            previous_role_id=prev_role_id,
                        )
                        new_shift = Shift.objects.create(
                            location=location,
                            employee=emp,
                            role=chosen_role,
                            start_time=b_start,
                            end_time=b_end,
                            hourly_rate=emp.default_hourly_rate,
                            is_published=True,
                        )
                        week_shifts.append(new_shift)
                        created_count += 1
                        overtime_shifts_count += 1
                        staff_touched.add(emp.id)
                        placed = True
                        break

                if not placed:
                    uncovered_count += 1

            msg = (
                f"Covered {created_count} shifts ({open_time_val}–{close_time_val} across {open_days_count} open days) "
                f"with balanced morning shifts across {len(staff_touched)} floor staff (Menadzer on-call)."
            )
            if overtime_shifts_count:
                msg += f" Assigned {overtime_shifts_count} overtime shift(s) to cover until closing."
            if uncovered_count:
                msg += f" {uncovered_count} block(s) could not be filled due to time overlaps."
            messages.success(request, msg)
            return redirect(
                f"/?week={start_of_week.strftime('%Y-%m-%d')}&open_days={open_days_count}&open_time={open_time_val}&close_time={close_time_val}"
            )

        elif action == 'move_shift':
            shift = get_object_or_404(Shift, id=request.POST.get('shift_id'), location=location)
            target_emp_id = request.POST.get('target_employee_id')
            target_date_str = request.POST.get('target_date')

            target_emp = get_object_or_404(
                EmployeeProfile,
                id=target_emp_id,
                organization=location.organization,
            )
            try:
                target_date = datetime.strptime(target_date_str, "%Y-%m-%d").date()
            except (TypeError, ValueError):
                messages.error(request, "Invalid target date for shift move.")
                return redirect(
                    f"/?week={start_of_week.strftime('%Y-%m-%d')}&open_days={open_days_count}&open_time={open_time_val}&close_time={close_time_val}"
                )

            local_start = timezone.localtime(shift.start_time)
            duration = shift.end_time - shift.start_time
            new_start = timezone.make_aware(datetime.combine(target_date, local_start.time()))
            new_end = new_start + duration

            nearby_shifts = Shift.objects.filter(
                location=location,
                start_time__date__gte=target_date - timedelta(days=1),
                start_time__date__lte=target_date + timedelta(days=1),
            ).exclude(id=shift.id)

            if _has_day_conflict(
                new_start,
                new_end,
                nearby_shifts,
                employee_id=target_emp.id,
                block_same_window_across_staff=False,
            ):
                messages.error(
                    request,
                    f"Cannot move shift: {target_emp.user.username} already has an overlapping shift on {target_date:%b %d}.",
                )
                return redirect(
                    f"/?week={start_of_week.strftime('%Y-%m-%d')}&open_days={open_days_count}&open_time={open_time_val}&close_time={close_time_val}"
                )

            shift.employee = target_emp
            shift.start_time = new_start
            shift.end_time = new_end
            shift.hourly_rate = target_emp.default_hourly_rate
            shift.save()

            emp_label = target_emp.user.get_full_name() or target_emp.user.username
            messages.success(
                request,
                f"Moved shift to {emp_label} on {target_date:%b %d}.",
            )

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

            if employee:
                nearby_shifts = Shift.objects.filter(
                    location=location,
                    start_time__date__gte=start_dt.date() - timedelta(days=1),
                    start_time__date__lte=start_dt.date() + timedelta(days=1),
                )
                if _has_day_conflict(
                    start_dt,
                    end_dt,
                    nearby_shifts,
                    employee_id=employee.id,
                    block_same_window_across_staff=False,
                ):
                    messages.error(
                        request,
                        f"{employee.user.username} already has an overlapping shift on {start_dt:%b %d}.",
                    )
                    return redirect(
                        f"/?week={start_of_week.strftime('%Y-%m-%d')}&open_days={open_days_count}&open_time={open_time_val}&close_time={close_time_val}"
                    )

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

        return redirect(
            f"/?week={start_of_week.strftime('%Y-%m-%d')}&open_days={open_days_count}&open_time={open_time_val}&close_time={close_time_val}"
        )

    employees = EmployeeProfile.objects.filter(organization=location.organization).select_related('user')
    roles = Role.objects.filter(organization=location.organization)
    shifts = list(
        Shift.objects.filter(
            location=location,
            start_time__date__gte=week_days[0],
            start_time__date__lte=week_days[-1],
        ).select_related('employee__user', 'role')
    )

    for s in shifts:
        s.interval_band = _classify_shift_interval(
            s.start_time, s.end_time, close_time_obj=parsed_close_for_display
        )

    schedule_rows = []
    for emp in employees:
        emp_shifts = [s for s in shifts if s.employee_id == emp.id]
        total_hours = sum(s.scheduled_hours for s in emp_shifts)
        morning_shifts = sum(1 for s in emp_shifts if timezone.localtime(s.start_time).hour < 12)
        days_cells = []
        for day in week_days:
            day_shifts = [s for s in emp_shifts if timezone.localtime(s.start_time).date() == day]
            days_cells.append({
                'date': day,
                'shifts': day_shifts,
                'is_open': day in open_days_set,
            })
        schedule_rows.append({
            'employee': emp,
            'total_hours': round(total_hours, 1),
            'morning_shifts': morning_shifts,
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
        'open_days_count': open_days_count,
        'open_days_set': open_days_set,
        'open_time_val': open_time_val,
        'close_time_val': close_time_val,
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