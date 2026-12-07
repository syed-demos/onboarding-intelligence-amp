"""The AMP setup steps. Locally: python scripts/amp/setup.py <step>

Cloudera AI runs a job's script cell by cell in a Jupyter kernel, where
__file__, sys.argv and sys.exit do not behave as in a plain script. So each
job runs a two-line entry script in this folder (install.py, data.py, ...)
that calls step(), and every command runs as an ordinary subprocess.


    install           install requirements.txt and download the two face models
    data              generate the synthetic data, then check OCR and face matching on it
    check-warehouse   connect to the Impala virtual warehouse and test Iceberg create,
                      insert, update and delete
    load-warehouse    create the database and the four Iceberg tables, load the data,
                      check row counts, then run every dashboard query on Impala
    reset             clear live submissions, regenerate the data and reload the warehouse

The warehouse steps do nothing when DATABASE_PROVIDER=sqlite, so the AMP also
runs without Cloudera Data Warehouse. A failing command stops the job, and the
AMP setup with it, at the step that needs attention. start_app.py serves the
Application.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable

STEPS = {
    "install": [[PY, "-m", "pip", "install", "--progress-bar", "off", "-r", "requirements.txt"],
                [PY, "scripts/fetch_models.py"]],
    "data": [[PY, "data/generate.py"], [PY, "scripts/check_ai.py"]],
    "check-warehouse": [[PY, "scripts/check_impala.py"]],
    "load-warehouse": [[PY, "scripts/load_impala.py"], [PY, "scripts/check_impala.py", "--queries"]],
}
WAREHOUSE = {"check-warehouse", "load-warehouse"}


def warehouse() -> bool:
    return os.environ.get("DATABASE_PROVIDER", "sqlite").strip().lower() == "impala"


def run(step: str) -> int:
    if step == "reset":
        shutil.rmtree(ROOT / "data" / "uploads", ignore_errors=True)
        return run("data") or run("load-warehouse")
    if step in WAREHOUSE and not warehouse():
        print(f"{step}: skipped, DATABASE_PROVIDER is not impala. The application uses SQLite in the project.")
        return 0
    for command in STEPS[step]:
        print("$", " ".join(Path(c).name if c == PY else c for c in command), flush=True)
        # Relay the output line by line: a job's kernel shows only what this process prints.
        process = subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for line in process.stdout:
            print(line, end="", flush=True)
        code = process.wait()
        if code:
            print(f"FAIL: {step} stopped at the command above (exit code {code}).", flush=True)
            return code
    print(f"PASS: {step}")
    return 0


def step(name: str) -> None:
    """Run one step from a Cloudera AI job. A failure raises, which marks the job, and the AMP setup, failed."""
    code = run(name)
    if code:
        raise RuntimeError(f"AMP step {name!r} failed with exit code {code}; see the output above.")


def start_application() -> None:
    """Serve the app from a Cloudera AI Application. The kernel already runs an event loop, so the server gets its own process."""
    print("$ python -m app.run", flush=True)
    code = subprocess.run([PY, "-m", "app.run"], cwd=ROOT).returncode
    raise RuntimeError(f"The application stopped with exit code {code}.")


def main() -> int:
    steps = [*STEPS, "reset"]
    if len(sys.argv) != 2 or sys.argv[1] not in steps:
        print(f"usage: python scripts/amp/setup.py {{{'|'.join(steps)}}}")
        return 2
    return run(sys.argv[1])


if __name__ == "__main__":
    sys.exit(main())
