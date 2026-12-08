"""Build the seeded demo database, the evidence for reviewable cases and 4 scenario packs.

The mix below is a design choice so every outcome is visible in a demo. It is
not an industry statistic. Every application that a reviewer touched or still has to touch has
a rendered document, a selfie and a face score measured by the real face model.
The rest of the history is rows only.

    make setup     creates .venv, installs dependencies, then runs this file
    make reset     runs it again and drops anything submitted during a demo
"""

import json
import random
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import messages
from app.db import COLUMNS, row
from app.face import compare
from app.ocr import read_document
from app.process import new_account_number, new_reference
from app.settings import CHANNELS, CITIES, DEMO_AS_OF, FACE_MIN, OCCUPATIONS, REVIEWERS
from app.verify import EXCEPTIONS, FAIL_LABELS, run_checks
from data.documents import id_number, identities, make_selfie, render

SEED = 42
LEGACY_CUSTOMERS = 300
# Live pipeline runs timed during generation; seeded processing times are drawn from them.
TIMING_SAMPLES = 24
# 1,000 applications by final outcome: 690 approved automatically, 80 approved
# by a reviewer, 110 rejected, 100 under review and 20 waiting for information.
MIX = {
    "auto_approved": 690,
    "review_approved": 80,
    "rejected_expired": 70,
    "rejected_underage": 10,
    "rejected_mrz": 10,
    "review_rejected": 20,
    "under_review": 100,
    "info_requested": 20,
}
OPEN_OUTCOMES = ("under_review", "info_requested")
REVIEWED_OUTCOMES = ("review_approved", "review_rejected", "under_review", "info_requested")
# Completed applications that also get documents, so a few closed cases can be opened too.
EVIDENCE_EXTRA = {"auto_approved": 20, "rejected_expired": 10}
# Why an application went to a person. Face mismatches lean to the Mobile app.
REVIEW_REASONS = [("face", 0.5), ("details", 0.35), ("readable", 0.15)]
# Before this time on the demo day, so seeded activity never looks later than a live demo.
TODAY_LAST_HOUR = 8
# Applications still open were submitted within this many days of the demo date.
OPEN_WINDOW_DAYS = 7

