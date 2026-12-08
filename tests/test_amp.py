"""The AMP: metadata that Cloudera AI can run, and the warehouse code paths, tested with stand-ins for Impala."""

import os
import re
import sqlite3
import sys
import types
from pathlib import Path

import pytest
import yaml

from app import db
from scripts import load_impala
from scripts.amp import setup as amp_setup

ROOT = Path(__file__).resolve().parent.parent
META = yaml.safe_load((ROOT / ".project-metadata.yaml").read_text())


def test_metadata_is_complete_and_every_task_can_run():
    for field in ("name", "description", "author", "specification_version", "prototype_version", "tasks"):
        assert META.get(field), field
    created = set()
    for task in META["tasks"]:
        if task["type"] == "create_job":
            assert (ROOT / task["script"]).is_file(), task
            assert "arguments" not in task, "a job's kernel does not pass arguments the way a shell does"
            assert re.fullmatch(r"[a-z0-9_-]+", task["entity_label"]), task
            created.add(task["entity_label"])
        elif task["type"] == "run_job":
            assert task["entity_label"] in created, task
        elif task["type"] == "start_application":
            assert (ROOT / task["script"]).is_file() and task["bypass_authentication"] is False
    order = [t["entity_label"] for t in META["tasks"] if t["type"] == "run_job"]
    assert order == ["install", "data", "check_warehouse", "load_warehouse"]
    assert META["tasks"][-1]["type"] == "start_application"

    variables = META["environment_variables"]
    assert variables["BANK_DEMO_PASSWORD"]["required"] and not variables["BANK_DEMO_PASSWORD"]["default"]
    code = "".join(p.read_text() for p in (ROOT / "app").glob("*.py"))
    for name in variables:
        assert f'"{name}"' in code, f"{name} is offered at launch but never read"


def test_entry_scripts_run_like_a_cloudera_ai_job_kernel(monkeypatch):
    """Cloudera AI runs a job's script in a Jupyter kernel: no __file__, no arguments, and sys.exit is an error."""
    ran = []
    monkeypatch.setattr(amp_setup, "step", ran.append)
    monkeypatch.setattr(amp_setup, "start_application", lambda: ran.append("application"))
    monkeypatch.chdir(ROOT)
    scripts = {t["script"]: t for t in META["tasks"] if t.get("script")}
    for script in scripts:
        source = (ROOT / script).read_text()
        assert not re.search(r"__file__|sys\.argv|sys\.exit|__name__", source), script
        exec(compile(source, script, "exec"), {"__name__": "__main__"})
    assert ran == ["install", "data", "check-warehouse", "load-warehouse", "reset", "application"]


def test_a_failed_step_fails_the_job(monkeypatch):
    monkeypatch.setattr(amp_setup, "run", lambda name: 3)
    with pytest.raises(RuntimeError, match="'data' failed with exit code 3"):
        amp_setup.step("data")
    monkeypatch.setattr(amp_setup, "run", lambda name: 0)
    amp_setup.step("data")


def test_no_column_or_alias_is_an_impala_reserved_word():
    lines = (ROOT / "tests" / "impala_reserved_words.txt").read_text().splitlines()
    reserved = {line.strip() for line in lines if line.strip() and not line.startswith("#")}
    columns = [f"{t}.{c}" for t, cols in db.COLUMNS.items() for c in cols if c in reserved]
    assert not columns, f"Impala rejects these column names: {columns}"
    types_ = {"string", "double", "bigint", "int", "integer", "boolean", "decimal", "varchar", "timestamp",
              "date", "real", "float", "char", "iceberg"}
    aliases = []
    for path in [*(ROOT / "app").glob("*.py"), *(ROOT / "scripts").glob("*.py")]:
        for word in re.findall(r"\bAS\s+([A-Za-z_]\w*)", path.read_text()):
            if word.lower() in reserved - types_:
                aliases.append(f"{path.name}: {word}")
    assert not aliases, f"Impala rejects these aliases: {aliases}"


