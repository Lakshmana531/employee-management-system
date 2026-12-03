"""
Database Management Module
Unified database manager supporting both MySQL and zero-configuration SQLite.
In 'auto' mode (default), attempts MySQL connection; if MySQL is unavailable,
seamlessly falls back to local SQLite with automatic schema and seed initialization.
"""
import logging
import os
import re
import socket
import sqlite3
from contextlib import contextmanager
from datetime import datetime, date
from decimal import Decimal
from pathlib import Path
from flask import g, current_app

# Register SQLite adapters for Decimal and dates
sqlite3.register_adapter(Decimal, lambda d: float(d))
sqlite3.register_adapter(date, lambda d: d.isoformat())
sqlite3.register_adapter(datetime, lambda d: d.isoformat())

try:
    import mysql.connector
    from mysql.connector import errorcode, pooling
    HAS_MYSQL = True
except ImportError:
    HAS_MYSQL = False

logger = logging.getLogger(__name__)

# Global state instances
_connection_pool = None
_active_engine = None  # 'mysql' or 'sqlite'


class DatabaseError(Exception):
    """Base exception for database operations."""
    pass


class DatabaseConnectionError(DatabaseError):
    """Raised when connecting to the database fails."""
    pass


def _get_setting(cfg, key, default=None):
    """Safely retrieves a configuration key from either Flask Config or Config class."""
    if hasattr(cfg, 'get') and callable(getattr(cfg, 'get')):
        return cfg.get(key, default)
    return getattr(cfg, key, default)


def _clean_sql_statements(sql_text, skip_db_commands=False):
    """
    Strips SQL comment lines (-- and empty lines) and splits by semicolon into valid runnable statements.
    If skip_db_commands is True, filters out CREATE DATABASE and USE statements.
    """
    lines = []
    for line in sql_text.splitlines():
        trimmed = line.strip()
        if not trimmed or trimmed.startswith('--'):
            continue
        lines.append(line)
    clean_sql = '\n'.join(lines)
    stmts = [s.strip() for s in clean_sql.split(';') if s.strip()]
    if skip_db_commands:
        stmts = [
            s for s in stmts
            if not (s.upper().startswith('CREATE DATABASE') or s.upper().startswith('USE '))
        ]
    return stmts


def _build_ssl_config(cfg):
    """Extracts SSL/TLS connection options from configuration for mysql-connector-python."""
    ssl_opts = {}
    ssl_ca = _get_setting(cfg, 'DB_SSL_CA', None)
    ssl_disabled = _get_setting(cfg, 'DB_SSL_DISABLED', False)
    if ssl_disabled:
        ssl_opts['ssl_disabled'] = True
    elif ssl_ca:
        ssl_opts['ssl_ca'] = ssl_ca
    return ssl_opts


# SQLite Compatibility Helpers & Custom Functions

def _sqlite_date_format(val, fmt):
    """Polyfill for MySQL DATE_FORMAT function in SQLite."""
    if not val:
        return ''
    if isinstance(val, str):
        try:
            dt = datetime.strptime(val.split()[0], '%Y-%m-%d')
            return dt.strftime(fmt.replace('%Y', '%Y').replace('%m', '%m').replace('%d', '%d'))
        except Exception:
            return val[:7]
    elif hasattr(val, 'strftime'):
        return val.strftime('%Y-%m')
    return str(val)


class SQLiteCursorWrapper:
    """
    Wraps sqlite3.Cursor to provide MySQL dictionary cursor compatibility:
    - Automatically converts %s parameter placeholders to ?
    - Returns dictionary rows matching mysql-connector dictionary=True
    - Emulates lastrowid, rowcount, and description properties
    """
    def __init__(self, cursor):
        self._cursor = cursor

    @property
    def lastrowid(self):
        return self._cursor.lastrowid

    @property
    def rowcount(self):
        return self._cursor.rowcount

    @property
    def description(self):
        return self._cursor.description

    @staticmethod
    def _sanitize_param(val):
        if isinstance(val, Decimal):
            return float(val)
        if isinstance(val, (date, datetime)):
            return val.isoformat()
        return val

    @classmethod
    def _sanitize_params(cls, params):
        if params is None:
            return None
        return [cls._sanitize_param(p) for p in params]

    def execute(self, sql, params=None):
        sql_conv = sql.replace('%s', '?')
        if params is None:
            return self._cursor.execute(sql_conv)
        return self._cursor.execute(sql_conv, self._sanitize_params(params))

    def executemany(self, sql, seq_of_params):
        sql_conv = sql.replace('%s', '?')
        cleaned_seq = [self._sanitize_params(p) for p in seq_of_params]
        return self._cursor.executemany(sql_conv, cleaned_seq)

    def fetchone(self):
        row = self._cursor.fetchone()
        if row is None:
            return None
        return dict(row)

    def fetchall(self):
        rows = self._cursor.fetchall()
        return [dict(r) for r in rows]

    def close(self):
        self._cursor.close()