NAMES = {
    ("arab", "M"): (["Khalid", "Yousef", "Faisal", "Hamad", "Saeed", "Tariq", "Rashid", "Nabil", "Majed", "Ziad",
                     "Samir", "Adel", "Hani", "Walid", "Bilal", "Mahmoud"],
                    ["Haddad", "Khoury", "Saleh", "Aziz", "Farouk", "Hamdan", "Qasim", "Mansour", "Darwish",
                     "Suleiman", "Jaber", "Halabi", "Karam", "Najjar", "Abboud", "Shami"]),
    ("arab", "F"): (["Fatima", "Mariam", "Noura", "Huda", "Reem", "Amal", "Rania", "Salma", "Dana", "Hessa", "Lina",
                     "Yasmin", "Samira", "Aisha", "Hala", "Rasha"],
                    ["Haddad", "Khoury", "Saleh", "Aziz", "Farouk", "Hamdan", "Qasim", "Mansour", "Darwish",
                     "Suleiman", "Jaber", "Halabi", "Karam", "Najjar", "Abboud", "Shami"]),
    ("south_asian", "M"): (["Arjun", "Rahul", "Vikram", "Sanjay", "Imran", "Anil", "Rohan", "Suresh", "Kiran",
                            "Abdul", "Naveen", "Ravi", "Ajay", "Harish"],
                           ["Sharma", "Nair", "Menon", "Iyer", "Khan", "Qureshi", "Patel", "Reddy", "Pillai",
                            "Chaudhry", "Siddiqui", "Das", "Kapoor", "Joshi", "Rao", "Malik"]),
    ("south_asian", "F"): (["Anjali", "Divya", "Kavya", "Ayesha", "Sana", "Neha", "Meera", "Lakshmi", "Farah",
                            "Pooja", "Shreya", "Zainab", "Nisha", "Deepa", "Rekha"],
                           ["Sharma", "Nair", "Menon", "Iyer", "Khan", "Qureshi", "Patel", "Reddy", "Pillai",
                            "Chaudhry", "Siddiqui", "Das", "Kapoor", "Joshi", "Rao", "Malik"]),
    ("east_asian", "M"): (["Wei", "Jun", "Hiroshi", "Kenji", "Minho", "Hao", "Lei", "Takumi", "Jian", "Sungho"],
                          ["Chen", "Wang", "Zhang", "Tanaka", "Sato", "Kim", "Park", "Liu", "Huang", "Yamamoto"]),
    ("east_asian", "F"): (["Mei", "Yuki", "Hana", "Jiwoo", "Xiu", "Lin", "Sakura", "Yan", "Eunji", "Aiko"],
                          ["Chen", "Wang", "Zhang", "Tanaka", "Sato", "Kim", "Park", "Liu", "Huang", "Yamamoto"]),
    ("southeast_asian", "M"): (["Jose", "Paolo", "Rafael", "Miguel", "Arnel", "Ramon", "Minh", "Tuan", "Hafiz"],
                               ["Santos", "Reyes", "Cruz", "Bautista", "Mendoza", "Nguyen", "Tran", "Ismail"]),
    ("southeast_asian", "F"): (["Maria", "Angelica", "Kristine", "Joy", "Liza", "Linh", "Mai", "Nurul", "Siti"],
                               ["Santos", "Reyes", "Cruz", "Bautista", "Mendoza", "Nguyen", "Tran", "Ismail"]),
    ("african", "M"): (["Kwame", "Chinedu", "Tunde", "Samuel", "Kofi", "Emeka", "Abebe", "Musa", "Joseph"],
                       ["Mensah", "Adeyemi", "Boateng", "Nwosu", "Tesfaye", "Mwangi", "Otieno", "Diallo", "Bello"]),
    ("african", "F"): (["Amara", "Ngozi", "Abena", "Chiamaka", "Fatou", "Wanjiru", "Zawadi", "Efua", "Adaeze"],
                       ["Mensah", "Adeyemi", "Boateng", "Nwosu", "Tesfaye", "Mwangi", "Otieno", "Diallo", "Bello"]),
    ("european", "M"): (["James", "Thomas", "Lukas", "Matteo", "Pierre", "Erik", "Oliver", "Stefan", "Marco"],
                        ["Turner", "Muller", "Rossi", "Dubois", "Larsen", "Novak", "Fischer", "Bennett", "Moreau"]),
    ("european", "F"): (["Emma", "Sophie", "Anna", "Clara", "Elena", "Ingrid", "Laura", "Charlotte", "Marta"],
                        ["Turner", "Muller", "Rossi", "Dubois", "Larsen", "Novak", "Fischer", "Bennett", "Moreau"]),
}

SCENARIOS = [
    {
        "id": "1-approved", "title": "Instant approval", "expected": "approved",
        "full_name": "Omar Hassan", "dob": "1988-03-15", "declared_dob": "1988-03-15", "sex": "M",
        "doc_type": "passport", "doc_number": "300000001", "doc_expiry": "2030-06-01",
        "portrait": "omar.png", "selfie_of": "omar", "channel": "web",
        "email": "omar.hassan@example.com", "phone": "+000 50 100 0001",
        "address": "Apartment 1204, Harbour Tower, Street 18, Marina", "city": "Port Meridian",
        "occupation": "Civil engineer",
        "hint": "Valid passport and a matching selfie",
    },
    {
        "id": "2-rejected", "title": "Automatic rejection", "expected": "rejected",
        "full_name": "Sara Nasser", "dob": "1992-07-22", "declared_dob": "1992-07-22", "sex": "F",
        "doc_type": "id_card", "doc_number": id_number(1992, 3000002), "doc_expiry": "2025-01-15",
        "portrait": "sara.png", "selfie_of": "sara", "channel": "mobile",
        "email": "sara.nasser@example.com", "phone": "+000 50 100 0002",
        "address": "Villa 7, Street 3, Cedar Heights", "city": "Eastvale", "occupation": "Pharmacist",
        "hint": "Identity card expired in 2025",
    },
    {
        "id": "3-review", "title": "Face mismatch", "expected": "under_review",
        "full_name": "Ahmed Karim", "dob": "1985-11-02", "declared_dob": "1985-11-02", "sex": "M",
        "doc_type": "passport", "doc_number": "300000003", "doc_expiry": "2029-04-10",
        "portrait": "ahmed.png", "selfie_of": "p14", "replacement_of": "ahmed", "channel": "mobile",
        "email": "ahmed.karim@example.com", "phone": "+000 50 100 0003",
        "address": "Apartment 305, Palm Court, Street 41, Palm Gardens", "city": "Port Meridian",
        "occupation": "Operations supervisor",
        "hint": "The selfie is a different person. Resolve it with a replacement selfie",
    },
    {
        "id": "4-duplicate", "title": "Duplicate application", "expected": "existing_customer",
        "same_as": "1-approved", "hint": "Omar applies again after Instant approval",
    },
]

