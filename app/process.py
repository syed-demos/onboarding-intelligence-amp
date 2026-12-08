"""The onboarding workflow: duplicate check, submission, re-upload and bank decisions.

Every change of status writes an application_events row, so the bank can see
who changed what and when.
"""

import json
import random
import shutil
import time
import uuid
from datetime import date
from pathlib import Path

from app import messages
from app.db import insert_sql, query, row, transaction
from app.face import compare
from app.ocr import read_document
from app.settings import FACE_MIN, ROOT, demo_now, upload_dir
from app.verify import FAIL_LABELS, OPEN_STATUSES, doc_id, run_checks

REFERENCE_LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
# The processing stages the applicant watches, in order. Each is reported when it starts.
STAGES = [
    ("received", "Application received"),
    ("reading", "Reading identity document"),
    ("validating", "Validating document information"),
    ("face", "Verifying facial similarity"),
    ("finalising", "Completing application checks"),
]


class FaceUnresolved(ValueError):
    """Approval refused: the selfie still does not match the document photo."""


def now() -> str:
    return demo_now().strftime("%Y-%m-%d %H:%M:%S")


def new_reference(rng=random, day: date | None = None, taken: set | None = None) -> str:
    """OI-YYMMDD-XXXX, without characters that are easy to misread (0, O, 1, I, L)."""
    day = day or demo_now().date()
    while True:
        ref = f"OI-{day:%y%m%d}-" + "".join(rng.choice(REFERENCE_LETTERS) for _ in range(4))
        if taken is not None:
            if ref not in taken:
                taken.add(ref)
                return ref
        elif not query("SELECT 1 AS n FROM applications WHERE reference = ?", (ref,)):
            return ref


def new_account_number(rng=random) -> str:
    return "7001" + "".join(rng.choice("0123456789") for _ in range(8))


def find_duplicate(doc_number: str):
    """An open or approved application for this document, or an existing customer."""
    key = doc_id(doc_number)
    if not key:
        return None
    placeholders = ", ".join("?" * (len(OPEN_STATUSES) + 1))
    rows = query(
        f"""
        SELECT application_id, reference, status, declared_name, submitted_at FROM applications
        WHERE declared_doc_number = ? AND status IN ({placeholders})
        ORDER BY submitted_at DESC LIMIT 1
        """,
        (key, *OPEN_STATUSES, "approved"),
    )
    if rows:
        found = rows[0]
        kind = "existing_customer" if found["status"] == "approved" else "open_application"
        return {"kind": kind, **found}
    customers = query("SELECT customer_id, full_name FROM customers WHERE doc_number = ?", (key,))
    if customers:
        return {"kind": "existing_customer", "reference": "", "status": "approved", **customers[0]}
    return None


def contact_conflict(email: str, phone: str, doc_number: str) -> str:
    email, phone = (email or "").strip().lower(), (phone or "").strip()
    if not email and not phone:
        return ""
    rows = query(
        """
        SELECT reference FROM applications
        WHERE (email = ? OR phone = ?) AND declared_doc_number <> ?
        ORDER BY submitted_at DESC LIMIT 1
        """,
        (email, phone, doc_id(doc_number)),
    )
    return rows[0]["reference"] if rows else ""


