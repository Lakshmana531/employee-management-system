"""
Employee Management Blueprint
Handles employee CRUD workflows, search, filtering, sorting, pagination,
status toggling, and bulk CSV importing.
"""
import csv
import io
from flask import (
    Blueprint, render_template, request, redirect, url_for, flash,
    current_app, abort, Response
)
from routes.auth import login_required
from services.employee_service import (
    get_employees, get_employee_by_id, create_employee,
    update_employee, delete_employee
)
from services.department_service import get_all_departments
from services.activity_service import log_activity
from services.leave_service import get_employee_leave_history

employees_bp = Blueprint('employees', __name__, url_prefix='/employees')


@employees_bp.route('')
@employees_bp.route('/')
@login_required
def list_employees():
    """Renders the employee roster with server-side search, filtering, sorting, and pagination."""
    search = request.args.get('search', '').strip()
    dept_id = request.args.get('department', '').strip()
    status = request.args.get('status', '').strip()
    start_date = request.args.get('start_date', '').strip()
    end_date = request.args.get('end_date', '').strip()
    sort_by = request.args.get('sort_by', 'id').strip()
    sort_order = request.args.get('sort_order', 'desc').strip()
    page = request.args.get('page', 1, type=int)
    per_page = request.args.get('per_page', current_app.config.get('ITEMS_PER_PAGE', 10), type=int)

    pagination = get_employees(
        search=search,
        department_id=dept_id,
        status=status,
        start_date=start_date,
        end_date=end_date,
        sort_by=sort_by,
        sort_order=sort_order,
        page=page,
        per_page=per_page
    )

    departments = get_all_departments()

    return render_template(
        'employees/list.html',
        employees=pagination['employees'],
        pagination=pagination,
        departments=departments,
        current_search=search,
        current_dept=dept_id,
        current_status=status,
        current_start_date=start_date,
        current_end_date=end_date,
        current_sort_by=sort_by,
        current_sort_order=sort_order,
        currency_symbol=current_app.config.get('CURRENCY_SYMBOL', '$')
    )


@employees_bp.route('/<int:emp_id>')
@login_required
def detail(emp_id):
    """Displays comprehensive profile information for a specific employee."""
    employee = get_employee_by_id(emp_id)
    if not employee:
        return render_template(
            'errors/404.html',
            resource_name="Employee",
            message=f"No employee found with ID #{emp_id}."
        ), 404

    leave_history = get_employee_leave_history(emp_id)

    return render_template(
        'employees/detail.html',
        employee=employee,
        leave_history=leave_history,
        currency_symbol=current_app.config.get('CURRENCY_SYMBOL', '$')
    )


@employees_bp.route('/add', methods=['GET', 'POST'])
@login_required
def add():
    """Renders registration form and processes new employee creation."""
    if request.method == 'POST':
        form_data = {
            'full_name': request.form.get('full_name', '').strip(),
            'email': request.form.get('email', '').strip(),
            'phone': request.form.get('phone', '').strip(),
            'department_id': request.form.get('department_id', '').strip(),
            'job_title': request.form.get('job_title', '').strip(),
            'joining_date': request.form.get('joining_date', '').strip(),
            'salary': request.form.get('salary', '').strip(),
            'status': request.form.get('status', 'Active').strip(),
            'address': request.form.get('address', '').strip(),
        }

        success, new_id, errors = create_employee(form_data)
        if success:
            log_activity(
                "CREATE", "Employee", new_id,
                f"Registered employee '{form_data['full_name']}' ({form_data['job_title']})"
            )
            flash(f"Employee '{form_data['full_name']}' registered successfully!", "success")
            return redirect(url_for('employees.detail', emp_id=new_id))

        departments = get_all_departments()
        flash("Please resolve the validation errors highlighted below.", "danger")
        return render_template(
            'employees/add.html',
            departments=departments,
            form=form_data,
            errors=errors or {}
        )

    # Empty form for GET
    departments = get_all_departments()
    return render_template(
        'employees/add.html',
        departments=departments,
        form={'status': 'Active'},
        errors={}
    )


