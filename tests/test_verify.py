"""The seven rules and the one outcome, without OCR or the face model."""

from app.verify import recommend, run_checks

AS_OF = "2026-12-01"
MATCH = {"score": 0.94, "document_face": True, "selfie_face": True, "error": ""}


def extracted(name, dob, number, expiry, confidence=0.96, mrz="valid", doc_type="passport"):
    def field(value):
        return {"value": value, "confidence": confidence}
    return {
        "full_name": field(name),
        "dob": field(dob),
        "doc_number": field(number),
        "expiry": field(expiry),
        "mean_confidence": confidence,
        "mrz": mrz,
        "mrz_confidence": confidence,
        "doc_type": doc_type,
    }


def declared(name, dob, number, doc_type="passport"):
    return {"name": name, "dob": dob, "doc_number": number, "doc_type": doc_type}


def failed(result):
    return [check["check_name"] for check in result["checks"] if check["outcome"] == "fail"]


def test_everything_passes_so_it_is_approved():
    result = run_checks(
        declared("Omar Hassan", "1988-03-15", "300000001"),
        extracted("OMAR HASSAN", "1988-03-15", "300000001", "2030-06-01"),
        MATCH, as_of=AS_OF,
    )
    assert result["status"] == "approved"
    assert failed(result) == []


def test_expired_document_is_rejected():
    result = run_checks(
        declared("Sara Nasser", "1992-07-22", "999199230000021", "id_card"),
        extracted("SARA NASSER", "1992-07-22", "999199230000021", "2025-01-15", mrz="missing", doc_type="id_card"),
        MATCH, as_of=AS_OF,
    )
    assert result["status"] == "rejected"
    assert failed(result) == ["document_not_expired"]
    mrz = next(c for c in result["checks"] if c["check_name"] == "mrz_valid")
    assert mrz["outcome"] == "na"


def test_under_age_is_rejected():
    result = run_checks(
        declared("Young Person", "2012-01-01", "300000009"),
        extracted("YOUNG PERSON", "2012-01-01", "300000009", "2030-01-01"),
        MATCH, as_of=AS_OF,
    )
    assert result["status"] == "rejected"
    assert failed(result) == ["adult"]


def test_failing_mrz_check_digits_reject_a_passport():
    result = run_checks(
        declared("Omar Hassan", "1988-03-15", "300000001"),
        extracted("OMAR HASSAN", "1988-03-15", "300000001", "2030-06-01", mrz="invalid"),
        MATCH, as_of=AS_OF,
    )
    assert result["status"] == "rejected"
    assert failed(result) == ["mrz_valid"]


def test_low_face_score_goes_to_review():
    result = run_checks(
        declared("Ahmed Karim", "1985-11-02", "300000003"),
        extracted("AHMED KARIM", "1985-11-02", "300000003", "2029-04-10"),
        {"score": 0.18, "document_face": True, "selfie_face": True, "error": ""}, as_of=AS_OF,
    )
    assert result["status"] == "under_review"
    assert failed(result) == ["face_match"]


def test_no_face_in_the_selfie_goes_to_review():
    result = run_checks(
        declared("Ahmed Karim", "1985-11-02", "300000003"),
        extracted("AHMED KARIM", "1985-11-02", "300000003", "2029-04-10"),
        {"score": None, "document_face": True, "selfie_face": False, "error": ""}, as_of=AS_OF,
    )
    assert result["status"] == "under_review"
    face = next(c for c in result["checks"] if c["check_name"] == "face_match")
    assert face["found"] == "No face in the selfie"


def test_details_that_differ_go_to_review():
    result = run_checks(
        declared("Ahmed Karim", "1985-12-02", "300000003"),
        extracted("AHMED KARIM", "1985-11-02", "300000003", "2029-04-10"),
        MATCH, as_of=AS_OF,
    )
    assert result["status"] == "under_review"
    assert failed(result) == ["details_match"]


def test_shared_contact_goes_to_review():
    result = run_checks(
        declared("Omar Hassan", "1988-03-15", "300000001"),
        extracted("OMAR HASSAN", "1988-03-15", "300000001", "2030-06-01"),
        MATCH, contact_conflict="OI-261201-ABCD", as_of=AS_OF,
    )
    assert result["status"] == "under_review"
    assert failed(result) == ["contact_unique"]


def test_unreadable_document_is_a_review_not_a_rejection():
    result = run_checks(
        declared("Omar Hassan", "1988-03-15", "300000001"),
        {"mean_confidence": 0.1},
        MATCH, as_of=AS_OF,
    )
    assert result["status"] == "under_review"


def test_an_uncertain_read_never_rejects():
    uncertain = extracted("SARA NASSER", "1992-07-22", "999199230000021", "2025-01-15",
                          confidence=0.6, mrz="missing", doc_type="id_card")
    result = run_checks(declared("Sara Nasser", "1992-07-22", "999199230000021", "id_card"), uncertain, MATCH, as_of=AS_OF)
    assert result["status"] == "under_review"
    expiry = next(c for c in result["checks"] if c["check_name"] == "document_not_expired")
    assert expiry["outcome"] == "fail" and "uncertain" in expiry["found"]

    young = extracted("YOUNG PERSON", "2012-01-01", "300000009", "2030-01-01", confidence=0.6)
    assert run_checks(declared("Young Person", "2012-01-01", "300000009"), young, MATCH, as_of=AS_OF)["status"] == "under_review"

    blurred_mrz = extracted("OMAR HASSAN", "1988-03-15", "300000001", "2030-06-01", confidence=0.6, mrz="invalid")
    assert run_checks(declared("Omar Hassan", "1988-03-15", "300000001"), blurred_mrz, MATCH, as_of=AS_OF)["status"] == "under_review"


def test_a_face_mismatch_cannot_be_approved_until_a_new_selfie_passes():
    result = run_checks(
        declared("Ahmed Karim", "1985-11-02", "300000003"),
        extracted("AHMED KARIM", "1985-11-02", "300000003", "2029-04-10"),
        {"score": 0.18, "document_face": True, "selfie_face": True, "error": ""}, as_of=AS_OF,
    )
    advice = recommend(result["checks"], "under_review")
    assert advice["title"] == "Face mismatch" and advice["approve"] is False and "selfie" in advice["note"]
    details = run_checks(
        declared("Ahmed Karim", "1985-12-02", "300000003"),
        extracted("AHMED KARIM", "1985-11-02", "300000003", "2029-04-10"),
        MATCH, as_of=AS_OF,
    )
    assert recommend(details["checks"], "under_review")["approve"] is True