def submit(form: dict, document: Path, selfie: Path, channel: str, progress=None) -> dict:
    """Run one application. Returns kind created, open_application or existing_customer.

    progress, if given, is called with each STAGES key as that stage starts.
    """
    report = progress or (lambda stage: None)
    report("received")
    duplicate = find_duplicate(form["doc_number"])
    if duplicate:
        return duplicate

    app_id = "APP-" + uuid.uuid4().hex[:10].upper()
    doc_path, selfie_path = _store(app_id, document, selfie)
    started = demo_now()
    report("reading")
    extracted = read_document(ROOT / doc_path)

    report("validating")
    read_number = doc_id((extracted.get("doc_number") or {}).get("value", ""))
    if read_number and read_number != doc_id(form["doc_number"]):
        duplicate = find_duplicate(read_number)
        if duplicate:
            return duplicate
    conflict = contact_conflict(form.get("email"), form.get("phone"), form["doc_number"])

    report("face")
    face = compare(ROOT / doc_path, ROOT / selfie_path if selfie_path else None, upload_dir() / app_id)
    extracted["face"] = face

    report("finalising")
    result = run_checks(_declared(form), extracted, face, conflict)
    elapsed_ms = max(1, int((demo_now() - started).total_seconds() * 1000))
    stamp = now()
    reference = new_reference()
    expiry = (extracted.get("expiry") or {}).get("value", "")
    customer = None
    account = ""
    if result["status"] == "approved":
        account = new_account_number()
        customer = _customer(form, app_id, account, stamp, expiry, selfie_path)
    message = messages.automatic(result["status"], result["failed"], form["name"], account, expiry)

    application = {
        "application_id": app_id,
        "reference": reference,
        "customer_id": customer["customer_id"] if customer else None,
        "channel": channel,
        "declared_name": form["name"].strip(),
        "declared_dob": form["dob"].strip(),
        "declared_doc_number": doc_id(form["doc_number"]),
        "doc_type": form["doc_type"],
        "nationality": (form.get("nationality") or "").strip(),
        "email": (form.get("email") or "").strip().lower(),
        "phone": (form.get("phone") or "").strip(),
        "doc_path": doc_path,
        "selfie_path": selfie_path,
        "extracted_json": json.dumps(extracted),
        "ocr_confidence": result["ocr_confidence"],
        "face_score": result["face_score"],
        "status": result["status"],
        "decision_source": "auto" if result["status"] != "under_review" else None,
        "customer_message": message,
        "reviewer_note": "",
        "submitted_at": stamp,
        "processed_at": stamp,
        "decided_at": stamp if result["status"] != "under_review" else None,
        "processing_ms": elapsed_ms,
        "is_live": 1,
        **_profile(form),
    }
    steps = [
        (insert_sql("applications"), row("applications", application)),
        (insert_sql("verification_results"), _check_rows(app_id, result["checks"], stamp)),
        (insert_sql("application_events"), _event(app_id, None, result["status"], "system", _event_note(result))),
    ]
    if customer:
        steps.append((insert_sql("customers"), row("customers", customer)))
    transaction(steps)
    return {"kind": "created", "application_id": app_id, "reference": reference, "status": result["status"]}


def reupload(application_id: str, document: Path | None, selfie: Path | None) -> None:
    """The applicant answers a request for information. The bank decides again."""
    app = get(application_id)
    if not app or app["status"] != "info_requested":
        raise ValueError("This application is not waiting for information")
    doc_path, selfie_path = app["doc_path"], app["selfie_path"]
    stamp_id = uuid.uuid4().hex[:6]
    if document:
        doc_path = _copy(document, f"{application_id}-doc-{stamp_id}")
    if selfie:
        selfie_path = _copy(selfie, f"{application_id}-selfie-{stamp_id}")
    extracted, face = _read(application_id, doc_path, selfie_path)
    form = {
        "name": app["declared_name"], "dob": app["declared_dob"],
        "doc_number": app["declared_doc_number"], "doc_type": app["doc_type"],
    }
    conflict = contact_conflict(app["email"], app["phone"], app["declared_doc_number"])
    result = run_checks(form, extracted, face, conflict)
    stamp = now()
    transaction([
        ("DELETE FROM verification_results WHERE application_id = ?", (application_id,)),
        (insert_sql("verification_results"), _check_rows(application_id, result["checks"], stamp)),
        (
            """
            UPDATE applications SET doc_path = ?, selfie_path = ?, extracted_json = ?, ocr_confidence = ?,
              face_score = ?, status = ?, customer_message = ?, processed_at = ?
            WHERE application_id = ?
            """,
            (doc_path, selfie_path, json.dumps(extracted), result["ocr_confidence"], result["face_score"],
             "under_review", messages.received_update(), stamp, application_id),
        ),
        (insert_sql("application_events"), _event(application_id, "info_requested", "under_review", "customer",
                                                  "Uploaded new " + " and ".join(
                                                      [n for n, f in (("document", document), ("selfie", selfie)) if f]
                                                  ))),
        (insert_sql("application_events"), _event(application_id, "under_review", "under_review", "system",
                                                  "Re-verified: " + _event_note(result))),
    ])


def face_unresolved(application_id: str) -> bool:
    rows = query("SELECT outcome FROM verification_results WHERE application_id = ? AND check_name = 'face_match'",
                 (application_id,))
    return bool(rows) and rows[0]["outcome"] == "fail"


