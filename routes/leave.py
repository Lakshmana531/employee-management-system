"""
Leave & Time-Off Management Blueprint
Coordinates employee leave applications, supervisor approvals/rejections,
workforce capacity metrics, and audit tracking.
"""
from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from routes.auth import login_required
from services.leave_service import (
    get_leave_requests, get_leave_stats, get_leave_by_id,
    submit_leave_request, review_leave_request, VALID_LEAVE_TYPES
)
from services.employee_service import get_employees
from services.activity_service import log_activity

leave_bp = Blueprint('leave', __name__, url_prefix='/leave')


@leave_bp.route('')
@leave_bp.route('/')
@login_required
def index():
    """Renders all leave requests with filter tabs and KPI metrics."""
    status_filter = request.args.get('status', '').strip() or None
    page = request.args.get('page', 1, type=int)

    pagination = get_leave_requests(status=status_filter, page=page, per_page=15)
    stats = get_leave_stats()

    return render_template(
        'leave/list.html',
        requests=pagination['requests'],
        pagination=pagination,
        stats=stats,
        current_status=status_filter or 'All'
    )


@leave_bp.route('/request', methods=['GET', 'POST'])
@login_required
def request_leave():
    """Form to submit a new time-off request for an employee."""
    if request.method == 'POST':
        emp_id = request.form.get('employee_id', '').strip()
        leave_type = request.form.get('leave_type', '').strip()
        start_date = request.form.get('start_date', '').strip()
        end_date = request.form.get('end_date', '').strip()
        reason = request.form.get('reason', '').strip()

        success, new_id, errors = submit_leave_request(emp_id, leave_type, start_date, end_date, reason)
        if success:
            log_activity(
                "CREATE", "LeaveRequest", new_id,
                f"Submitted {leave_type} request for employee #{emp_id} ({start_date} to {end_date})"
            )
            flash("Leave request submitted successfully and is awaiting review.", "success")
            return redirect(url_for('leave.index'))

        flash("Please resolve the errors below.", "danger")
        all_emp_res = get_employees(per_page=1000)
        return render_template(
            'leave/request.html',
            employees=all_emp_res['employees'],
            leave_types=VALID_LEAVE_TYPES,
            form=request.form,
            errors=errors
        )

    all_emp_res = get_employees(per_page=1000)
    return render_template(
        'leave/request.html',
        employees=all_emp_res['employees'],
        leave_types=VALID_LEAVE_TYPES,
        form={},
        errors={}
    )


@leave_bp.route('/<int:leave_id>/review', methods=['POST'])
@login_required
def review(leave_id):
    """Processes manager review action: Approved or Rejected."""
    action = request.form.get('action', '').capitalize()
    comment = request.form.get('review_comment', '').strip()

    admin_name = session.get('full_name') or session.get('username') or 'System Administrator'

    success, err = review_leave_request(
        leave_id=leave_id,
        new_status=action,
        review_comment=comment,
        reviewer_name=admin_name
    )

    if success:
        log_activity(
            "UPDATE", "LeaveRequest", leave_id,
            f"Review outcome: marked as '{action}' by {admin_name}."
        )
        flash(f"Leave request #{leave_id} has been marked as {action}.", "success")
    else:
        flash(f"Review error: {err}", "danger")

    return redirect(url_for('leave.index'))