def test_catalog_entry_points_at_this_repository():
    catalog = yaml.safe_load((ROOT / "catalog.yaml").read_text())
    entry = catalog["entries"][0]
    assert entry["git_url"].startswith("https://github.com/") and entry["is_prototype"] is True
    assert entry["image_path"].endswith("assets/amp-thumbnail.png") and (ROOT / "assets" / "amp-thumbnail.png").is_file()


def test_warehouse_steps_are_skipped_without_impala(monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_PROVIDER", "sqlite")
    assert amp_setup.run("load-warehouse") == 0
    assert "skipped" in capsys.readouterr().out


def test_database_name_is_validated_and_used_in_every_table(monkeypatch):
    monkeypatch.setenv("IMPALA_DATABASE", "demo_db")
    statements = load_impala.statements(db.database())
    assert statements[0] == "CREATE DATABASE IF NOT EXISTS demo_db"
    tables = [s for s in statements if s.startswith("CREATE TABLE")]
    assert len(tables) == 4 and all("demo_db." in s and "ICEBERG" in s for s in tables)
    assert not any("onboarding." in s for s in statements)
    for bad in ("demo-db", "x; DROP TABLE customers", "1abc"):
        monkeypatch.setenv("IMPALA_DATABASE", bad)
        with pytest.raises(ValueError):
            db.database()
    monkeypatch.setenv("IMPALA_DATABASE", "")
    assert db.database() == "onboarding"


def _impala_unescape(text):
    """How Impala reads a single-quoted literal written by load_impala.literal."""
    assert text[0] == text[-1] == "'"
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "r": "\r"}.get(m.group(1), m.group(1)), text[1:-1])


def test_every_seeded_value_survives_the_impala_literal():
    source = sqlite3.connect(os.environ["SQLITE_PATH"])
    checked = 0
    for table, columns in db.COLUMNS.items():
        for row in source.execute(f"SELECT {', '.join(columns)} FROM {table}"):
            for value in row:
                text = load_impala.literal(value)
                if isinstance(value, str):
                    assert _impala_unescape(text) == value
                    assert not re.search(r"(?<!\\)'", text[1:-1]), text
                elif value is None:
                    assert text == "NULL"
                else:
                    assert float(text) == value
                checked += 1
    assert checked > 50_000
    assert load_impala.literal("O'Brien \\ \"x\"\n") == "'O\\'Brien \\\\ \\\"x\\\"\\n'"


class FakeImpala:
    """A stand-in for an impyla connection: records statements and counts inserted rows.

    Like impyla, every cursor() is a new Impala session, and USE applies only to that session.
    """

    def __init__(self, fail_select_one=False):
        self.statements, self.rows, self.closed, self.fail_select_one = [], {}, False, fail_select_one
        self.sessions = 0

    def cursor(self):
        self.sessions += 1
        return FakeCursor(self)

    def commit(self):
        pass

    def close(self):
        self.closed = True


class FakeCursor:
    def __init__(self, conn):
        self.conn, self.result, self.description, self.database = conn, [], None, None

    def execute(self, sql, params=None):
        self.conn.statements.append(sql)
        if sql == "SELECT 1" and self.conn.fail_select_one:
            raise ConnectionError("session closed")
        use = re.match(r"USE (\w+)$", sql)
        if use:
            self.database = use.group(1)
        for table in re.findall(r"\b(?:FROM|JOIN|INTO|TABLE(?: IF (?:NOT )?EXISTS)?)\s+([\w.]+)", sql):
            if "." not in table and table in db.COLUMNS and not self.database:
                raise RuntimeError(f"AnalysisException: Could not resolve table reference: '{table}'")
        insert = re.match(r"INSERT INTO (\S+) \(", sql)
        if insert:
            self.conn.rows[insert.group(1)] = self.conn.rows.get(insert.group(1), 0) + sql.count("), (") + 1
        count = re.match(r"SELECT COUNT\(\*\) FROM (\S+)", sql)
        self.result = [(self.conn.rows.get(count.group(1), 0),)] if count else []
        self.description = [("n",)] if count else None

    def close(self):
        pass

    def executemany(self, sql, rows):
        for params in rows:
            self.execute(sql, params)

    def fetchone(self):
        return self.result[0] if self.result else None

    def fetchall(self):
        return self.result


