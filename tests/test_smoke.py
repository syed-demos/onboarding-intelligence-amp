"""The four scenarios through the real OCR engine and face model, both portals, and the overview figures."""

import json
import os
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app
from app.settings import DEMO_AS_OF

ROOT = Path(__file__).resolve().parents[1]
customer = TestClient(app)
bank = TestClient(app)


def test_pages_load():
    for path in ("/", "/apply", "/status", "/bank/login", "/health"):
        assert customer.get(path).status_code == 200, path
    assert customer.get("/new", follow_redirects=False).headers["location"] == "/apply"
    assert customer.get("/bank", follow_redirects=False).headers["location"] == "/bank/login"


def run(scenario):
    return customer.post(f"/scenarios/{scenario}/run", follow_redirects=False)


def reference_of(response):
    assert response.status_code == 303, response.text
    return response.headers["location"].rsplit("/", 1)[-1]


def test_four_scenarios_decision_and_live_status():
    from app.db import query

    approved = reference_of(run("1-approved"))
    status = customer.get(f"/api/status/{approved}").json()
    assert status["status"] == "approved"
    assert status["account_number"] and status["account_number"] in status["message"]
    assert "Welcome aboard, Omar!" in customer.get(f"/status/{approved}").text
    assert approved.startswith("OI-" + DEMO_AS_OF[2:].replace("-", ""))
    opened = query("SELECT c.address, c.city, c.occupation, c.photo_path FROM customers c "
                   "JOIN applications a ON a.customer_id = c.customer_id WHERE a.reference = ?", (approved,))[0]
    assert opened["city"] == "Port Meridian" and opened["occupation"] == "Civil engineer" and opened["photo_path"]

    duplicate = run("4-duplicate")
    assert duplicate.status_code == 200
    assert "You already bank with us" in duplicate.text and approved in duplicate.text
    stranger = TestClient(app).post("/scenarios/4-duplicate/run", follow_redirects=False)
    assert "You already bank with us" in stranger.text and approved not in stranger.text

    rejected = reference_of(run("2-rejected"))
    assert customer.get(f"/api/status/{rejected}").json()["status"] == "rejected"

    review = reference_of(run("3-review"))
    assert customer.get(f"/api/status/{review}").json()["status"] == "under_review"
    again = run("3-review")
    assert again.status_code == 200 and review in again.text

    assert TestClient(app).get(f"/api/status/{review}").status_code == 404
    assert bank.post("/bank/login", data={"password": "wrong"}, follow_redirects=False).status_code == 303
    assert bank.get("/bank", follow_redirects=False).status_code == 303
    bank.post("/bank/login", data={"password": "demo", "reviewer": "Priya Raman"})
    queue = bank.get("/bank/verification")
    assert queue.status_code == 200 and review in queue.text and "Face mismatch" in queue.text

    app_id = query("SELECT application_id FROM applications WHERE reference = ?", (review,))[0]["application_id"]
    case = bank.get(f"/bank/applications/{app_id}")
    assert case.status_code == 200 and "Facial similarity" in case.text and "Request a replacement" in case.text
    assert bank.get(f"/bank/media/{app_id}/selfie-face").status_code == 200
    assert customer.get(f"/bank/media/{app_id}/selfie-face").status_code == 401

    # An unresolved face mismatch cannot be approved.
    refused = bank.post(f"/bank/applications/{app_id}/decision", data={"action": "approve", "note": ""})
    assert "is below the facial similarity threshold" in refused.text
    assert customer.get(f"/api/status/{review}").json()["status"] == "under_review"

    before = bank.get("/bank/api/fingerprint").json()["fingerprint"]
    bank.post(f"/bank/applications/{app_id}/decision",
              data={"action": "request_info", "note": "Please take a new selfie in good light."})
    assert bank.get("/bank/api/fingerprint").json()["fingerprint"] != before
    page = customer.get(f"/status/{review}")
    assert "We need one more thing" in page.text and "replacement-selfie.jpg" in page.text

    replacement = ROOT / "data" / "scenarios" / "3-review" / "replacement-selfie.jpg"
    with replacement.open("rb") as handle:
        customer.post(f"/status/{review}/reupload", files={"selfie": ("selfie.jpg", handle, "image/jpeg")})
    face = query("SELECT outcome FROM verification_results WHERE application_id = ? AND check_name = 'face_match'",
                 (app_id,))[0]
    assert face["outcome"] == "pass"
    assert "All checks pass" in bank.get(f"/bank/applications/{app_id}").text

    bank.post(f"/bank/applications/{app_id}/decision", data={"action": "approve", "note": "Replacement selfie matches."})
    status = customer.get(f"/api/status/{review}").json()
    assert status["status"] == "approved" and status["account_number"]
    assert "Welcome" in status["message"]
    actors = [e["actor"] for e in query("SELECT actor FROM application_events WHERE application_id = ? ORDER BY event_at, event_id",
                                        (app_id,))]
    assert actors == ["system", "Priya Raman", "customer", "system", "Priya Raman"]


