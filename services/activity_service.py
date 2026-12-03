"""
Activity & Audit Service Module
Provides governance, traceability, and action logging for administrator events.
"""
import logging
from flask import has_request_context, session
from db import get_db_cursor, DatabaseError

logger = logging.getLogger(__name__)


def log_activity(action, resource_type, resource_id=None, details="", user_id=None, admin_name=None):
    """
    Safely records an administrative audit event into the activity_logs table.
    """
    try:
        # Fall back to session user if inside request context
        if has_request_context():
            if user_id is None:
                user_id = session.get('user_id')
            if not admin_name:
                admin_name = session.get('full_name') or session.get('username')

        user_id = user_id or 1
        admin_name = admin_name or 'System Administrator'

        sql = """
            INSERT INTO activity_logs (user_id, admin_name, action, resource_type, resource_id, details)
            VALUES (%s, %s, %s, %s, %s, %s)
        """
        params = [user_id, admin_name, action, resource_type, resource_id, details]
        with get_db_cursor(commit=True) as cursor:
            cursor.execute(sql, params)
        return True
    except Exception as e:
        logger.warning("Failed to record activity log [%s]: %s", action, e)
        return False


def get_recent_activities(limit=8):
    """
    Retrieves the most recent activities for the executive dashboard timeline.
    """
    sql = """
        SELECT id, user_id, admin_name, action, resource_type, resource_id, details, created_at
        FROM activity_logs
        ORDER BY created_at DESC, id DESC
        LIMIT %s
    """
    try:
        with get_db_cursor() as cursor:
            cursor.execute(sql, [limit])
            return cursor.fetchall() or []
    except Exception as e:
        logger.warning("Could not fetch recent activities: %s", e)
        return []


def get_activities(action_filter=None, page=1, per_page=20):
    """
    Retrieves a paginated list of audit logs with optional action filtering.
    """
    page = max(1, int(page or 1))
    per_page = max(1, min(100, int(per_page or 20)))
    offset = (page - 1) * per_page

    where_clauses = []
    params = []

    if action_filter:
        where_clauses.append("action = %s")
        params.append(action_filter)

    where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""

    count_sql = f"SELECT COUNT(*) AS total FROM activity_logs {where_sql}"
    data_sql = f"""
        SELECT id, user_id, admin_name, action, resource_type, resource_id, details, created_at
        FROM activity_logs
        {where_sql}
        ORDER BY created_at DESC, id DESC
        LIMIT %s OFFSET %s
    """

    try:
        with get_db_cursor() as cursor:
            cursor.execute(count_sql, params)
            count_res = cursor.fetchone()
            total = count_res['total'] if count_res else 0

            data_params = list(params) + [per_page, offset]
            cursor.execute(data_sql, data_params)
            activities = cursor.fetchall() or []
    except Exception as e:
        logger.warning("Could not query activity logs: %s", e)
        activities = []
        total = 0

    import math
    total_pages = math.ceil(total / per_page) if total > 0 else 1

    return {
        'activities': activities,
        'total': total,
        'page': page,
        'per_page': per_page,
        'total_pages': total_pages,
        'has_prev': page > 1,
        'has_next': page < total_pages,
        'prev_num': page - 1 if page > 1 else None,
        'next_num': page + 1 if page < total_pages else None,
    }