OUT_DIR = ROOT / "data" / "out"
DB_PATH = OUT_DIR / "onboarding.db"
SPECIMENS = ROOT / "data" / "specimens"


def main() -> None:
    rng = random.Random(SEED)
    for folder in ("specimens", "selfies"):
        shutil.rmtree(ROOT / "data" / folder, ignore_errors=True)
    # Addresses, occupations and photos come from their own sequence, so they never
    # change which documents, selfies and outcomes the main sequence produces.
    profiles = random.Random(SEED + 2)
    tables = {name: [] for name in COLUMNS}
    tables["customers"].extend(legacy_customers(rng, profiles))
    timings = measure_pipeline(random.Random(SEED + 1), identities())
    print(f"Measured the pipeline on {len(timings)} documents: "
          f"{min(timings)}–{max(timings)} ms, mean {sum(timings) // len(timings)} ms")
    build_history(rng, tables, timings, profiles)
    write_database(tables)
    con = sqlite3.connect(DB_PATH)
    figures = summarise(con)
    con.close()
    write_scenarios()
    print(f"Wrote {DB_PATH}")
    print(json.dumps(figures, indent=2))


def person_name(rng: random.Random, region: str, gender: str) -> str:
    first, last = NAMES[(region, gender)]
    return f"{rng.choice(first)} {rng.choice(last)}"


def email_for(full_name: str, n: int) -> str:
    """first.last plus a serial, so two people with the same name never share an address."""
    return f"{full_name.lower().replace(' ', '.')}{n}@example.com"


def random_identity(rng: random.Random) -> dict:
    region, gender = rng.choice(list(NAMES))
    return {"region": region, "gender": gender, "age": rng.randint(20, 66)}


def profile(rng: random.Random, who: dict) -> dict:
    """A synthetic home address in a fictional Demoland city, an occupation and a portrait on file."""
    city = rng.choice(list(CITIES))
    district = rng.choice(CITIES[city])
    if rng.random() < 0.7:
        tower = rng.choice(["Harbour", "Palm", "Cedar", "Pearl", "Horizon", "Crescent", "Lotus", "Summit"])
        address = f"Apartment {rng.randint(1, 32)}{rng.randint(1, 12):02d}, {tower} Tower, Street {rng.randint(1, 60)}"
    else:
        address = f"Villa {rng.randint(1, 140)}, Street {rng.randint(1, 60)}"
    age = who["age"]
    if age < 23 and rng.random() < 0.6:
        occupation = "Student"
    elif age >= 62 and rng.random() < 0.6:
        occupation = "Retired"
    else:
        occupation = rng.choice([o for o in OCCUPATIONS if o not in ("Student", "Retired")])
    return {"address": f"{address}, {district}", "city": city, "occupation": occupation,
            "photo_path": f"data/faces/{who.get('id') or portrait_for(who)}.png"}


def portrait_for(who: dict) -> str:
    """The synthetic portrait closest to a person without one: same gender, same region if possible, nearest age.

    The three scenario applicants are left out so their faces only appear in their own story.
    """
    pool = [f for f in identities() if f["gender"] == who["gender"] and f["id"] not in ("omar", "sara", "ahmed")]
    same_region = [f for f in pool if f["region"] == who["region"]] or pool
    return min(same_region, key=lambda f: abs(f["age"] - who["age"]))["id"]


