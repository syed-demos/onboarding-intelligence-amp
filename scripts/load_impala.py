"""Create the Iceberg tables and load the seeded SQLite data into Impala.

The laptop database is the source. Re-running this script drops the four
tables and loads them again, so a demo environment can be reset. Each table is
loaded with multi-row INSERTs, because one INSERT per row writes one small
Iceberg file per row. Row counts are checked against the source at the end.
"""

import math
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.db import COLUMNS as TABLES
from app.db import connect_onboarding, database, provider
from app.settings import sqlite_path

BATCH = 500


def statements(database_name: str) -> list:
    """The statements in sql/impala.sql for this database, without comments."""
    text = (ROOT / "sql" / "impala.sql").read_text().replace("{database}", database_name)
    found = []
    for chunk in text.split(";"):
        lines = [line for line in chunk.splitlines() if line.strip() and not line.strip().startswith("--")]
        statement = "\n".join(lines).strip()
        if statement:
            found.append(statement)
    return found


def literal(value) -> str:
    """A SQL literal for Impala, escaped the way impyla escapes bound parameters."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return "NULL"
        return repr(value)
    text = str(value)
    for old, new in (("\\", "\\\\"), ("\n", "\\n"), ("\r", "\\r"), ("'", "\\'"), ('"', '\\"')):
        text = text.replace(old, new)
    return f"'{text}'"


def inserts(database_name: str, table: str, rows: list) -> list:
    columns = ", ".join(TABLES[table])
    return [f"INSERT INTO {database_name}.{table} ({columns}) VALUES "
            + ", ".join("(" + ", ".join(literal(v) for v in row) + ")" for row in rows[start:start + BATCH])
            for start in range(0, len(rows), BATCH)]


def main() -> int:
    if provider() != "impala":
        print("FAIL: set DATABASE_PROVIDER=impala before loading.")
        return 1
    source = sqlite_path()
    if not source.exists():
        print(f"FAIL: {source} is missing. Run python data/generate.py first.")
        return 1
    name = database()
    conn = connect_onboarding()
    cur = conn.cursor()
    try:
        for table in TABLES:
            cur.execute(f"DROP TABLE IF EXISTS {name}.{table}")
        for statement in statements(name):
            if statement.upper().startswith("CREATE TABLE"):
                cur.execute(statement)
        local = sqlite3.connect(source)
        expected = {}
        for table, columns in TABLES.items():
            started = time.monotonic()
            rows = local.execute(f"SELECT {', '.join(columns)} FROM {table}").fetchall()
            for statement in inserts(name, table, rows):
                cur.execute(statement)
            expected[table] = len(rows)
            print(f"loaded {len(rows)} rows into {name}.{table} in {time.monotonic() - started:.1f}s")
        local.close()
        for table, n in expected.items():
            cur.execute(f"SELECT COUNT(*) FROM {name}.{table}")
            found = cur.fetchone()[0]
            if found != n:
                print(f"FAIL: {name}.{table} has {found} rows, expected {n}")
                return 1
        print(f"PASS: {sum(expected.values())} rows in {len(expected)} Iceberg tables in database {name}")
        return 0
    except Exception as exc:
        print(f"FAIL: {exc}")
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
