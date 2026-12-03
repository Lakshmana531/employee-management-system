"""
Automated Unit and Integration Tests for Leave Management:
- Leave request validation & state machine transitions
- Workforce time-off KPIs
- Route accessibility and manager review workflow
"""
import pytest
from datetime import date, timedelta
from services.leave_service import (
    submit_leave_request, review_leave_request,
    get_leave_by_id, get_leave_stats, get_leave_requests,
    calculate_business_days
)


def test_calculate_business_days():
    """Verify that day span is calculated inclusively."""
    d1 = date(2026, 5, 1)
    d2 = date(2026, 5, 5)
    assert calculate_business_days(d1, d2) == 5
    assert calculate_business_days(d1, d1) == 1


def test_submit_leave_request_validation(app):
    """Verify server-side validation on leave requests."""
    with app.app_context():
        # Missing employee
        ok, lid, errs = submit_leave_request(None, 'Annual Leave', '2026-06-01', '2026-06-05', 'Vacation')
        assert ok is False
        assert 'employee_id' in errs

        # End date before start date
        ok, lid, errs = submit_leave_request(1, 'Annual Leave', '2026-06-10', '2026-06-05', 'Trip')
        assert ok is False
        assert 'end_date' in errs

        # Invalid category
        ok, lid, errs = submit_leave_request(1, 'InvalidCategory', '2026-06-01', '2026-06-05', 'Reason')
        assert ok is False
        assert 'leave_type' in errs


def test_submit_and_review_leave_workflow(app):
    """Verify complete lifecycle: Submit (Pending) -> Review (Approved)."""
    with app.app_context():
        today = date.today()
        sdate = (today + timedelta(days=20)).isoformat()
        edate = (today + timedelta(days=24)).isoformat()

        # 1. Submit
        ok, new_id, errs = submit_leave_request(
            employee_id=1,
            leave_type='Annual Leave',
            start_date_str=sdate,
            end_date_str=edate,
            reason='Automated pytest annual holiday leave request'
        )
        assert ok is True
        assert new_id is not None

        # Check status is Pending
        req = get_leave_by_id(new_id)
        assert req is not None
        assert req['status'] == 'Pending'
        assert req['days_count'] == 5

        # 2. Approve
        success, err = review_leave_request(new_id, 'Approved', review_comment='Approved by pytest', reviewer_name='Test Admin')
        assert success is True

        updated_req = get_leave_by_id(new_id)
        assert updated_req['status'] == 'Approved'
        assert updated_req['reviewed_by'] == 'Test Admin'
        assert updated_req['review_comment'] == 'Approved by pytest'

        # 3. Cannot re-review already finalized request
        re_review, err2 = review_leave_request(new_id, 'Rejected')
        assert re_review is False
        assert "already in 'Approved' status" in err2


def test_leave_routes_protected(client):
    """Verify that unauthenticated users are redirected to login."""
    res = client.get('/leave', follow_redirects=False)
    assert res.status_code == 302
    assert '/login' in res.headers['Location']


def test_leave_list_renders_for_auth_client(auth_client):
    """Verify that authenticated users can view the time-off hub."""
    res = auth_client.get('/leave')
    assert res.status_code == 200
    assert b"Time-Off" in res.data or b"Leave Requests" in res.data