def legacy_customers(rng: random.Random, profiles: random.Random) -> list:
    """Customers the bank already had before the 30-day history."""
    out = []
    first_day = date(2016, 1, 4)
    span = (date.fromisoformat(DEMO_AS_OF) - timedelta(days=60) - first_day).days
    for n in range(1, LEGACY_CUSTOMERS + 1):
        who = random_identity(rng)
        dob = f"{1955 + n % 45:04d}-{n % 12 + 1:02d}-{n % 27 + 1:02d}"
        who["age"] = int(DEMO_AS_OF[:4]) - int(dob[:4])
        passport = n % 2 == 0
        joined = first_day + timedelta(days=profiles.randint(0, span))
        full_name = person_name(rng, who["region"], who["gender"])
        out.append({
            **profile(profiles, who),
            "customer_id": f"C-{n:06d}",
            "full_name": full_name,
            "dob": dob,
            "nationality": "Demoland",
            "doc_type": "passport" if passport else "id_card",
            "doc_number": f"1{n:08d}" if passport else id_number(int(dob[:4]), 1000000 + n),
            "doc_expiry": f"{2028 + n % 6:04d}-{n % 12 + 1:02d}-15",
            "email": email_for(full_name, 5000 + n),
            "phone": f"+000 50 {n // 1000:03d} {n % 1000:04d}",
            "account_number": new_account_number(rng),
            "source": "existing",
            "application_id": None,
            "created_at": f"{joined} {profiles.randint(8, 16):02d}:{profiles.randint(0, 59):02d}:00",
        })
    return out


def measure_pipeline(rng: random.Random, faces: list) -> list:
    """Time the live pipeline (OCR, face comparison, rules) on freshly rendered documents, in milliseconds.

    Seeded applications draw their processing time from these measurements, so
    the average on the Executive Overview is measured on this machine, not typed in.
    """
    samples = []
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        for n in range(TIMING_SAMPLES + 1):
            identity = faces[n % len(faces)]
            person = applicant(rng, 900000 + n, identity, date.fromisoformat(DEMO_AS_OF))
            doc, selfie = folder / f"{n}-doc.png", folder / f"{n}-selfie.jpg"
            render(person, doc, weighted(rng, [("photo", 0.6), ("rotated", 0.2), ("clean", 0.2)]), seed=n)
            make_selfie(identity["id"], selfie, seed=n)
            declared = {"name": person["full_name"], "dob": person["dob"], "doc_number": person["doc_number"],
                        "doc_type": person["doc_type"]}
            started = time.perf_counter()
            extracted = read_document(doc)
            face = compare(doc, selfie, folder / str(n))
            extracted["face"] = face
            run_checks(declared, extracted, face, "", DEMO_AS_OF)
            if n:  # the first run loads the models
                samples.append(max(1, int((time.perf_counter() - started) * 1000)))
    return samples


def build_history(rng: random.Random, tables: dict, timings: list, profiles: random.Random) -> None:
    as_of = date.fromisoformat(DEMO_AS_OF)
    days = [as_of - timedelta(days=29 - i) for i in range(30)]
    # Weekends are quieter, volume grows gently over the month, and the demo day
    # has only its morning so far.
    weights = [(0.4 if d.weekday() >= 5 else 1) * (0.85 + 0.3 * i / 29) * rng.uniform(0.85, 1.15)
               for i, d in enumerate(days)]
    weights[-1] *= (TODAY_LAST_HOUR + 1) / 12
    outcomes = [name for name, count in MIX.items() for _ in range(count)]
    rng.shuffle(outcomes)
    closed = [o for o in outcomes if o not in OPEN_OUTCOMES]
    open_ = [o for o in outcomes if o in OPEN_OUTCOMES]
    slots = []
    for day, count in zip(days, allocate(len(outcomes), weights)):
        slots.extend([day] * count)
    # Open cases are recent: a queue, not a backlog. They take slots from the last
    # week, so recent days keep their volume but open fewer accounts so far.
    recent = [i for i, day in enumerate(slots) if day >= days[-OPEN_WINDOW_DAYS]]
    open_slots = set(rng.sample(recent, len(open_)))
    earlier = [day for i, day in enumerate(slots) if i not in open_slots]
    rng.shuffle(earlier)
    day_pool = earlier + [slots[i] for i in sorted(open_slots)]

    extra = dict(EVIDENCE_EXTRA)
    faces = identities()
    matrix = FaceMatrix(faces)
    taken = set()
    rows = []
    for serial, (outcome, day) in enumerate(zip(closed + open_, day_pool), start=1):
        last_hour = TODAY_LAST_HOUR if day == as_of else 19
        if day == as_of and outcome in ("review_approved", "review_rejected", "info_requested"):
            last_hour -= 1  # leaves room for the reviewer's actions before TODAY_LAST_HOUR ends
        when = datetime(day.year, day.month, day.day, rng.randint(0 if day == as_of else 8, last_hour),
                        rng.randint(0, 59), rng.randint(0, 59))
        evidence = outcome in REVIEWED_OUTCOMES
        if not evidence and extra.get(outcome, 0) > 0 and day >= days[-10]:
            extra[outcome] -= 1
            evidence = True
        rows.append((when, serial, outcome, evidence))
    # Applications are numbered in the order they arrived.
    rows.sort()
    for when, serial, outcome, evidence in rows:
        identity = rng.choice(faces) if evidence else random_identity(rng)
        person = applicant(rng, serial, identity, when.date())
        person.update(profile(profiles, identity))
        add(rng, tables, taken, person, outcome, when, pick_channel(rng, outcome), rng.choice(timings),
            matrix if evidence else None)

    if len(tables["applications"]) != 1000:
        raise SystemExit(f"Expected 1000 applications, built {len(tables['applications'])}")


