"""
Unit and Integration Tests for New Features:
- Audit & Activity Logging
- Quick Status Toggle
- Bulk CSV Employee Import
"""
import io
from unittest.mock import patch, MagicMock
from decimal import Decimal


def test_activity_logging_and_retrieval(app):
    """Verify that events are properly recorded and retrieved via activity service."""
    with app.app_context():
        from services.activity_service import log_activity, get_recent_activities, get_activities
        
        success = log_activity("CREATE", "Employee", 999, "Registered employee unit test", admin_name="Tester")
        assert success is True

        recent = get_recent_activities(limit=5)
        assert len(recent) > 0
        latest = recent[0]
        assert latest['action'] == "CREATE"
        assert "unit test" in latest['details']

        paginated = get_activities(action_filter="CREATE", page=1, per_page=10)
        assert paginated['total'] >= 1
        assert any(a['resource_id'] == 999 for a in paginated['activities'])


def test_activity_route_protected(client):
    """Verify that /activity redirects unauthenticated users."""
    response = client.get('/activity', follow_redirects=False)
    assert response.status_code == 302
    assert '/login' in response.headers['Location']


def test_activity_route_renders_for_auth_client(auth_client):
    """Verify that /activity renders correctly for authenticated administrator."""
    response = auth_client.get('/activity')
    assert response.status_code == 200
    assert b"System Audit Trail" in response.data or b"Event Logs" in response.data


def test_employee_toggle_status_route(auth_client):
    """Verify that toggle-status route flips status and redirects."""
    mock_emp = {
        'id': 10,
        'full_name': 'Test Person',
        'email': 'tp@example.com',
        'phone': '1234567890',
        'department_id': 1,
        'job_title': 'Developer',
        'joining_date': '2026-01-01',
        'salary': Decimal('90000'),
        'status': 'Active',
        'address': 'Test Street'
    }

    with patch('routes.employees.get_employee_by_id', return_value=mock_emp), \
         patch('routes.employees.update_employee', return_value=(True, None)), \
         patch('routes.employees.log_activity') as mock_log:
        
        response = auth_client.post('/employees/10/toggle-status', follow_redirects=False)
        assert response.status_code == 302
        assert mock_log.called


def test_download_csv_template(auth_client):
    """Verify that the CSV import template is downloaded with proper headers."""
    response = auth_client.get('/employees/import/template')
    assert response.status_code == 200
    assert response.headers['Content-Type'].startswith('text/csv')
    assert b"full_name,email,phone,department,job_title,joining_date,salary,status,address" in response.data


def test_csv_import_success(auth_client):
    """Verify that valid CSV uploads process cleanly and call create_employee."""
    csv_content = (
        "full_name,email,phone,department,job_title,joining_date,salary,status,address\n"
        "Robert Frost,rfrost@example.com,555-0101,Engineering,Architect,2026-02-01,110000,Active,Vermont\n"
    )

    with patch('routes.employees.get_all_departments', return_value=[{'id': 1, 'name': 'Engineering'}]), \
         patch('routes.employees.create_employee', return_value=(True, 201, None)) as mock_create:

        data = {
            'csv_file': (io.BytesIO(csv_content.encode('utf-8')), 'test_employees.csv')
        }
        response = auth_client.post('/employees/import', data=data, content_type='multipart/form-data', follow_redirects=True)
        assert response.status_code == 200
        assert mock_create.called
        assert b"Successfully imported 1 employee(s)" in response.data