def determine_engine():
    """
    Determines whether to use 'mysql' or 'sqlite'.
    'auto': tests MySQL connectivity; falls back seamlessly to SQLite if unreachable.
    """
    global _active_engine
    if _active_engine is not None:
        return _active_engine

    from config import get_config, is_production_environment, _resolve_database_config
    cfg = current_app.config if current_app else get_config()
    db_type = str(_get_setting(cfg, 'DB_TYPE', 'auto')).lower()

    if db_type == 'sqlite':
        _active_engine = 'sqlite'
        return _active_engine

    if not HAS_MYSQL or db_type == 'mysql':
        if not HAS_MYSQL:
            logger.warning("mysql-connector-python not installed. Using SQLite.")
            _active_engine = 'sqlite'
            return _active_engine
        _active_engine = 'mysql'
        return _active_engine

    # 'auto' mode: Probe MySQL socket
    is_prod = is_production_environment() or (current_app and current_app.config.get('ENV') == 'production')
    env_host, env_port, env_user, env_pass, env_name = _resolve_database_config(is_production=is_prod)

    host = _get_setting(cfg, 'DB_HOST') or env_host or 'localhost'
    port = _get_setting(cfg, 'DB_PORT') or env_port or 3306

    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(1.0)
        s.connect((host, int(port)))
        s.close()
        # Port is reachable, verify MySQL connection
        try:
            get_db_pool()
            _active_engine = 'mysql'
            logger.info("Connected to MySQL server on %s:%s.", host, port)
            return _active_engine
        except Exception as pool_err:
            logger.warning("MySQL port open but connection failed: %s. Using SQLite fallback.", pool_err)
            _active_engine = 'sqlite'
            return _active_engine
    except Exception:
        logger.info("MySQL not reachable at %s:%s. Using zero-config SQLite database.", host, port)
        _active_engine = 'sqlite'
        return _active_engine


# MySQL Implementation

def get_db_pool():
    """Initializes or returns MySQL connection pool."""
    global _connection_pool
    if _connection_pool is not None:
        return _connection_pool

    from config import get_config, is_production_environment, _resolve_database_config
    cfg = current_app.config if current_app else get_config()
    is_prod = is_production_environment() or (current_app and current_app.config.get('ENV') == 'production')

    env_host, env_port, env_user, env_pass, env_name = _resolve_database_config(is_production=is_prod)

    host = _get_setting(cfg, 'DB_HOST') or env_host
    port = _get_setting(cfg, 'DB_PORT') or env_port or 3306
    user = _get_setting(cfg, 'DB_USER') or env_user
    password = _get_setting(cfg, 'DB_PASSWORD') if _get_setting(cfg, 'DB_PASSWORD') is not None else env_pass
    database = _get_setting(cfg, 'DB_NAME') or env_name

    if is_prod:
        if not host or str(host).lower() in ('localhost', '127.0.0.1', '::1'):
            raise DatabaseConnectionError(
                "Hosted MySQL database is not configured. In cloud production (Render), "
                "the application cannot connect to 'localhost:3306'. "
                "Please configure DB_HOST, DB_PORT, DB_USER, DB_PASSWORD, and DB_NAME "
                "(or provide your connection URI in DATABASE_URL) in your Render service Environment tab."
            )

    try:
        pool_config = {
            'pool_name': _get_setting(cfg, 'DB_POOL_NAME', 'ems_pool'),
            'pool_size': int(_get_setting(cfg, 'DB_POOL_SIZE', 5)),
            'host': host or 'localhost',
            'port': int(port),
            'user': user or 'root',
            'password': password or '',
            'database': database or 'employee_db',
            'autocommit': False,
            'charset': 'utf8mb4',
            'collation': 'utf8mb4_unicode_ci',
            'connect_timeout': 3,
        }
        pool_config.update(_build_ssl_config(cfg))
        _connection_pool = pooling.MySQLConnectionPool(**pool_config)
        return _connection_pool
    except mysql.connector.Error as err:
        _connection_pool = None
        raise DatabaseConnectionError(
            f"Could not connect to MySQL server at '{host}:{port}' (database: '{database}', user: '{user}'): {err.msg}"
        ) from err