def applicant(rng: random.Random, n: int, identity: dict, on: date) -> dict:
    year = on.year - identity["age"] + rng.randint(-2, 2)
    dob = f"{year:04d}-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}"
    passport = rng.random() < 0.5
    full_name = person_name(rng, identity["region"], identity["gender"])
    return {
        "full_name": full_name,
        "dob": dob,
        "sex": identity["gender"],
        "identity": identity.get("id"),
        "portrait": f"{identity['id']}.png" if identity.get("id") else None,
        "doc_type": "passport" if passport else "id_card",
        "doc_number": f"2{n:08d}" if passport else id_number(int(dob[:4]), 2000000 + n),
        "doc_expiry": f"{2028 + rng.randint(0, 5):04d}-{rng.randint(1, 12):02d}-15",
        "email": email_for(full_name, n),
        "phone": f"+000 55 {n // 1000:03d} {n % 1000:04d}",
    }


class FaceMatrix:
    """Scores between each document portrait and each identity's selfie, to pick convincing mismatches."""

    def __init__(self, faces: list):
        import cv2

        from app.face import _largest_face, _load, _models

        _, recognizer = _models()

        def feature(path):
            image = _load(path)
            return recognizer.feature(recognizer.alignCrop(image, _largest_face(image)))

        folder = ROOT / "data" / "faces"
        portraits = {f["id"]: feature(folder / f"{f['id']}.png") for f in faces}
        selfies = {f["id"]: feature(folder / f"{f['id']}-selfie.jpg") for f in faces}
        self.faces = faces
        self.score = {
            (a, b): recognizer.match(portraits[a], selfies[b], cv2.FaceRecognizerSF_FR_COSINE)
            for a in portraits for b in selfies
        }

    def impostor(self, rng: random.Random, identity: dict) -> str:
        """Someone of the same gender whose selfie is clearly below the threshold."""
        candidates = [f["id"] for f in self.faces if f["id"] != identity["id"] and f["gender"] == identity["gender"]
                      and self.score[(identity["id"], f["id"])] < FACE_MIN - 0.2]
        return rng.choice(candidates)


def evidence_files(rng, app_id, person, reason, wrong_selfie, matrix):
    """Render the document and selfie, and measure the face score with the real model."""
    quality = rng.choice(["blurry", "glare", "obscured"]) if reason == "readable" else \
        weighted(rng, [("photo", 0.6), ("rotated", 0.2), ("clean", 0.2)])
    doc = SPECIMENS / f"{app_id}-doc.png"
    selfie = SPECIMENS / f"{app_id}-selfie.jpg"
    face_of = matrix.impostor(rng, {"id": person["identity"], "gender": person["sex"]}) if wrong_selfie \
        else person["identity"]
    make_selfie(face_of, selfie, seed=rng.randint(0, 10**6))
    render(person, doc, quality, seed=rng.randint(0, 10**6))
    face = compare(doc, selfie, SPECIMENS / app_id)
    # A genuine selfie occasionally lands under the threshold against a badly photographed
    # document (heavy blur, a strong angle). Keep the case about its intended reason:
    # re-photograph the document, and fall back to a clean scan.
    fallbacks = ["glare", "clean"] if quality == "blurry" else [quality, "clean"]
    while not wrong_selfie and (face["score"] or 0) < FACE_MIN and fallbacks:
        render(person, doc, fallbacks.pop(0), seed=rng.randint(0, 10**6))
        face = compare(doc, selfie, SPECIMENS / app_id)
    if face["score"] is None:
        raise SystemExit(f"No face found for {app_id}: {face}")
    if (face["score"] >= FACE_MIN) == wrong_selfie:
        raise SystemExit(f"{app_id} scored {face['score']} against threshold {FACE_MIN} (wrong selfie {wrong_selfie})")
    return doc.relative_to(ROOT).as_posix(), selfie.relative_to(ROOT).as_posix(), face["score"]


