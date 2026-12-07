"""Start the demo: python -m app.run. On Cloudera AI, scripts/amp/start_app.py runs this and it listens on CDSW_APP_PORT."""

import os
import sys
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parent.parent
# A Cloudera AI Application runs this file by path, which puts app/ on sys.path instead of the project root.
sys.path.insert(0, str(ROOT))


def main() -> None:
    port = int(os.environ.get("CDSW_APP_PORT") or os.environ.get("PORT") or 8000)
    host = os.environ.get("HOST", "127.0.0.1" if os.environ.get("CDSW_APP_PORT") else "0.0.0.0")
    uvicorn.run("app.main:app", host=host, port=port, app_dir=str(ROOT))


if __name__ == "__main__":
    main()
