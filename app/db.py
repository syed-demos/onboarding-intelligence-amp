"""SQLite today, Impala on Iceberg when DATABASE_PROVIDER=impala.

Queries use ? placeholders. This module rewrites them for Impala. SQL stays
plain so the same statements run on both engines: no foreign keys, string ids,
and dates stored as text.
"""

import os
import re
import sqlite3
import threading
import time

from app.settings import sqlite_path

# An idle warehouse session may have been closed by Impala; check it before reusing it.
IDLE_CHECK_SECONDS = 60
_local = threading.local()


def provider() -> str:
    return os.environ.get("DATABASE_PROVIDER", "sqlite").strip().lower()


def database() -> str:
    """The Impala database holding the four tables. Validated, because it is written into SQL."""
    name = os.environ.get("IMPALA_DATABASE", "").strip() or "onboarding"
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", name):
        raise ValueError(f"IMPALA_DATABASE must be letters, digits and underscores, not {name!r}")
    return name


def credentials() -> tuple:
    """Workload user and password. Cloudera AI sets HADOOP_USER_NAME, and WORKLOAD_PASSWORD in user settings."""
    user = next((os.environ[k] for k in ("IMPALA_USER", "WORKLOAD_USER", "HADOOP_USER_NAME") if os.environ.get(k)), "")
    password = next((os.environ[k] for k in ("IMPALA_PASSWORD", "WORKLOAD_PASSWORD") if os.environ.get(k)), "")
    return user, password


def open_impala(use: str | None = None):
    """A new connection to the Impala virtual warehouse, optionally switched to a database.

    With IMPALA_CONNECTION_NAME it goes through the project's Cloudera AI Data
    Connection, so the warehouse address comes from the platform. Otherwise it
    uses LDAP over HTTP with the host and httpPath from the warehouse JDBC URL.
    If your environment uses Kerberos instead, this is the only function to change.
    """
    user, password = credentials()
    name = os.environ.get("IMPALA_CONNECTION_NAME", "").strip()
    if name:
        import cml.data_v1 as cmldata

        parameters = {key: value for key, value in (("USERNAME", user), ("PASSWORD", password)) if value}
        conn = cmldata.get_connection(name, parameters or None).get_base_connection()
    else:
        from impala.dbapi import connect as impala_connect

        conn = impala_connect(
            host=os.environ["IMPALA_HOST"].strip(),
            port=int(os.environ.get("IMPALA_PORT") or "443"),
            auth_mechanism=os.environ.get("IMPALA_AUTH") or "LDAP",
            use_ssl=(os.environ.get("IMPALA_SSL") or "1") != "0",
            use_http_transport=True,
            http_path=os.environ.get("IMPALA_HTTP_PATH") or "cliservice",
            user=user,
            password=password,
        )
    if use:
        conn.cursor().execute(f"USE {use}")
    return conn


class _Pooled:
    """This thread's warehouse connection. close() keeps it open for the next query."""

    def __init__(self, conn):
        self.conn, self.used, self.failed = conn, time.monotonic(), False

    def cursor(self):
        return _Cursor(self, self.conn.cursor())

    def commit(self):
        self.conn.commit()

    def close(self):
        self.used = time.monotonic()


class _Cursor:
    def __init__(self, pooled, cursor):
        self.pooled, self.cursor = pooled, cursor

    def __getattr__(self, name):
        return getattr(self.cursor, name)

    def execute(self, *args):
        return self._run(self.cursor.execute, args)

    def executemany(self, *args):
        return self._run(self.cursor.executemany, args)

    def _run(self, method, args):
        try:
            return method(*args)
        except Exception:
            self.pooled.failed = True
            raise


def _pooled():
    pooled = getattr(_local, "impala", None)
    if pooled and (pooled.failed or time.monotonic() - pooled.used > IDLE_CHECK_SECONDS):
        try:
            pooled.conn.cursor().execute("SELECT 1")
            pooled.failed = False
        except Exception:
            try:
                pooled.conn.close()
            except Exception:
                pass
            pooled = None
    if not pooled:
        pooled = _local.impala = _Pooled(open_impala(database()))
    return pooled


def connect():
    if provider() == "impala":
        return _pooled()
    path = sqlite_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def connect_onboarding():
    """Connect to the onboarding database, creating it on a fresh warehouse.

    The application itself uses connect() and expects the database to exist.
    The check and load scripts use this so the first deployment can create it.
    """
    conn = open_impala()
    try:
        conn.cursor().execute(f"USE {database()}")
    except Exception:
        # Creating needs a server-level grant in Ranger, so only ask for it when the database is missing.
        conn.cursor().execute(f"CREATE DATABASE IF NOT EXISTS {database()}")
        conn.cursor().execute(f"USE {database()}")
    return conn


def _sql(sql: str) -> str:
    if provider() == "impala":
        return sql.replace("?", "%s")
    return sql


def query(sql: str, params: tuple = ()) -> list:
    conn = connect()
    try:
        cur = conn.cursor()
        cur.execute(_sql(sql), params)
        if not cur.description:
            return []
        cols = [d[0].lower() for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]
    finally:
        conn.close()


def execute(sql: str, params: tuple = ()) -> None:
    conn = connect()
    try:
        conn.cursor().execute(_sql(sql), params)
        conn.commit()
    finally:
        conn.close()


def executemany(sql: str, rows: list) -> None:
    if not rows:
        return
    conn = connect()
    try:
        conn.cursor().executemany(_sql(sql), rows)
        conn.commit()
    finally:
        conn.close()


COLUMNS = {
    "customers": [
        "customer_id", "full_name", "dob", "nationality", "doc_type", "doc_number", "doc_expiry",
        "email", "phone", "account_number", "source", "application_id", "created_at",
        "address", "city", "occupation", "photo_path",
    ],
    "applications": [
        "application_id", "reference", "customer_id", "channel", "declared_name", "declared_dob",
        "declared_doc_number", "doc_type", "nationality", "email", "phone", "doc_path", "selfie_path",
        "extracted_json", "ocr_confidence", "face_score", "status", "decision_source",
        "customer_message", "reviewer_note", "submitted_at", "processed_at", "decided_at",
        "processing_ms", "is_live", "address", "city", "occupation",
    ],
    "verification_results": [
        "result_id", "application_id", "check_name", "outcome", "expected", "found", "checked_at",
    ],
    "application_events": [
        "event_id", "application_id", "from_status", "to_status", "actor", "note", "event_at",
    ],
}


def insert_sql(table: str) -> str:
    columns = COLUMNS[table]
    return f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})"


def row(table: str, values: dict) -> tuple:
    return tuple(values.get(column) for column in COLUMNS[table])


def transaction(steps: list) -> None:
    """Run (sql, params) steps on one connection with one commit.

    params may be a list of tuples, which runs executemany.
    """
    conn = connect()
    try:
        cur = conn.cursor()
        for sql, params in steps:
            if isinstance(params, list):
                if params:
                    cur.executemany(_sql(sql), params)
            else:
                cur.execute(_sql(sql), params)
        conn.commit()
    finally:
        conn.close()