def add(rng, tables, taken, person, outcome, when, channel, processing_ms, matrix=None):
    stamp = when.strftime("%Y-%m-%d %H:%M:%S")
    app_id = f"APP-{len(tables['applications']) + 1:06d}"
    reference = new_reference(rng, when.date(), taken)
    declared_dob = person["dob"]
    extracted_dob = person["dob"]
    expiry = person["doc_expiry"]
    doc_type = person["doc_type"]
    mrz = "valid"
    confidence = round(rng.uniform(0.93, 0.99), 2)
    face = round(rng.uniform(0.74, 0.96), 4)
    reviewed = outcome in REVIEWED_OUTCOMES
    reason = weighted(rng, REVIEW_REASONS) if reviewed else ""
    if reason == "details":
        declared_dob = shift_dob(person["dob"])
    elif reason == "readable":
        confidence = round(rng.uniform(0.3, 0.45), 2)
    elif outcome == "rejected_expired":
        expiry = f"{2023 + rng.randint(0, 2):04d}-{rng.randint(1, 12):02d}-15"
        if expiry >= DEMO_AS_OF:
            expiry = "2024-06-01"
    elif outcome == "rejected_underage":
        extracted_dob = declared_dob = f"{int(DEMO_AS_OF[:4]) - 16:04d}-{rng.randint(1, 12):02d}-10"
    elif outcome == "rejected_mrz":
        doc_type = "passport"
        mrz = "invalid"

    # A face mismatch that was approved was resolved with a replacement selfie first.
    resolved_face = reason == "face" and outcome == "review_approved"
    first_face = round(rng.uniform(0.05, FACE_MIN - 0.2), 4) if reason == "face" else face
    doc_path = selfie_path = None
    if matrix is not None:
        shown = dict(person, doc_expiry=expiry, doc_type=doc_type)
        wrong = reason == "face" and not resolved_face
        doc_path, selfie_path, measured = evidence_files(rng, app_id, shown, reason, wrong, matrix)
        if wrong:
            first_face = measured
        face = measured
    elif reason == "face" and not resolved_face:
        face = first_face

    def field(value):
        return {"value": value, "confidence": confidence}

    def extracted_with(score):
        return {
            "full_name": field(person["full_name"].upper()),
            "dob": field(extracted_dob),
            "doc_number": field(person["doc_number"]),
            "expiry": field(expiry),
            "nationality": field("DEMOLAND"),
            "doc_type": doc_type,
            "mean_confidence": confidence,
            "mrz": mrz if doc_type == "passport" else "missing",
            "mrz_confidence": confidence if doc_type == "passport" else 0.0,
            "mrz_used": doc_type == "passport" and mrz == "valid",
            "face": {"score": score, "document_face": True, "selfie_face": True, "error": ""},
            "seeded": True,
        }

    declared = {"name": person["full_name"], "dob": declared_dob, "doc_number": person["doc_number"], "doc_type": doc_type}
    first = run_checks(declared, extracted_with(first_face), {"score": first_face, "document_face": True,
                                                             "selfie_face": True}, "", DEMO_AS_OF)
    automatic = {"auto_approved": "approved"}.get(outcome) or ("rejected" if outcome.startswith("rejected") else "under_review")
    if first["status"] != automatic:
        raise SystemExit(f"{outcome} produced {first['status']}: {first['failed']}")
    extracted = extracted_with(face)
    result = run_checks(declared, extracted, extracted["face"], "", DEMO_AS_OF) if resolved_face else first

    status = {"review_approved": "approved", "review_rejected": "rejected"}.get(outcome, automatic)
    if outcome == "info_requested":
        status = "info_requested"
    decided_at = None
    decision_source = "auto" if automatic != "under_review" else None
    note = ""
    account = ""
    customer_id = None
    events = [(None, automatic, "system", event_note(first), stamp)]
    if automatic != "under_review":
        decided_at = stamp
    if reviewed and status != "under_review":
        reviewer = rng.choice(REVIEWERS)
        # On the demo day every step is quick, so seeded activity ends before a live demo starts.
        today = when.date() == date.fromisoformat(DEMO_AS_OF)

        def gap(low: int, high: int) -> timedelta:
            return timedelta(minutes=rng.randint(2, 12) if today else rng.randint(low, high))

        later = when + gap(20, 240)
        request = next(n for check, _, _, n in EXCEPTIONS if check in first["failed"])
        if resolved_face:
            events.append(("under_review", "info_requested", reviewer, request, fmt(later)))
            later += gap(10, 90)
            events.append(("info_requested", "under_review", "customer", "Uploaded new selfie", fmt(later)))
            events.append(("under_review", "under_review", "system", "Re-verified: " + event_note(result), fmt(later)))
            later += gap(5, 60)
        note = {
            "approved": "Checked the photo and details against the document.",
            "rejected": {"face": "No matching selfie was provided.",
                         "readable": "The document could not be verified from the photo."}.get(
                reason, "The applicant could not confirm the details."),
            "info_requested": request,
        }[status]
        if resolved_face:
            note = "Replacement selfie matches the document photo."
        events.append(("under_review", status, reviewer, note, fmt(later)))
        if status != "info_requested":
            decided_at = fmt(later)

    if status == "approved":
        account = new_account_number(rng)
        customer_id = f"C-{len(tables['customers']) + 1:06d}"
        tables["customers"].append({
            "customer_id": customer_id, "full_name": person["full_name"], "dob": person["dob"],
            "nationality": "Demoland", "doc_type": doc_type, "doc_number": person["doc_number"],
            "doc_expiry": expiry, "email": person["email"], "phone": person["phone"],
            "account_number": account, "source": "onboarding", "application_id": app_id,
            "created_at": decided_at, "address": person["address"], "city": person["city"],
            "occupation": person["occupation"], "photo_path": person["photo_path"],
        })
    if decision_source == "auto" or status == "under_review":
        message = messages.automatic(status, first["failed"], person["full_name"], account, expiry)
    else:
        decision_source = "reviewer"
        action = {"approved": "approve", "rejected": "reject", "info_requested": "request_info"}[status]
        message = messages.reviewer(action, note, person["full_name"], account)

    tables["applications"].append({
        "application_id": app_id, "reference": reference, "customer_id": customer_id, "channel": channel,
        "declared_name": person["full_name"], "declared_dob": declared_dob,
        "declared_doc_number": person["doc_number"], "doc_type": doc_type, "nationality": "Demoland",
        "email": person["email"], "phone": person["phone"], "doc_path": doc_path, "selfie_path": selfie_path,
        "extracted_json": json.dumps(extracted), "ocr_confidence": confidence, "face_score": face,
        "status": status, "decision_source": decision_source, "customer_message": message,
        "reviewer_note": note, "submitted_at": stamp, "processed_at": stamp, "decided_at": decided_at,
        "processing_ms": processing_ms,
        "is_live": 0, "address": person["address"], "city": person["city"], "occupation": person["occupation"],
    })
    for check in result["checks"]:
        tables["verification_results"].append({
            "result_id": f"{app_id}-{check['check_name']}", "application_id": app_id,
            "check_name": check["check_name"], "outcome": check["outcome"],
            "expected": check["expected"], "found": check["found"], "checked_at": stamp,
        })
    for i, (frm, to, actor, text, at) in enumerate(events):
        tables["application_events"].append({
            "event_id": f"EV-{app_id[4:]}-{i}", "application_id": app_id, "from_status": frm,
            "to_status": to, "actor": actor, "note": text, "event_at": at,
        })


