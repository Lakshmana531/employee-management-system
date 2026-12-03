"""
Leave & Time-Off Service Module
Encapsulates state machine business logic, request validation,
and status transitions for employee time-off requests.
"""
import logging
import math
from datetime import datetime, date
from db import get_db_cursor, DatabaseError

logger = logging.getLogger(__name__)

VALID_LEAVE_TYPES = [
    'Annual Leave',
    'Sick Leave',
    'Casual Leave',
    'Parental Leave',
    'Bereavement Leave',
    'Unpaid Leave'
]

VALID_STATUSES = ['Pending', 'Approved', 'Rejected', 'Cancelled']


def calculate_business_days(start_dt, end_dt):
    """Calculates inclusive calendar days between two dates."""
    delta = (end_dt - start_dt).days + 1
    return max(1, delta)


def get_leave_stats():
    """
    Computes key workforce time-off KPIs for the leave dashboard:
    - Pending requests awaiting action
    - Approved requests
    - Rejected requests
    - Active staff currently on leave today
    """
    today_str = date.today().isoformat()
    stats = {
        'pending_count': 0,
        'approved_count': 0,
        'rejected_count': 0,
        'currently_on_leave': 0,
        'total_requests': 0
    }

    try:
        with get_db_cursor() as cursor:
            # 1. Status counts
            cursor.execute("""
                SELECT 
                    COUNT(*) AS total_requests,
                    COALESCE(SUM(CASE WHEN status = 'Pending' THEN 1 ELSE 0 END), 0) AS pending_count,
                    COALESCE(SUM(CASE WHEN status = 'Approved' THEN 1 ELSE 0 END), 0) AS approved_count,
                    COALESCE(SUM(CASE WHEN status = 'Rejected' THEN 1 ELSE 0 END), 0) AS rejected_count
                FROM leave_requests
            """)
            row = cursor.fetchone()
            if row:
                stats['total_requests'] = int(row.get('total_requests') or 0)
                stats['pending_count'] = int(row.get('pending_count') or 0)
                stats['approved_count'] = int(row.get('approved_count') or 0)
                stats['rejected_count'] = int(row.get('rejected_count') or 0)

            # 2. Employees on leave today
            cursor.execute("""
                SELECT COUNT(DISTINCT employee_id) AS on_leave_count
                FROM leave_requests
                WHERE status = 'Approved'
                  AND start_date <= %s
                  AND end_date >= %s
            """, [today_str, today_str])
            leave_row = cursor.fetchone()
            stats['currently_on_leave'] = int(leave_row.get('on_leave_count') or 0) if leave_row else 0

    except Exception as e:
        logger.warning("Could not compute leave stats: %s", e)

    return stats


def get_leave_requests(status=None, employee_id=None, page=1, per_page=15):
    """
    Retrieves a paginated list of leave requests joined with employee and department metadata.
    """
    page = max(1, int(page or 1))
    per_page = max(1, min(100, int(per_page or 15)))
    offset = (page - 1) * per_page

    where_clauses = []
    params = []

    if status and status in VALID_STATUSES:
        where_clauses.append("lr.status = %s")
        params.append(status)

    if employee_id:
        where_clauses.append("lr.employee_id = %s")
        params.append(int(employee_id))

    where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""

    count_sql = f"""
        SELECT COUNT(*) AS total
        FROM leave_requests lr
        {where_sql}
    """

    data_sql = f"""
        SELECT lr.id, lr.employee_id, lr.leave_type, lr.start_date, lr.end_date,
               lr.days_count, lr.reason, lr.status, lr.reviewed_by, lr.review_comment,
               lr.reviewed_at, lr.created_at,
               e.full_name AS employee_name, e.email AS employee_email, e.job_title,
               COALESCE(d.name, 'Unassigned') AS department_name
        FROM leave_requests lr
        JOIN employees e ON lr.employee_id = e.id
        LEFT JOIN departments d ON e.department_id = d.id
        {where_sql}
        ORDER BY 
            CASE WHEN lr.status = 'Pending' THEN 1 ELSE 2 END,
            lr.created_at DESC, lr.id DESC
        LIMIT %s OFFSET %s
    """

    try:
        with get_db_cursor() as cursor:
            cursor.execute(count_sql, params)
            count_res = cursor.fetchone()
            total = count_res['total'] if count_res else 0

            data_params = list(params) + [per_page, offset]
            cursor.execute(data_sql, data_params)
            requests_list = cursor.fetchall() or []
    except Exception as e:
        logger.error("Error retrieving leave requests: %s", e)
        requests_list = []
        total = 0

    total_pages = math.ceil(total / per_page) if total > 0 else 1

    return {
        'requests': requests_list,
        'total': total,
        'page': page,
        'per_page': per_page,
        'total_pages': total_pages,
        'has_prev': page > 1,
        'has_next': page < total_pages,
        'prev_num': page - 1 if page > 1 else None,
        'next_num': page + 1 if page < total_pages else None,
    }