@employees_bp.route('/<int:emp_id>/edit', methods=['GET', 'POST'])
@login_required
def edit(emp_id):
    """Loads existing record, renders edit form, and saves verified updates."""
    employee = get_employee_by_id(emp_id)
    if not employee:
        return render_template(
            'errors/404.html',
            resource_name="Employee",
            message=f"No employee found with ID #{emp_id}."
        ), 404

    if request.method == 'POST':
        form_data = {
            'full_name': request.form.get('full_name', '').strip(),
            'email': request.form.get('email', '').strip(),
            'phone': request.form.get('phone', '').strip(),
            'department_id': request.form.get('department_id', '').strip(),
            'job_title': request.form.get('job_title', '').strip(),
            'joining_date': request.form.get('joining_date', '').strip(),
            'salary': request.form.get('salary', '').strip(),
            'status': request.form.get('status', 'Active').strip(),
            'address': request.form.get('address', '').strip(),
        }

        success, errors = update_employee(emp_id, form_data)
        if success:
            log_activity(
                "UPDATE", "Employee", emp_id,
                f"Updated record for '{form_data['full_name']}'"
            )
            flash(f"Employee '{form_data['full_name']}' updated successfully!", "success")
            return redirect(url_for('employees.detail', emp_id=emp_id))

        departments = get_all_departments()
        flash("Please resolve the validation errors highlighted below.", "danger")
        form_data['id'] = emp_id
        return render_template(
            'employees/edit.html',
            employee=employee,
            departments=departments,
            form=form_data,
            errors=errors or {}
        )

    # Prepopulate form with existing values for GET
    departments = get_all_departments()
    initial_form = {
        'id': employee['id'],
        'full_name': employee['full_name'],
        'email': employee['email'],
        'phone': employee['phone'] or '',
        'department_id': str(employee['department_id'] or ''),
        'job_title': employee['job_title'],
        'joining_date': str(employee['joining_date']),
        'salary': str(employee['salary']),
        'status': employee['status'],
        'address': employee['address'] or '',
    }

    return render_template(
        'employees/edit.html',
        employee=employee,
        departments=departments,
        form=initial_form,
        errors={}
    )


@employees_bp.route('/<int:emp_id>/toggle-status', methods=['POST'])
@login_required
def toggle_status(emp_id):
    """Toggles an employee's employment status between Active and Inactive."""
    employee = get_employee_by_id(emp_id)
    if not employee:
        flash("Employee not found.", "warning")
        return redirect(url_for('employees.list_employees'))

    new_status = 'Inactive' if employee['status'] == 'Active' else 'Active'
    update_data = {
        'full_name': employee['full_name'],
        'email': employee['email'],
        'phone': employee['phone'] or '',
        'department_id': employee['department_id'],
        'job_title': employee['job_title'],
        'joining_date': str(employee['joining_date']),
        'salary': str(employee['salary']),
        'status': new_status,
        'address': employee['address'] or '',
    }

    success, errors = update_employee(emp_id, update_data)
    if success:
        log_activity(
            "STATUS_CHANGE", "Employee", emp_id,
            f"Changed status for '{employee['full_name']}' to '{new_status}'"
        )
        flash(f"Status for '{employee['full_name']}' changed to {new_status}.", "success")
    else:
        flash("Could not update employee status.", "danger")

    # Redirect to referrer if available, else employee detail
    ref = request.referrer
    if ref and ('/employees' in ref):
        return redirect(ref)
    return redirect(url_for('employees.detail', emp_id=emp_id))


@employees_bp.route('/<int:emp_id>/delete', methods=['POST'])
@login_required
def delete(emp_id):
    """Deletes an employee record and redirects back to roster."""
    employee = get_employee_by_id(emp_id)
    if not employee:
        flash("Employee not found.", "warning")
        return redirect(url_for('employees.list_employees'))

    name = employee['full_name']
    if delete_employee(emp_id):
        log_activity("DELETE", "Employee", emp_id, f"Deleted employee record '{name}' (ID #{emp_id})")
        flash(f"Employee '{name}' (ID #{emp_id}) was successfully deleted.", "success")
    else:
        flash(f"Failed to delete employee '{name}'.", "danger")

    return redirect(url_for('employees.list_employees'))