def event_note(result: dict) -> str:
    if not result["failed"]:
        return "All checks passed"
    notes = []
    for name in result["failed"]:
        label = FAIL_LABELS[name]
        if name == "face_match":
            label += f" (score {result['face_score']:.2f}, threshold {FACE_MIN:.2f})"
        notes.append(label)
    return "; ".join(notes)


def fmt(when: datetime) -> str:
    return when.strftime("%Y-%m-%d %H:%M:%S")


def write_database(tables: dict) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if DB_PATH.exists():
        DB_PATH.unlink()
    con = sqlite3.connect(DB_PATH)
    con.executescript((ROOT / "sql" / "sqlite.sql").read_text())
    for table, columns in COLUMNS.items():
        con.executemany(
            f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
            [row(table, values) for values in tables[table]],
        )
    con.commit()
    con.close()


def write_scenarios() -> None:
    base = ROOT / "data" / "scenarios"
    if base.exists():
        shutil.rmtree(base)
    by_id = {s["id"]: s for s in SCENARIOS}
    for scenario in SCENARIOS:
        source = by_id[scenario["same_as"]] if "same_as" in scenario else scenario
        folder = base / scenario["id"]
        render(source, folder / "document.png")
        make_selfie(source["selfie_of"], folder / "selfie.jpg", seed=len(scenario["id"]))
        values = {
            "id": scenario["id"],
            "title": scenario["title"],
            "hint": scenario["hint"],
            "expected": scenario["expected"],
            "name": source["full_name"],
            "dob": source["declared_dob"],
            "doc_number": source["doc_number"],
            "doc_type": source["doc_type"],
            "nationality": "Demoland",
            "email": source["email"],
            "phone": source["phone"],
            "address": source["address"],
            "city": source["city"],
            "occupation": source["occupation"],
            "channel": source["channel"],
            "document": "document.png",
            "selfie": "selfie.jpg",
        }
        if source.get("replacement_of"):
            make_selfie(source["replacement_of"], folder / "replacement-selfie.jpg", seed=7)
            values["replacement"] = "replacement-selfie.jpg"
        (folder / "values.json").write_text(json.dumps(values, indent=2) + "\n")


