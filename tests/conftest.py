"""Point the app at a copy of the seeded database, without live submissions, so tests start clean."""

import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
source = ROOT / "data" / "out" / "onboarding.db"
if not source.exists():
    subprocess.check_call([sys.executable, "data/generate.py"], cwd=ROOT)

tmpdir = Path(tempfile.mkdtemp(prefix="onboarding-test-"))
shutil.copy(source, tmpdir / "onboarding.db")
with sqlite3.connect(tmpdir / "onboarding.db") as db:
    live = "SELECT application_id FROM applications WHERE is_live = 1"
    for table in ("verification_results", "application_events", "customers"):
        db.execute(f"DELETE FROM {table} WHERE application_id IN ({live})")
    db.execute("DELETE FROM applications WHERE is_live = 1")
os.environ["SQLITE_PATH"] = str(tmpdir / "onboarding.db")
os.environ["UPLOAD_DIR"] = str(tmpdir / "uploads")
os.environ["DATABASE_PROVIDER"] = "sqlite"
os.environ["SEEDED_DB"] = str(tmpdir / "seeded.db")
shutil.copy(tmpdir / "onboarding.db", os.environ["SEEDED_DB"])