@employees_bp.route('/import', methods=['GET', 'POST'])
@login_required
def import_csv():
    """Handles bulk employee CSV upload, parsing, validation, and batch creation."""
    if request.method == 'POST':
        if 'csv_file' not in request.files:
            flash("No file was uploaded.", "danger")
            return redirect(request.url)

        file = request.files['csv_file']
        if file.filename == '':
            flash("Please select a CSV file to upload.", "warning")
            return redirect(request.url)

        if not file.filename.lower().endswith('.csv'):
            flash("Only .csv files are supported.", "danger")
            return redirect(request.url)

        try:
            # Read and decode CSV content
            stream = io.StringIO(file.stream.read().decode("utf-8-sig"), newline=None)
            reader = csv.DictReader(stream)

            # Map department names to IDs
            departments = get_all_departments()
            dept_map = {d['name'].lower(): d['id'] for d in departments}

            imported_count = 0
            skipped_count = 0
            row_errors = []

            for row_num, row in enumerate(reader, start=2):
                # Normalize keys (strip whitespace, lowercase)
                clean_row = {k.strip().lower(): (v or '').strip() for k, v in row.items() if k}

                full_name = clean_row.get('full_name') or clean_row.get('name', '')
                email = clean_row.get('email', '')
                phone = clean_row.get('phone', '')
                dept_name = clean_row.get('department') or clean_row.get('dept_name', '')
                job_title = clean_row.get('job_title') or clean_row.get('role', '')
                joining_date = clean_row.get('joining_date') or clean_row.get('date_joined', '')
                salary = clean_row.get('salary') or clean_row.get('compensation', '')
                status = clean_row.get('status', 'Active').capitalize()
                address = clean_row.get('address', '')

                if not full_name or not email or not job_title or not salary:
                    row_errors.append(f"Row {row_num}: Missing required fields (Name, Email, Job Title, or Salary).")
                    skipped_count += 1
                    continue

                # Resolve department ID
                dept_id = dept_map.get(dept_name.lower()) if dept_name else None

                # Build data payload
                emp_data = {
                    'full_name': full_name,
                    'email': email,
                    'phone': phone,
                    'department_id': dept_id,
                    'job_title': job_title,
                    'joining_date': joining_date,
                    'salary': salary,
                    'status': status if status in ('Active', 'Inactive') else 'Active',
                    'address': address
                }

                success, new_id, errs = create_employee(emp_data)
                if success:
                    imported_count += 1
                else:
                    err_msg = ", ".join(errs.values()) if isinstance(errs, dict) else str(errs)
                    row_errors.append(f"Row {row_num} ({full_name}): {err_msg}")
                    skipped_count += 1

            # Log bulk import
            log_activity(
                "IMPORT", "Employee", None,
                f"Bulk imported {imported_count} employees from CSV ({skipped_count} skipped/errors)"
            )

            if imported_count > 0:
                flash(f"Successfully imported {imported_count} employee(s)!", "success")
            if skipped_count > 0:
                flash(f"{skipped_count} row(s) could not be imported. Review details below.", "warning")

            return render_template(
                'employees/import.html',
                imported=imported_count,
                skipped=skipped_count,
                row_errors=row_errors[:20]  # Show top 20 errors
            )

        except Exception as e:
            flash(f"Error reading CSV file: {e}", "danger")
            return redirect(request.url)

    return render_template('employees/import.html', imported=None)


@employees_bp.route('/import/template')
@login_required
def download_template():
    """Generates and streams a starter CSV import template."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        'full_name', 'email', 'phone', 'department',
        'job_title', 'joining_date', 'salary', 'status', 'address'
    ])
    # Sample rows
    writer.writerow([
        'Alice Walker', 'alice.walker@example.com', '+1 (555) 123-9999', 'Engineering',
        'Senior QA Engineer', '2026-01-15', '88000', 'Active', '123 Tech Drive, Austin, TX'
    ])
    writer.writerow([
        'Brian Miller', 'brian.miller@example.com', '+1 (555) 456-8888', 'Marketing',
        'Brand Strategist', '2026-03-01', '72000', 'Active', '456 Creative Way, New York, NY'
    ])

    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment;filename=employee_import_template.csv"}
    )
