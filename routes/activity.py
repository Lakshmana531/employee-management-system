"""
Activity & Audit Logs Blueprint
Displays administrator actions, system events, and security audit trail.
"""
from flask import Blueprint, render_template, request
from routes.auth import login_required
from services.activity_service import get_activities

activity_bp = Blueprint('activity', __name__, url_prefix='/activity')


@activity_bp.route('')
@activity_bp.route('/')
@login_required
def index():
    """Renders paginated activity audit logs with optional filter by action."""
    action_filter = request.args.get('action', '').strip() or None
    page = request.args.get('page', 1, type=int)

    pagination = get_activities(action_filter=action_filter, page=page, per_page=20)

    action_types = ['LOGIN', 'LOGOUT', 'CREATE', 'UPDATE', 'DELETE', 'STATUS_CHANGE', 'IMPORT']

    return render_template(
        'activity/index.html',
        activities=pagination['activities'],
        pagination=pagination,
        action_filter=action_filter or '',
        action_types=action_types
    )