def get_leave_by_id(leave_id):
    """Fetches a single leave request with full employee and department details."""
    sql = """
        SELECT lr.id, lr.employee_id, lr.leave_type, lr.start_date, lr.end_date,
               lr.days_count, lr.reason, lr.status, lr.reviewed_by, lr.review_comment,
               lr.reviewed_at, lr.created_at,
               e.full_name AS employee_name, e.email AS employee_email, e.job_title,
               COALESCE(d.name, 'Unassigned') AS department_name
        FROM leave_requests lr
        JOIN employees e ON lr.employee_id = e.id
        LEFT JOIN departments d ON e.department_id = d.id
        WHERE lr.id = %s
    """
    with get_db_cursor() as cursor:
        cursor.execute(sql, [leave_id])
        return cursor.fetchone()


def submit_leave_request(employee_id, leave_type, start_date_str, end_date_str, reason):
    """
    Validates and submits a new employee time-off request in 'Pending' state.
    Returns:
        tuple (bool success, int new_id_or_none, dict errors)
    """
    errors = {}

    if not employee_id:
        errors['employee_id'] = "Employee selection is required."

    if not leave_type or leave_type not in VALID_LEAVE_TYPES:
        errors['leave_type'] = f"Select a valid leave category ({', '.join(VALID_LEAVE_TYPES[:3])}...)."

    if not reason or len(reason.strip()) < 5:
        errors['reason'] = "A reason for leave is required (minimum 5 characters)."

    start_dt = None
    end_dt = None

    if not start_date_str:
        errors['start_date'] = "Start date is required."
    else:
        try:
            start_dt = datetime.strptime(start_date_str.strip(), '%Y-%m-%d').date()
        except ValueError:
            errors['start_date'] = "Start date must be in YYYY-MM-DD format."

    if not end_date_str:
        errors['end_date'] = "End date is required."
    else:
        try:
            end_dt = datetime.strptime(end_date_str.strip(), '%Y-%m-%d').date()
        except ValueError:
            errors['end_date'] = "End date must be in YYYY-MM-DD format."

    if start_dt and end_dt:
        if end_dt < start_dt:
            errors['end_date'] = "End date cannot be earlier than start date."

    if errors:
        return False, None, errors

    days_count = calculate_business_days(start_dt, end_dt)

    sql = """
        INSERT INTO leave_requests 
        (employee_id, leave_type, start_date, end_date, days_count, reason, status)
        VALUES (%s, %s, %s, %s, %s, %s, 'Pending')
    """
    params = [
        int(employee_id),
        leave_type,
        start_dt.isoformat(),
        end_dt.isoformat(),
        days_count,
        reason.strip()
    ]

    try:
        with get_db_cursor(commit=True) as cursor:
            cursor.execute(sql, params)
            new_id = cursor.lastrowid
            return True, new_id, None
    except DatabaseError as e:
        logger.error("Failed to submit leave request: %s", e)
        return False, None, {'general': f"Database error: {e}"}


def review_leave_request(leave_id, new_status, review_comment=None, reviewer_name="System Administrator"):
    """
    State machine transition for leave requests:
    Only requests in 'Pending' state can be transitioned to 'Approved' or 'Rejected'.
    Returns:
        tuple (bool success, str error_message_or_none)
    """
    if new_status not in ('Approved', 'Rejected'):
        return False, "Invalid review status. Must be 'Approved' or 'Rejected'."

    leave = get_leave_by_id(leave_id)
    if not leave:
        return False, "Leave request not found."

    if leave['status'] != 'Pending':
        return False, f"Cannot review request: it is already in '{leave['status']}' status."

    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    comment = (review_comment or '').strip() or None

    sql = """
        UPDATE leave_requests
        SET status = %s, reviewed_by = %s, review_comment = %s, reviewed_at = %s
        WHERE id = %s
    """
    params = [new_status, reviewer_name, comment, now_str, leave_id]

    try:
        with get_db_cursor(commit=True) as cursor:
            cursor.execute(sql, params)
            return True, None
    except DatabaseError as e:
        logger.error("Failed to review leave request #%s: %s", leave_id, e)
        return False, str(e)


def get_employee_leave_history(employee_id, limit=5):
    """Retrieves recent leave history for an individual employee."""
    sql = """
        SELECT id, leave_type, start_date, end_date, days_count, reason,
               status, reviewed_by, review_comment, reviewed_at, created_at
        FROM leave_requests
        WHERE employee_id = %s
        ORDER BY created_at DESC, id DESC
        LIMIT %s
    """
    try:
        with get_db_cursor() as cursor:
            cursor.execute(sql, [int(employee_id), limit])
            return cursor.fetchall() or []
    except Exception as e:
        logger.warning("Could not fetch leave history for employee #%s: %s", employee_id, e)
        return []