def summarise(con: sqlite3.Connection) -> dict:
    total = scalar(con, "SELECT COUNT(*) FROM applications")
    auto = scalar(con, "SELECT COUNT(*) FROM applications WHERE status = 'approved' AND decision_source = 'auto'")
    approved = scalar(con, "SELECT COUNT(*) FROM applications WHERE status = 'approved'")
    rejected = scalar(con, "SELECT COUNT(*) FROM applications WHERE status = 'rejected'")
    open_ = scalar(con, "SELECT COUNT(*) FROM applications WHERE status IN ('under_review', 'info_requested')")
    today = scalar(con, "SELECT COUNT(*) FROM applications WHERE substr(submitted_at, 1, 10) = ?", (DEMO_AS_OF,))
    avg_ms = scalar(con, "SELECT AVG(processing_ms) FROM applications")
    mobile_face = scalar(con, """
        SELECT COUNT(*) FROM applications a JOIN application_events e ON e.application_id = a.application_id
        WHERE a.channel = 'mobile' AND e.from_status IS NULL AND e.note LIKE 'Selfie does not match%'
    """)
    marina_expired = scalar(con, """
        SELECT COUNT(*) FROM applications a JOIN verification_results v ON v.application_id = a.application_id
        WHERE a.channel = 'marina' AND v.check_name = 'document_not_expired' AND v.outcome = 'fail'
    """)
    return {
        "total": total,
        "today": today,
        "auto_rate": round(auto * 100 / total, 1),
        "approved": approved,
        "rejected_rate": round(rejected * 100 / total, 1),
        "open": open_,
        "avg_seconds": round(avg_ms / 1000, 1),
        "mobile_face_reviews": mobile_face,
        "marina_expired": marina_expired,
        "as_of": DEMO_AS_OF,
    }


def pick_channel(rng: random.Random, outcome: str) -> str:
    roll = rng.random()
    if outcome == "rejected_expired" and roll < 0.6:
        return "marina"
    if outcome in REVIEWED_OUTCOMES and roll < 0.45:
        return "mobile"
    return rng.choice([c[0] for c in CHANNELS])


def weighted(rng: random.Random, options: list) -> str:
    roll = rng.random()
    total = 0.0
    for value, weight in options:
        total += weight
        if roll < total:
            return value
    return options[-1][0]


def shift_dob(iso: str) -> str:
    year, month, day = [int(part) for part in iso.split("-")]
    day = 1 if day > 1 else 2
    return f"{year:04d}-{month:02d}-{day:02d}"


def allocate(total: int, weights: list) -> list:
    scale = total / sum(weights)
    raw = [weight * scale for weight in weights]
    counts = [int(value) for value in raw]
    leftover = total - sum(counts)
    order = sorted(range(len(raw)), key=lambda i: raw[i] - counts[i], reverse=True)
    for i in order[:leftover]:
        counts[i] += 1
    return counts


def scalar(con, sql, params=()):
    return con.execute(sql, params).fetchone()[0]


if __name__ == "__main__":
    main()