def test_guided_journey_reads_the_document_and_reports_real_stages():
    folder = ROOT / "data" / "scenarios" / "2-rejected"
    values = json.loads((folder / "values.json").read_text())
    journey = TestClient(app)
    with (folder / "document.png").open("rb") as handle:
        read = journey.post("/api/extract", files={"document": ("document.png", handle, "image/png")}).json()
    assert read["fields"]["full_name"]["value"] == "SARA NASSER"
    assert read["fields"]["doc_number"]["value"] == values["doc_number"] and read["doc_type"] == "id_card"

    form = {k: values[k] for k in ("name", "dob", "email", "phone", "nationality", "doc_type", "doc_number")}
    with (folder / "document.png").open("rb") as doc, (folder / "selfie.jpg").open("rb") as selfie:
        started = journey.post("/api/apply", data={**form, "consent": "yes"},
                               files={"document": ("document.png", doc, "image/png"),
                                      "selfie": ("selfie.jpg", selfie, "image/jpeg")})
    job = started.json()["job"]
    assert TestClient(app).get(f"/api/jobs/{job}").status_code == 404
    import time
    for _ in range(200):
        state = journey.get(f"/api/jobs/{job}").json()
        if state["done"]:
            break
        time.sleep(0.1)
    assert state["done"] and state["redirect"].startswith("/status/")
    reference = state["redirect"].rsplit("/", 1)[-1]
    assert journey.get(f"/api/status/{reference}").json()["status"] == "rejected"


def test_request_info_and_reupload():
    from app import process
    from app.db import query
    row = query("SELECT application_id, reference, declared_dob FROM applications WHERE status = 'under_review' "
                "AND is_live = 0 LIMIT 1")[0]
    process.decide(row["application_id"], "request_info", "Please send a clearer photo of your document.")
    looked_up = customer.post("/status", data={"reference": row["reference"], "dob": row["declared_dob"]},
                              follow_redirects=True)
    assert "We need one more thing" in looked_up.text
    selfie = ROOT / "data" / "faces" / "omar.png"
    with selfie.open("rb") as handle:
        customer.post(f"/status/{row['reference']}/reupload", files={"selfie": ("selfie.png", handle, "image/png")})
    assert customer.get(f"/api/status/{row['reference']}").json()["status"] == "under_review"


def test_seeded_history():
    db = sqlite3.connect(os.environ["SEEDED_DB"])
    one = lambda sql, *p: db.execute(sql, p).fetchone()[0]
    assert one("SELECT COUNT(*) FROM applications") == 1000
    assert one("SELECT COUNT(*) FROM applications WHERE processing_ms IS NULL") == 0
    assert one("SELECT MAX(substr(submitted_at, 1, 10)) FROM applications") == DEMO_AS_OF
    assert one("SELECT COUNT(*) FROM applications WHERE status IN ('under_review', 'info_requested') "
               "AND doc_path IS NULL") == 0


