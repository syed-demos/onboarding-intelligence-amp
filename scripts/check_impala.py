"""Prove this environment can run the application on Impala. Prints PASS or FAIL.

    python scripts/check_impala.py            before loading data: create, insert, update,
                                              delete and drop a scratch Iceberg table
    python scripts/check_impala.py --queries  after load_impala.py: run every Executive
                                              Overview query against the loaded tables
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.db import connect_onboarding, credentials, database, provider


def check_queries() -> int:
    from app import metrics

    try:
        figures = metrics.headline()
        print(f"  headline: {figures['total']} applications, {figures['accounts_opened']} accounts opened, "
              f"{figures['pending']} pending, {figures['avg_seconds']}s average")
        days = metrics.trend()
        print(f"  trend: {len(days)} days, {sum(d['applications'] for d in days)} applications")
        print(f"  exception reasons: {len(metrics.exception_reasons())}")
        print(f"  insights: {len(metrics.insights())}")
        from app import intelligence

        window = metrics.window()
        if window["total"] != figures["total"] or window["accounts_opened"] != figures["accounts_opened"]:
            print("FAIL: filtered figures do not reconcile with the Executive Overview")
            return 1
        for question, plan in intelligence.SUGGESTIONS:
            answer = intelligence.run(plan)["answer"]
            print(f"  assistant · {question}: {answer['sentence']}")
        found = metrics.customers(q="a", source="all", limit=5)
        print(f"  customers: {metrics.customer_counts()}, search found {found['total']}")
        if found["rows"]:
            print(f"  customer profile: {metrics.customer(found['rows'][0]['customer_id'])['customer_id']}")
    except Exception as exc:
        print(f"FAIL: {exc}")
        return 1
    if not figures["total"]:
        print("FAIL: the applications table is empty. Run scripts/load_impala.py first.")
        return 1
    print("PASS")
    return 0


def main() -> int:
    if "--queries" in sys.argv:
        # Runs on either engine, so the laptop output can be compared line by line with Impala's.
        print(f"Queries on {provider()}")
        return check_queries()
    if provider() != "impala":
        print("FAIL: set DATABASE_PROVIDER=impala and the IMPALA_* variables, then run this again.")
        return 1
    connection = os.environ.get("IMPALA_CONNECTION_NAME", "").strip()
    host = os.environ.get("IMPALA_HOST", "").strip()
    user, password = credentials()
    if not connection and not host:
        print("FAIL: set IMPALA_CONNECTION_NAME (the warehouse's Data Connection in the project) "
              "or IMPALA_HOST and IMPALA_HTTP_PATH (from the warehouse JDBC URL).")
        return 1
    if not password and not connection:
        print("FAIL: no workload password. Set WORKLOAD_PASSWORD in your Cloudera AI user settings, "
              "or IMPALA_PASSWORD on the project.")
        return 1
    try:
        name = database()
        via = f"Data Connection {connection!r}" if connection else f"{host}"
        print(f"Connecting to Impala through {via} as {user or 'the platform user'}, database {name}")
        conn = connect_onboarding()
    except Exception as exc:
        print(f"FAIL: could not connect or open the database: {exc}")
        print("Check the connection settings, the workload password, and that Ranger lets this user "
              "use (or create) the database.")
        return 1
    cur = conn.cursor()
    try:
        cur.execute("DROP TABLE IF EXISTS onboarding_check")
        cur.execute(
            """
            CREATE TABLE onboarding_check (id STRING, note STRING)
            STORED AS ICEBERG
            TBLPROPERTIES ('format-version'='2')
            """
        )
        cur.execute("INSERT INTO onboarding_check (id, note) VALUES ('1', 'hello')")
        cur.execute("UPDATE onboarding_check SET note = 'updated' WHERE id = '1'")
        cur.execute("SELECT note FROM onboarding_check WHERE id = '1'")
        row = cur.fetchone()
        if not row or row[0] != "updated":
            print(f"FAIL: update was not visible, select returned {row}")
            return 1
        cur.execute("DELETE FROM onboarding_check WHERE id = '1'")
        cur.execute("SELECT COUNT(*) FROM onboarding_check")
        if cur.fetchone()[0] != 0:
            print("FAIL: delete was not visible")
            return 1
        cur.execute("DROP TABLE onboarding_check")
        print("PASS: create, insert, update, delete and drop on an Iceberg table")
        return 0
    except Exception as exc:
        print(f"FAIL: {exc}")
        print("If CREATE TABLE failed, Ranger does not let this user create tables in the database.")
        print("If UPDATE or DELETE failed, Iceberg format-version 2 is not available; the reviewer "
              "decisions and re-uploads need both.")
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