@pytest.fixture
def data_connection(monkeypatch):
    """A fake cml.data_v1, the library Cloudera AI provides for Data Connections."""
    calls = []

    def get_connection(name, parameters=None):
        calls.append((name, parameters))
        return types.SimpleNamespace(get_base_connection=lambda: FakeImpala())

    cml = types.ModuleType("cml")
    cml.data_v1 = types.SimpleNamespace(get_connection=get_connection)
    monkeypatch.setitem(sys.modules, "cml", cml)
    monkeypatch.setitem(sys.modules, "cml.data_v1", cml.data_v1)
    monkeypatch.setenv("DATABASE_PROVIDER", "impala")
    monkeypatch.setenv("IMPALA_CONNECTION_NAME", "impala-vw")
    monkeypatch.setenv("IMPALA_DATABASE", "demo_db")
    monkeypatch.setenv("HADOOP_USER_NAME", "csso_demo")
    monkeypatch.setenv("WORKLOAD_PASSWORD", "secret")
    monkeypatch.delenv("IMPALA_USER", raising=False)
    monkeypatch.delenv("IMPALA_PASSWORD", raising=False)
    monkeypatch.setattr(db, "_local", type(db._local)())
    yield calls


def test_data_connection_is_opened_once_per_thread_and_reopened_when_stale(data_connection, monkeypatch):
    first = db.connect()
    assert data_connection == [("impala-vw", {"USERNAME": "csso_demo", "PASSWORD": "secret"})]
    assert first.conn.statements == ["USE demo_db"]
    first.close()
    second = db.connect()
    assert second is first and len(data_connection) == 1

    # A failed statement, or a long idle spell, checks the session before reuse.
    with pytest.raises(ZeroDivisionError):
        cursor = second.cursor()
        cursor._run(lambda: 1 / 0, ())
    third = db.connect()
    assert third is first and third.conn.statements[-1] == "SELECT 1" and not third.failed

    third.conn.fail_select_one = True
    third.used -= db.IDLE_CHECK_SECONDS + 1
    fourth = db.connect()
    assert fourth is not first and first.conn.closed and len(data_connection) == 2


def test_app_queries_run_in_the_session_that_selected_the_database(data_connection):
    """Each impyla cursor is a new session, so a USE on one cursor is lost on the next."""
    for _ in range(3):
        assert db.query("SELECT COUNT(*) FROM applications") == [{"n": 0}]
    db.execute("INSERT INTO applications (application_id) VALUES (?)", ("A-1",))
    pooled = db.connect()
    assert pooled.conn.sessions == 1 and pooled.conn.statements[0] == "USE demo_db"


def test_load_creates_the_tables_and_checks_every_count(data_connection, capsys):
    assert load_impala.main() == 0
    out = capsys.readouterr().out
    assert "PASS" in out and "demo_db" in out
    assert data_connection[0][0] == "impala-vw"
    source = sqlite3.connect(os.environ["SQLITE_PATH"])
    for table in db.COLUMNS:
        expected = source.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        assert f"loaded {expected} rows into demo_db.{table}" in out


def test_load_uses_few_statements(data_connection, monkeypatch):
    opened = []
    monkeypatch.setattr(load_impala, "connect_onboarding", lambda: opened.append(FakeImpala()) or opened[-1])
    assert load_impala.main() == 0
    statements = opened[0].statements
    inserts = [s for s in statements if s.startswith("INSERT")]
    rows = sqlite3.connect(os.environ["SQLITE_PATH"]).execute("SELECT COUNT(*) FROM verification_results").fetchone()[0]
    assert len(inserts) < 40 and rows > 1000
    assert sum(s.startswith("DROP TABLE IF EXISTS demo_db.") for s in statements) == 4
    assert max(len(s) for s in statements) < 16 * 1024 * 1024