def test_overview_figures_are_live_queries():
    from app import metrics

    def counted():
        db = sqlite3.connect(os.environ["SQLITE_PATH"])
        one = lambda sql, *p: db.execute(sql, p).fetchone()[0]
        total = one("SELECT COUNT(*) FROM applications")
        auto = one("SELECT COUNT(*) FROM applications WHERE status = 'approved' AND decision_source = 'auto'")
        rejected = one("SELECT COUNT(*) FROM applications WHERE status = 'rejected'")
        figures = {
            "total": total,
            "auto_approved": auto,
            "auto_rate": round(auto * 100 / total, 1),
            "accounts_opened": one("SELECT COUNT(*) FROM customers WHERE source = 'onboarding'"),
            "pending": one("SELECT COUNT(*) FROM applications WHERE status IN ('under_review', 'info_requested')"),
            "rejected": rejected,
            "rejected_rate": round(rejected * 100 / total, 1),
            "avg_seconds": round(one("SELECT AVG(processing_ms) FROM applications") / 1000, 1),
            "today": one("SELECT COUNT(*) FROM applications WHERE substr(submitted_at, 1, 10) = ?", DEMO_AS_OF),
        }
        db.close()
        return figures

    def shown():
        live = metrics.headline()
        return {key: live[key] for key in counted()}

    assert shown() == counted()
    days = metrics.trend()
    assert len(days) == metrics.TREND_DAYS and days[-1]["day"] == DEMO_AS_OF
    assert sum(d["opened"] for d in days) == shown()["accounts_opened"]

    before = shown()
    TestClient(app).post("/scenarios/2-rejected/run", follow_redirects=False)
    after = shown()
    assert after == counted()
    assert after["total"] == before["total"] + 1 and after["rejected"] == before["rejected"] + 1

    viewer = TestClient(app)
    viewer.post("/bank/login", data={"password": "demo", "reviewer": "Daniel Okafor"})
    page = viewer.get("/bank").text
    assert "Executive Overview" in page and f"{after['total']:,}" in page and f"{after['rejected_rate']}%" in page


def test_recommendation_lists_every_failed_check():
    from app.verify import recommend

    checks = [
        {"check_name": "details_match", "outcome": "fail", "found": "Name: declared A, document B"},
        {"check_name": "face_match", "outcome": "fail", "found": "Score 0.35"},
        {"check_name": "adult", "outcome": "pass", "found": "38 years"},
    ]
    advice = recommend(checks, "under_review")
    assert advice["title"] == "2 checks need attention" and not advice["approve"]
    assert [i["name"] for i in advice["issues"]] == ["Face mismatch", "Information mismatch"]
    assert "new selfie" in advice["note"] and "confirm your details" in advice["note"]
    single = recommend(checks[:1] + checks[2:], "under_review")
    assert single["title"] == "Information mismatch" and single["approve"] and len(single["issues"]) == 1


def test_customers_and_architecture_pages():
    from app.db import query

    viewer = TestClient(app)
    assert viewer.get("/bank/customers", follow_redirects=False).status_code == 303
    viewer.post("/bank/login", data={"password": "demo", "reviewer": "Daniel Okafor"})
    customers = viewer.get("/bank/customers")
    assert customers.status_code == 200 and "Customers onboarded digitally" in customers.text

    seeded = query("SELECT * FROM customers WHERE source = 'onboarding' ORDER BY created_at DESC LIMIT 1")[0]
    assert seeded["address"] and seeded["city"] and seeded["occupation"] and seeded["photo_path"]
    for term in (seeded["full_name"].split()[-1].lower(), seeded["account_number"], seeded["customer_id"]):
        found = viewer.get("/bank/customers", params={"q": term})
        assert f"/bank/customers/{seeded['customer_id']}" in found.text, term
    assert "No customers match" in viewer.get("/bank/customers", params={"q": "zzz-nobody"}).text

    profile = viewer.get(f"/bank/customers/{seeded['customer_id']}")
    assert profile.status_code == 200
    for text in (seeded["address"], seeded["city"], seeded["occupation"], seeded["email"], "Onboarding verification"):
        assert text in profile.text
    assert viewer.get(f"/bank/customers/{seeded['customer_id']}/photo").status_code == 200
    assert TestClient(app).get(f"/bank/customers/{seeded['customer_id']}/photo").status_code == 401

    existing = query("SELECT customer_id FROM customers WHERE source = 'existing' LIMIT 1")[0]["customer_id"]
    assert existing in viewer.get("/bank/customers", params={"source": "existing"}).text
    assert "no onboarding application on file" in viewer.get(f"/bank/customers/{existing}").text
    assert viewer.get("/bank/customers/C-NOPE").status_code == 404

    assert viewer.get("/bank/verification").status_code == 200
    architecture = viewer.get("/bank/architecture")
    assert architecture.status_code == 200 and "Impala on Iceberg" in architecture.text
    assert viewer.get("/story", follow_redirects=False).headers["location"] == "/bank"