# SQLite Implementation & Auto-Seeding

def _seed_sqlite_initial_data(conn):
    """Seeds initial departments, realistic employees, and default admin into SQLite."""
    try:
        from werkzeug.security import generate_password_hash
        cur = conn.cursor()

        # 1. Admin
        cur.execute("SELECT id FROM admins WHERE username = 'admin'")
        if not cur.fetchone():
            pwd_hash = generate_password_hash("Admin@Password123")
            cur.execute(
                "INSERT INTO admins (username, email, password_hash, full_name) VALUES (?, ?, ?, ?)",
                ("admin", "admin@ems.local", pwd_hash, "System Administrator")
            )

        # 2. Departments & Employees
        cur.execute("SELECT COUNT(*) FROM departments")
        dept_count = cur.fetchone()[0]
        if dept_count == 0:
            from seed import SAMPLE_DEPARTMENTS, SAMPLE_EMPLOYEES
            dept_id_map = {}
            for name, desc in SAMPLE_DEPARTMENTS:
                cur.execute("INSERT INTO departments (name, description) VALUES (?, ?)", (name, desc))
                dept_id_map[name] = cur.lastrowid

            for emp in SAMPLE_EMPLOYEES:
                dept_id = dept_id_map.get(emp.get('dept_name'))
                cur.execute("""
                    INSERT INTO employees 
                    (full_name, email, phone, department_id, job_title, joining_date, salary, status, address)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    emp['full_name'],
                    emp['email'],
                    emp['phone'],
                    dept_id,
                    emp['job_title'],
                    str(emp['joining_date']),
                    float(emp['salary']),
                    emp['status'],
                    emp['address']
                ))
        conn.commit()
    except Exception as e:
        logger.warning("Auto-seed notice for SQLite: %s", e)


def _init_sqlite_schema_on_conn(conn):
    """Applies schema_sqlite.sql and starter data."""
    schema_file = Path(__file__).resolve().parent / 'schema_sqlite.sql'
    if schema_file.exists():
        with open(schema_file, 'r', encoding='utf-8') as f:
            conn.executescript(f.read())
        conn.commit()
        _seed_sqlite_initial_data(conn)


def get_sqlite_connection():
    """Creates a configured SQLite connection with foreign keys and custom functions."""
    from config import get_config
    cfg = current_app.config if current_app else get_config()
    db_path = Path(_get_setting(cfg, 'SQLITE_PATH', Path(__file__).resolve().parent / 'instance' / 'ems.db'))
    db_path.parent.mkdir(parents=True, exist_ok=True)

    needs_init = not db_path.exists() or db_path.stat().st_size == 0

    conn = sqlite3.connect(str(db_path), timeout=15.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.create_function("DATE_FORMAT", 2, _sqlite_date_format)
    conn.create_function("LOWER", 1, lambda s: str(s).lower() if s is not None else None)

    # Ensure activity_logs table exists
    conn.execute("""
        CREATE TABLE IF NOT EXISTS activity_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NULL,
            admin_name VARCHAR(100) NOT NULL,
            action VARCHAR(50) NOT NULL,
            resource_type VARCHAR(50) NOT NULL,
            resource_id INTEGER NULL,
            details TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
    """)

    # Ensure leave_requests table exists
    conn.execute("""
        CREATE TABLE IF NOT EXISTS leave_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_id INTEGER NOT NULL,
            leave_type VARCHAR(50) NOT NULL,
            start_date DATE NOT NULL,
            end_date DATE NOT NULL,
            days_count INTEGER NOT NULL DEFAULT 1,
            reason TEXT NOT NULL,
            status VARCHAR(20) NOT NULL DEFAULT 'Pending' CHECK(status IN ('Pending', 'Approved', 'Rejected', 'Cancelled')),
            reviewed_by VARCHAR(100) NULL,
            review_comment TEXT NULL,
            reviewed_at TIMESTAMP NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT fk_leave_employee
                FOREIGN KEY (employee_id)
                REFERENCES employees(id)
                ON UPDATE CASCADE
                ON DELETE CASCADE
        );
    """)
    conn.commit()

    if needs_init:
        _init_sqlite_schema_on_conn(conn)

    return conn


# Unified Public API

def get_db_connection():
    """Retrieves a database connection for the active engine."""
    engine = determine_engine()
    if engine == 'sqlite':
        if current_app:
            if 'db_conn' not in g or g.db_conn is None:
                g.db_conn = get_sqlite_connection()
            return g.db_conn
        return get_sqlite_connection()

    # MySQL
    if current_app:
        if 'db_conn' not in g or g.db_conn is None or not g.db_conn.is_connected():
            try:
                pool = get_db_pool()
                g.db_conn = pool.get_connection()
            except mysql.connector.Error as err:
                logger.error("Unable to get connection from pool: %s", err)
                raise DatabaseConnectionError(f"Could not connect to MySQL server: {err.msg}") from err
        return g.db_conn

    try:
        pool = get_db_pool()
        return pool.get_connection()
    except mysql.connector.Error as err:
        logger.error("Unable to get standalone connection: %s", err)
        raise DatabaseConnectionError(f"Could not connect to MySQL server: {err.msg}") from err


def close_db_connection(e=None):
    """Closes request database connection (registered with teardown_appcontext)."""
    conn = g.pop('db_conn', None)
    if conn is not None:
        try:
            if hasattr(conn, 'is_connected'):
                if conn.is_connected():
                    conn.close()
            else:
                conn.close()
        except Exception as err:
            logger.warning("Error closing database connection: %s", err)


@contextmanager
def get_db_cursor(commit=False, dictionary=True):
    """
    Context manager yielding a cursor.
    Supports both SQLite and MySQL seamlessly with consistent dictionary rows.
    """
    engine = determine_engine()
    if engine == 'sqlite':
        conn = get_db_connection()
        cur = conn.cursor()
        wrapper = SQLiteCursorWrapper(cur)
        try:
            yield wrapper
            if commit:
                conn.commit()
        except Exception as err:
            conn.rollback()
            logger.error("SQLite query error: %s", err)
            raise DatabaseError(f"Database error: {err}") from err
        finally:
            wrapper.close()
            if not current_app:
                conn.close()
    else:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=dictionary)
        try:
            yield cursor
            if commit:
                conn.commit()
        except mysql.connector.Error as err:
            conn.rollback()
            logger.error("Database query failed [%s]: %s", err.errno, err.msg)
            raise DatabaseError(f"Database error: {err.msg}") from err
        finally:
            cursor.close()
            if not current_app and conn.is_connected():
                conn.close()


def check_db_connection():
    """
    Tests whether the database is reachable and tables exist.
    Returns: tuple (bool is_healthy, dict details)
    """
    engine = determine_engine()
    if engine == 'sqlite':
        try:
            conn = get_sqlite_connection()
            cur = conn.cursor()
            cur.execute("SELECT sqlite_version();")
            version = cur.fetchone()[0]

            cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';")
            tables = [t[0] for t in cur.fetchall()]

            cur.close()
            if not current_app:
                conn.close()

            from config import get_config
            cfg = current_app.config if current_app else get_config()
            db_path = _get_setting(cfg, 'SQLITE_PATH', 'instance/ems.db')

            return True, {
                'status': 'Connected',
                'engine': 'SQLite (Zero-Config Mode)',
                'version': f"SQLite {version}",
                'database': str(Path(db_path).name),
                'host': 'Local Storage',
                'tables': tables,
                'tables_count': len(tables),
                'tables_ready': all(t in tables for t in ['employees', 'departments', 'admins'])
            }
        except Exception as err:
            return False, {
                'status': 'Disconnected',
                'engine': 'SQLite',
                'error_code': 'SQLITE_ERROR',
                'error_message': str(err),
                'host': 'local',
                'database': 'ems.db',
                'troubleshooting': "Check file permissions for the SQLite instance directory."
            }

    # MySQL Diagnostics
    from config import get_config, is_production_environment, _resolve_database_config
    cfg = current_app.config if current_app else get_config()
    is_prod = is_production_environment()

    env_host, env_port, env_user, env_pass, env_name = _resolve_database_config(is_production=is_prod)
    host = _get_setting(cfg, 'DB_HOST') or env_host or 'localhost'
    port = _get_setting(cfg, 'DB_PORT') or env_port or 3306
    user = _get_setting(cfg, 'DB_USER') or env_user or 'root'
    password = _get_setting(cfg, 'DB_PASSWORD') if _get_setting(cfg, 'DB_PASSWORD') is not None else env_pass or ''
    database = _get_setting(cfg, 'DB_NAME') or env_name or 'employee_db'

    conn_params = {
        'host': host,
        'port': int(port),
        'user': user,
        'password': password,
        'database': database,
        'connect_timeout': 3,
    }
    conn_params.update(_build_ssl_config(cfg))

    try:
        conn = mysql.connector.connect(**conn_params)
        cursor = conn.cursor()
        cursor.execute("SELECT VERSION();")
        version = cursor.fetchone()[0]

        cursor.execute("SHOW TABLES;")
        tables = [t[0] for t in cursor.fetchall()]

        cursor.close()
        conn.close()
        return True, {
            'status': 'Connected',
            'engine': 'MySQL',
            'version': version,
            'database': database,
            'host': f"{host}:{port}",
            'tables': tables,
            'tables_count': len(tables),
            'tables_ready': all(t in tables for t in ['employees', 'departments', 'admins'])
        }
    except mysql.connector.Error as err:
        return False, {
            'status': 'Disconnected',
            'engine': 'MySQL',
            'error_code': getattr(err, 'errno', 'UNKNOWN'),
            'error_message': getattr(err, 'msg', str(err)),
            'host': f"{host}:{port}",
            'database': database,
            'troubleshooting': "Ensure MySQL Server is running and reachable on port 3306."
        }


def init_db(schema_file=None):
    """Executes schema creation against the active database engine."""
    engine = determine_engine()
    if engine == 'sqlite':
        conn = get_sqlite_connection()
        _init_sqlite_schema_on_conn(conn)
        conn.close()
        logger.info("SQLite database schema initialized.")
        return

    # MySQL table initialization
    from config import get_config, is_production_environment, _resolve_database_config
    cfg = current_app.config if current_app else get_config()
    is_prod = is_production_environment()

    env_host, env_port, env_user, env_pass, env_name = _resolve_database_config(is_production=is_prod)
    host = _get_setting(cfg, 'DB_HOST') or env_host or 'localhost'
    port = _get_setting(cfg, 'DB_PORT') or env_port or 3306
    user = _get_setting(cfg, 'DB_USER') or env_user or 'root'
    password = _get_setting(cfg, 'DB_PASSWORD') if _get_setting(cfg, 'DB_PASSWORD') is not None else env_pass or ''
    db_name = _get_setting(cfg, 'DB_NAME') or env_name or 'employee_db'

    if schema_file is None:
        schema_file = Path(__file__).resolve().parent / 'schema.sql'

    schema_path = Path(schema_file)
    if not schema_path.exists():
        raise FileNotFoundError(f"Schema file not found at {schema_path}")

    with open(schema_path, 'r', encoding='utf-8-sig') as f:
        schema_sql = f.read()

    statements = _clean_sql_statements(schema_sql, skip_db_commands=True)

    base_params = {
        'host': host,
        'port': int(port),
        'user': user,
        'password': password,
        'connect_timeout': 5,
    }
    base_params.update(_build_ssl_config(cfg))

    try:
        conn = mysql.connector.connect(database=db_name, **base_params)
    except mysql.connector.Error as err:
        if getattr(err, 'errno', None) == errorcode.ER_BAD_DB_ERROR:
            server_conn = mysql.connector.connect(**base_params)
            server_cursor = server_conn.cursor()
            server_cursor.execute(
                f"CREATE DATABASE IF NOT EXISTS `{db_name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
            )
            server_conn.commit()
            server_cursor.close()
            server_conn.close()
            conn = mysql.connector.connect(database=db_name, **base_params)
        else:
            raise DatabaseConnectionError(f"Could not connect to MySQL database '{db_name}': {err.msg}") from err

    try:
        cursor = conn.cursor()
        for stmt in statements:
            cursor.execute(stmt)
        conn.commit()
        cursor.close()
        conn.close()
        logger.info("Database '%s' schema initialized successfully with %d statements.", db_name, len(statements))
    except mysql.connector.Error as err:
        if conn and conn.is_connected():
            conn.close()
        raise DatabaseError(f"Error executing schema statements: {err.msg}") from err
