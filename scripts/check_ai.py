"""Check the two AI models the demo depends on: the OCR engine and the face model.

Run this on a laptop and again in a Cloudera AI Workbench session. Each line
prints PASS or FAIL. Fix any failure before a customer meeting.
"""

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.face import compare, models_ready
from app.ocr import read_document
from app.settings import FACE_MIN
from app.verify import doc_id

SCENARIOS = ("1-approved", "2-rejected", "3-review")
FACE_EXPECTED = {"1-approved": True, "2-rejected": True, "3-review": False}


def main() -> int:
    where = "Cloudera AI Workbench" if any(k.startswith(("CDSW_", "ML_")) for k in os.environ) else "this machine"
    print(f"AI check on {where}")
    failed = False

    if not models_ready():
        print("FAIL face model: files missing. Run python scripts/fetch_models.py first.")
        failed = True

    for scenario in SCENARIOS:
        folder = ROOT / "data" / "scenarios" / scenario
        values_path = folder / "values.json"
        if not values_path.exists():
            print(f"FAIL {scenario}: missing {values_path}. Run make setup first.")
            failed = True
            continue
        values = json.loads(values_path.read_text())
        read = read_document(folder / values["document"])
        print(f"\n{scenario}  OCR confidence {read.get('mean_confidence')}  MRZ {read.get('mrz')}")
        expected = {
            "full_name": values["name"].upper(),
            "dob": values["dob"],
            "doc_number": doc_id(values["doc_number"]),
        }
        for key, want in expected.items():
            got = (read.get(key) or {}).get("value") or ""
            if key == "doc_number":
                got = doc_id(got)
            ok = got.upper() == want.upper()
            failed = failed or not ok
            print(f"  {'PASS' if ok else 'FAIL'} {key}: expected {want}, got {got or 'nothing'}")
        if read.get("error"):
            print(f"  FAIL OCR error: {read['error']}")
            failed = True

        if models_ready():
            face = compare(folder / values["document"], folder / values["selfie"])
            score = face.get("score")
            match = score is not None and score >= FACE_MIN
            ok = match == FACE_EXPECTED[scenario]
            failed = failed or not ok
            want = "match" if FACE_EXPECTED[scenario] else "no match"
            shown = f"{score:.2f}" if score is not None else face.get("error") or "no face"
            print(f"  {'PASS' if ok else 'FAIL'} face: expected {want} at {FACE_MIN:.2f}, score {shown}")

    print("\nPASS" if not failed else "\nFAIL")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
