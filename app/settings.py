"""Paths, the demo clock, the brand and the channel list. Read by the app and the generator."""

import os
import secrets
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

ENV_PATH = ROOT / ".env"


def load_dotenv() -> None:
    """Load .env without overriding variables that are already set. Never logs values.

    An empty variable counts as unset: an AMP defines its optional settings as
    empty project variables, and values saved from the app must still apply.
    """
    path = ENV_PATH
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if not os.environ.get(key.strip()):
            os.environ[key.strip()] = value.strip().strip('"').strip("'")


def save_env(values: dict) -> None:
    """Set variables in .env and in this process, keeping every other line of the file."""
    lines = ENV_PATH.read_text().splitlines() if ENV_PATH.exists() else []
    pending = dict(values)
    for i, line in enumerate(lines):
        key = line.split("=", 1)[0].strip()
        if "=" in line and not line.lstrip().startswith("#") and key in pending:
            lines[i] = f"{key}={pending.pop(key)}"
    lines += [f"{key}={value}" for key, value in pending.items()]
    ENV_PATH.write_text("\n".join(lines) + "\n")
    ENV_PATH.chmod(0o600)
    os.environ.update(values)


load_dotenv()


def _env(name: str, default: str) -> str:
    """A setting from the environment. Empty counts as unset, as AMP project variables can be empty."""
    return os.environ.get(name, "").strip() or default


# The demo clock. Every date in the demo, seeded or live, falls on or before
# this day: documents are judged against it, the seeded history ends on it, and
# live submissions are stamped with it plus the real time of day. Change it only
# if you regenerate the data with make reset.
DEMO_AS_OF = _env("DEMO_AS_OF", "2026-12-01")

# A field set is "readable" at or above this average OCR confidence.
READABLE_MIN = float(_env("READABLE_MIN", "0.5"))
# A rule may reject automatically only when the field it relies on was read at
# or above this confidence. Below it, the application goes to a reviewer.
CERTAIN_MIN = float(_env("CERTAIN_MIN", "0.85"))
# RapidFuzz token score (0-100) required for two names to count as the same.
NAME_MIN = float(_env("NAME_MIN", "90"))
# SFace cosine similarity at or above which a selfie matches the document photo.
# OpenCV publishes 0.363 for real photographs. On the 24 synthetic identities in
# this demo, independent selfies of the same person score 0.73 to 0.96 against
# the printed document photo, and the closest pair of different people 0.59.
FACE_MIN = float(_env("FACE_MIN", "0.65"))
# Applicants younger than this on DEMO_AS_OF are rejected.
ADULT_AGE = int(_env("ADULT_AGE", "18"))

# A fictional brand. It is not a real bank.
BANK_NAME = _env("BANK_NAME", "Meridian Bank")
PRODUCT_NAME = _env("PRODUCT_NAME", "Everyday Current Account")
BANK_DEMO_PASSWORD = _env("BANK_DEMO_PASSWORD", "demo")
# Fictional reviewers. The one signed in is written on every bank decision.
REVIEWERS = [name.strip() for name in _env(
    "BANK_REVIEWERS", "Nadia Farouk,Daniel Okafor,Priya Raman"
).split(",") if name.strip()]

CHANNELS = [
    ("mobile", "Mobile app"),
    ("web", "Web portal"),
    ("marina", "Marina branch"),
    ("creek", "Creek branch"),
    ("call-centre", "Call centre"),
    ("corporate", "Corporate desk"),
]

# Fictional cities of Demoland, with districts for synthetic addresses.
CITIES = {
    "Port Meridian": ["Marina", "Creek Side", "Old Harbour", "Palm Gardens", "Financial District"],
    "Eastvale": ["Al Noor", "Cedar Heights", "University Quarter", "Riverside"],
    "Northgate": ["Hillcrest", "Market Square", "Garden Row"],
    "Sandhaven": ["Lagoon View", "Coral Bay", "Dune Park"],
}
OCCUPATIONS = [
    "Accountant", "Architect", "Civil engineer", "Doctor", "Nurse", "Pharmacist", "Teacher", "Lecturer",
    "Software developer", "Data analyst", "Project manager", "Sales manager", "Marketing executive",
    "Operations supervisor", "Logistics coordinator", "Hospitality manager", "Retail store manager",
    "Business owner", "Lawyer", "HR specialist", "Graphic designer", "Electrician", "Chef",
    "Customer service officer", "Student", "Retired",
]


def sqlite_path() -> Path:
    return Path(os.environ.get("SQLITE_PATH", ROOT / "data" / "out" / "onboarding.db"))


def upload_dir() -> Path:
    return Path(os.environ.get("UPLOAD_DIR", ROOT / "data" / "uploads"))


def model_dir() -> Path:
    return Path(os.environ.get("MODEL_DIR", ROOT / "data" / "models"))


def demo_now() -> datetime:
    """The demo date with the real time of day, so live and seeded activity share one calendar."""
    return datetime.combine(datetime.fromisoformat(DEMO_AS_OF).date(), datetime.now().time()).replace(microsecond=0)


def session_secret() -> str:
    """SESSION_SECRET, or a secret kept in data/out so sign-ins survive a restart."""
    configured = os.environ.get("SESSION_SECRET", "").strip()
    if configured:
        return configured
    path = ROOT / "data" / "out" / ".session-secret"
    try:
        if path.exists():
            return path.read_text().strip()
        path.parent.mkdir(parents=True, exist_ok=True)
        value = secrets.token_hex(32)
        path.write_text(value)
        path.chmod(0o600)
        return value
    except OSError:
        return secrets.token_hex(32)