def decide(application_id: str, action: str, note: str, reviewer: str = "") -> None:
    """A bank decision: approve, reject or request_info. reviewer is written as the event actor."""
    app = get(application_id)
    if not app:
        raise ValueError("Unknown application")
    if action not in {"approve", "reject", "request_info"}:
        raise ValueError("Unknown action")
    if action == "approve" and face_unresolved(application_id):
        raise FaceUnresolved(
            f"The selfie is below the facial similarity threshold of {FACE_MIN:.2f}. "
            "Request a replacement selfie and approve once it is re-verified."
        )
    stamp = now()
    status = {"approve": "approved", "reject": "rejected", "request_info": "info_requested"}[action]
    customer = None
    account = ""
    customer_id = app["customer_id"]
    if action == "approve":
        existing = query("SELECT customer_id, account_number FROM customers WHERE application_id = ?", (application_id,))
        if existing:
            customer_id, account = existing[0]["customer_id"], existing[0]["account_number"]
        else:
            account = new_account_number()
            customer = _customer(
                {"name": app["declared_name"], "dob": app["declared_dob"], "doc_type": app["doc_type"],
                 "doc_number": app["declared_doc_number"], "nationality": app["nationality"],
                 "email": app["email"], "phone": app["phone"], "address": app.get("address"),
                 "city": app.get("city"), "occupation": app.get("occupation")},
                application_id, account, stamp,
                expiry=(json.loads(app["extracted_json"] or "{}").get("expiry") or {}).get("value", ""),
                photo=app["selfie_path"],
            )
            customer_id = customer["customer_id"]
    message = messages.reviewer(action, note, app["declared_name"], account)
    decided = stamp if status != "info_requested" else None
    steps = [
        (
            """
            UPDATE applications SET status = ?, customer_id = ?, decision_source = ?, customer_message = ?,
              reviewer_note = ?, decided_at = ?
            WHERE application_id = ?
            """,
            (status, customer_id, "reviewer", message, (note or "").strip(), decided, application_id),
        ),
        (insert_sql("application_events"), _event(application_id, app["status"], status, reviewer or "bank",
                                                  (note or "").strip())),
    ]
    if customer:
        steps.append((insert_sql("customers"), row("customers", customer)))
    transaction(steps)


def get(application_id: str):
    rows = query("SELECT * FROM applications WHERE application_id = ?", (application_id,))
    return rows[0] if rows else None


def lookup(reference: str, dob: str):
    rows = query(
        "SELECT * FROM applications WHERE reference = ? AND declared_dob = ?",
        ((reference or "").strip().upper(), (dob or "").strip()),
    )
    return rows[0] if rows else None


def _declared(form: dict) -> dict:
    return {"name": form["name"], "dob": form["dob"], "doc_number": form["doc_number"], "doc_type": form["doc_type"]}


def _read(app_id: str, doc_path: str | None, selfie_path: str | None):
    if not doc_path:
        missing = "No document on file"
        return {"error": missing}, {"score": None, "document_face": False, "selfie_face": True, "error": missing}
    extracted = read_document(ROOT / doc_path)
    face = compare(ROOT / doc_path, ROOT / selfie_path if selfie_path else None, upload_dir() / app_id)
    extracted["face"] = face
    return extracted, face


def _store(app_id: str, document: Path, selfie: Path):
    return _copy(document, f"{app_id}-doc"), _copy(selfie, f"{app_id}-selfie") if selfie else None


def _copy(source: Path, stem: str) -> str:
    dest = upload_dir() / f"{stem}{source.suffix.lower() or '.png'}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(source, dest)
    try:
        return dest.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return dest.as_posix()


def _profile(form: dict) -> dict:
    return {key: (form.get(key) or "").strip() for key in ("address", "city", "occupation")}


def _customer(form: dict, app_id: str, account: str, stamp: str, expiry: str = "", photo: str | None = None) -> dict:
    return {
        **_profile(form),
        "photo_path": photo,
        "customer_id": "C-" + uuid.uuid4().hex[:8].upper(),
        "full_name": form["name"].strip(),
        "dob": form["dob"].strip(),
        "nationality": (form.get("nationality") or "").strip(),
        "doc_type": form["doc_type"],
        "doc_number": doc_id(form["doc_number"]),
        "doc_expiry": expiry,
        "email": (form.get("email") or "").strip().lower(),
        "phone": (form.get("phone") or "").strip(),
        "account_number": account,
        "source": "onboarding",
        "application_id": app_id,
        "created_at": stamp,
    }


def _check_rows(app_id: str, checks: list, stamp: str) -> list:
    return [
        row("verification_results", {
            "result_id": f"{app_id}-{check['check_name']}", "application_id": app_id,
            "check_name": check["check_name"], "outcome": check["outcome"],
            "expected": check["expected"], "found": check["found"], "checked_at": stamp,
        })
        for check in checks
    ]


def _event(app_id: str, from_status, to_status: str, actor: str, note: str = "") -> tuple:
    # Ids sort in the order events were written, because several can share one second.
    return row("application_events", {
        "event_id": f"EV-{time.time_ns():016X}{uuid.uuid4().hex[:4].upper()}", "application_id": app_id,
        "from_status": from_status, "to_status": to_status, "actor": actor, "note": note, "event_at": now(),
    })


def _event_note(result: dict) -> str:
    if not result["failed"]:
        return "All checks passed"
    notes = []
    for name in result["failed"]:
        label = FAIL_LABELS.get(name, name)
        if name == "face_match" and result.get("face_score") is not None:
            label += f" (score {result['face_score']:.2f}, threshold {FACE_MIN:.2f})"
        notes.append(label)
    return "; ".join(notes)
