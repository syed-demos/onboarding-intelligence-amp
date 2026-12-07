"""The onboarding rules and one outcome.

AI reads the document and compares the faces. These rules turn what was read
into a decision. Only hard facts reject: an expired document, an applicant
under the minimum age, or a passport MRZ whose check digits fail, and only when
the field behind the fact was read with confidence. Anything uncertain goes to
a person.
"""

import re
from datetime import date

from rapidfuzz import fuzz

from app.settings import ADULT_AGE, CERTAIN_MIN, DEMO_AS_OF, FACE_MIN, NAME_MIN, READABLE_MIN

CHECK_LABELS = {
    "document_readable": "Document readability",
    "document_not_expired": "Document validity",
    "mrz_valid": "Passport MRZ",
    "details_match": "Personal information match",
    "adult": f"Age eligibility ({ADULT_AGE}+)",
    "face_match": "Facial similarity",
    "contact_unique": "Contact details unique",
}

FAIL_LABELS = {
    "document_readable": "Document not readable",
    "document_not_expired": "Expired document",
    "mrz_valid": "Passport MRZ not valid",
    "details_match": "Details do not match the document",
    "adult": f"Applicant under {ADULT_AGE}",
    "face_match": "Selfie does not match the document photo",
    "contact_unique": "Email or phone used by another applicant",
}

STATUS_LABELS = {
    "approved": "Approved",
    "rejected": "Rejected",
    "under_review": "Under review",
    "info_requested": "More information requested",
}

OPEN_STATUSES = ("under_review", "info_requested")

# What a reviewer should do about each failed check, most important first:
# check, short exception name, recommended action, note sent with a request for information.
EXCEPTIONS = [
    ("document_readable", "Unreadable document",
     "Some document fields could not be read with confidence. Request a clearer photo of the document, "
     "or confirm the fields against the image before deciding.",
     "Please upload a clearer photo of your document, flat and without glare."),
    ("face_match", "Face mismatch",
     "The submitted selfie does not meet the configured facial similarity threshold. Request a replacement "
     "selfie and repeat the verification before opening the account.",
     "Please take a new selfie in good light, looking straight at the camera."),
    ("document_not_expired", "Expiry date uncertain",
     "The expiry date was not read with confidence. Check it on the document image, or request a clearer photo.",
     "Please upload a clearer photo of your document so we can read its expiry date."),
    ("adult", "Date of birth uncertain",
     "The date of birth was not read with confidence. Check it on the document image before deciding.",
     "Please upload a clearer photo of your document so we can read your date of birth."),
    ("mrz_valid", "Passport MRZ unreadable",
     "The machine-readable zone could not be validated. Request a clearer photo of the passport photo page.",
     "Please upload a clear photo of your passport photo page, including the two lines at the bottom."),
    ("details_match", "Information mismatch",
     "The details entered differ from the document. Confirm them with the applicant, then approve if the "
     "document is correct, or reject.",
     "Please confirm your details. They differ from your document."),
    ("contact_unique", "Shared contact details",
     "The email or phone is used on another application. Confirm the applicant's contact details before deciding.",
     "Please confirm your email address and mobile number."),
]
EXCEPTION_NAMES = {check: name for check, name, _, _ in EXCEPTIONS}


def exception_of(failed: list) -> str:
    """The most important failed check, as a short name for the queue."""
    for check, name, _, _ in EXCEPTIONS:
        if check in failed:
            return name
    return ""


def recommend(checks: list, status: str) -> dict:
    """The next action for an open application, from its stored check rows."""
    found = {c["check_name"]: c.get("found") or "" for c in checks if c["outcome"] == "fail"}
    issues = [{"name": name, "check": CHECK_LABELS[check], "found": found[check], "text": text, "note": note}
              for check, name, text, note in EXCEPTIONS if check in found]
    approve = "face_match" not in found
    if status == "info_requested":
        return {"tone": "watch", "title": "Waiting for the applicant",
                "text": "Information has been requested. The application returns to this queue, re-verified, "
                        "when the applicant uploads it.", "note": "", "approve": False, "issues": issues}
    if not issues:
        return {"tone": "normal", "title": "All checks pass", "text": "Every verification check now passes. "
                "Approve to open the account.", "note": "", "approve": True, "issues": []}
    if len(issues) == 1:
        return {"tone": "watch", "title": issues[0]["name"], "text": issues[0]["text"],
                "note": issues[0]["note"], "approve": approve, "issues": issues}
    return {"tone": "watch", "title": f"{len(issues)} checks need attention",
            "text": "Resolve each item below before opening the account.",
            "note": " ".join(i["note"] for i in issues), "approve": approve, "issues": issues}


def run_checks(declared: dict, extracted: dict, face: dict | None = None,
               contact_conflict: str = "", as_of: str = DEMO_AS_OF) -> dict:
    """declared has name, dob, doc_number and doc_type. face comes from app.face.compare."""
    extracted = extracted or {}
    face = face or {}
    ext_name = _value(extracted, "full_name")
    ext_dob = _value(extracted, "dob")
    ext_num = doc_id(_value(extracted, "doc_number"))
    ext_exp = _value(extracted, "expiry")
    doc_type = declared.get("doc_type") or ""

    mean = float(extracted.get("mean_confidence") or 0.0)
    fields_read = all([ext_name, ext_dob, ext_num, ext_exp])
    checks = [
        _check(
            "document_readable", float(mean) >= READABLE_MIN and fields_read, "review",
            "All fields readable", f"Confidence {round(mean * 100)}%" if fields_read else "Some fields not read",
        )
    ]

    if not ext_exp:
        checks.append(_check("document_not_expired", False, "review", f"On or after {as_of}", "Not read"))
    else:
        sure = _confidence(extracted, "expiry") >= CERTAIN_MIN
        checks.append(_check("document_not_expired", ext_exp >= as_of, "reject" if sure else "review",
                             f"On or after {as_of}", ext_exp + ("" if sure else _uncertain(extracted, "expiry"))))

    if doc_type == "passport":
        mrz = extracted.get("mrz") or "missing"
        found = {"valid": "Check digits valid", "invalid": "Check digits fail", "missing": "Not read"}[mrz]
        sure = float(extracted.get("mrz_confidence") or 0) >= CERTAIN_MIN
        if mrz == "invalid" and not sure:
            found += f" (uncertain read, {round(float(extracted.get('mrz_confidence') or 0) * 100)}%)"
        decides = "reject" if mrz == "invalid" and sure else "review"
        checks.append(_check("mrz_valid", mrz == "valid", decides, "Check digits valid", found))
    else:
        checks.append(_na("mrz_valid", "Passports only"))

    mismatches = _mismatches(declared, ext_name, ext_dob, ext_num, extracted.get("doc_type") or "")
    checks.append(_check(
        "details_match", not mismatches, "review",
        "Name, date of birth and number as declared", "; ".join(mismatches) or "All match",
    ))

    dob = ext_dob or (declared.get("dob") or "").strip()
    age = _age(dob, as_of)
    if age is None:
        checks.append(_check("adult", False, "review", f"{ADULT_AGE} or older", "Date of birth not read"))
    else:
        sure = not ext_dob or _confidence(extracted, "dob") >= CERTAIN_MIN
        checks.append(_check("adult", age >= ADULT_AGE, "reject" if sure else "review", f"{ADULT_AGE} or older",
                             f"{age} years" + ("" if sure else _uncertain(extracted, "dob"))))

    score = face.get("score")
    if score is None:
        if not face.get("selfie_face", True):
            found = "No face in the selfie"
        elif not face.get("document_face", True):
            found = "No face on the document"
        else:
            found = face.get("error") or "Not compared"
        checks.append(_check("face_match", False, "review", f"Score {FACE_MIN:.2f} or more", found))
    else:
        checks.append(_check("face_match", score >= FACE_MIN, "review", f"Score {FACE_MIN:.2f} or more", f"Score {score:.2f}"))

    checks.append(_check(
        "contact_unique", not contact_conflict, "review",
        "Not on another application", f"Also on {contact_conflict}" if contact_conflict else "Unique",
    ))

    failed = [c for c in checks if c["outcome"] == "fail"]
    if any(c["decides"] == "reject" for c in failed):
        status = "rejected"
    elif failed:
        status = "under_review"
    else:
        status = "approved"
    return {
        "status": status,
        "checks": checks,
        "failed": [c["check_name"] for c in failed],
        "ocr_confidence": round(mean, 4),
        "face_score": score,
    }


def doc_id(value: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (value or "").upper())


def _value(extracted: dict, key: str) -> str:
    raw = extracted.get(key)
    if isinstance(raw, dict):
        return str(raw.get("value") or "").strip()
    if isinstance(raw, str):
        return raw.strip()
    return ""


def _confidence(extracted: dict, key: str) -> float:
    raw = extracted.get(key)
    if isinstance(raw, dict):
        return float(raw.get("confidence") or 0)
    return 0.0


def _uncertain(extracted: dict, key: str) -> str:
    return f" (uncertain read, {round(_confidence(extracted, key) * 100)}%)"


def _mismatches(declared: dict, ext_name: str, ext_dob: str, ext_num: str, ext_type: str) -> list:
    out = []
    name = (declared.get("name") or "").strip()
    if ext_name and name and _name_score(name, ext_name) < NAME_MIN:
        out.append(f"Name: declared {name}, document {ext_name.title()}")
    dob = (declared.get("dob") or "").strip()
    if ext_dob and dob and dob != ext_dob:
        out.append(f"Date of birth: declared {dob}, document {ext_dob}")
    number = doc_id(declared.get("doc_number") or "")
    if ext_num and number and number != ext_num:
        out.append(f"Number: declared {number}, document {ext_num}")
    doc_type = declared.get("doc_type") or ""
    if ext_type and doc_type and ext_type != doc_type:
        out.append(f"Type: declared {doc_type.replace('_', ' ')}, document {ext_type.replace('_', ' ')}")
    return out


def _name_score(a: str, b: str) -> float:
    def norm(value):
        return re.sub(r"\s+", " ", value.upper()).strip()
    return fuzz.token_sort_ratio(norm(a), norm(b))


def _age(dob: str, as_of: str):
    try:
        born = date.fromisoformat(dob)
        today = date.fromisoformat(as_of)
    except ValueError:
        return None
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def _check(name: str, ok: bool, decides: str, expected: str, found: str) -> dict:
    return {
        "check_name": name,
        "outcome": "pass" if ok else "fail",
        "decides": "" if ok else decides,
        "expected": expected or "",
        "found": found or "",
    }


def _na(name: str, why: str) -> dict:
    return {"check_name": name, "outcome": "na", "decides": "", "expected": why, "found": "Not applicable"}
