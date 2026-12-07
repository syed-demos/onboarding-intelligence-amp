"""Ask Intelligence: plans are validated, every figure comes from SQL, and the model only chooses the function."""

import json
import os
import sqlite3
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app import intelligence, metrics, settings
from app.main import app
from app.settings import DEMO_AS_OF


def one(sql, *params):
    db = sqlite3.connect(os.environ["SQLITE_PATH"])
    try:
        return db.execute(sql, params).fetchone()[0]
    finally:
        db.close()


@pytest.fixture
def model(monkeypatch):
    """A fake OpenAI-compatible model: replies are queued, and every request is recorded."""
    monkeypatch.setenv("INTELLIGENCE_URL", "http://model.invalid/v1")
    calls, replies = [], []

    def complete(messages):
        calls.append(messages)
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(intelligence, "_complete", complete)
    return {"calls": calls, "replies": replies}


@pytest.fixture
def banker():
    client = TestClient(app)
    client.post("/bank/login", data={"password": "demo", "reviewer": "Nadia Farouk"})
    return client


def test_filtered_figures_reconcile_with_the_dashboard_and_sql():
    everything, headline = metrics.window(), metrics.headline()
    for key in ("total", "auto_approved", "pending", "rejected", "accounts_opened", "auto_rate", "rejected_rate",
                "avg_seconds"):
        assert everything[key] == headline[key], key

    start = (date.fromisoformat(DEMO_AS_OF) - timedelta(days=6)).isoformat()
    week = metrics.window(start, DEMO_AS_OF)
    assert week["total"] == one("SELECT COUNT(*) FROM applications WHERE substr(submitted_at, 1, 10) >= ?", start)
    assert week["total"] == sum(d["applications"] for d in metrics.daily(start, DEMO_AS_OF))
    assert week["accounts_opened"] == sum(d["opened"] for d in metrics.daily(start, DEMO_AS_OF))

    channels = metrics.by_channel()
    assert sum(r["total"] for r in channels) == headline["total"]
    assert sum(r["accounts_opened"] for r in channels) == headline["accounts_opened"]
    mobile = next(r for r in channels if r["channel"] == "mobile")
    assert mobile["rejected"] == one("SELECT COUNT(*) FROM applications WHERE channel = 'mobile' AND status = 'rejected'")
    assert mobile == {**metrics.window(channel="mobile"), "channel": "mobile", "label": "Mobile app"}

    face = next(r for r in metrics.failed_checks() if r["check_name"] == "face_match")
    assert face["n"] == one("SELECT COUNT(*) FROM verification_results WHERE check_name = 'face_match' AND outcome = 'fail'")
    assert sum(r["n"] for r in metrics.opened_by("city")) == headline["accounts_opened"]


def test_periods_resolve_against_the_demo_clock():
    today = date.fromisoformat(DEMO_AS_OF)
    start, end, label, note = intelligence.resolve(intelligence.Range(period="last_7_days"))
    assert (start, end, note) == ((today - timedelta(days=6)).isoformat(), DEMO_AS_OF, "")
    start, end, _, _ = intelligence.resolve(intelligence.Range(period="last_week"))
    assert date.fromisoformat(start).weekday() == 0 and date.fromisoformat(end).weekday() == 6

    first, _ = metrics.data_range()
    _, _, _, note = intelligence.resolve(intelligence.Range(start="2026-01-01", end=DEMO_AS_OF))
    assert f"covers {first}" in note
    answer = intelligence.run({"function": "summary", "params": {"range": {"start": "2025-01-01", "end": "2025-01-31"}}})
    assert answer["plan"] is None and "The data covers" in answer["answer"]["sentence"]


def test_invalid_plans_never_run():
    for plan in (
        {"function": "summary", "params": {"channel": "fax"}},
        {"function": "compare_channels", "params": {"metric": "profit"}},
        {"function": "summary", "params": {"sql": "DROP TABLE applications"}},
        {"function": "decide", "params": {"action": "approve"}},
        {"function": "unsupported"},
        "summary",
    ):
        result = intelligence.run(plan)
        assert result["plan"] is None and result["answer"]["title"] == "Not something I can answer", plan


@pytest.fixture
def unconfigured(monkeypatch, tmp_path):
    for name in ("INTELLIGENCE_URL", "INTELLIGENCE_MODEL", "INTELLIGENCE_API_KEY", "INTELLIGENCE_TIMEOUT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(settings, "ENV_PATH", tmp_path / ".env")
    settings.ENV_PATH.write_text("BANK_NAME=Meridian Bank\nINTELLIGENCE_URL=\n")
    return settings.ENV_PATH


def test_without_a_model_the_panel_offers_setup_and_suggestions_still_answer(unconfigured, banker):
    page = banker.get("/bank").text
    assert "Ask Intelligence" in page and "Connect a language model" in page
    assert "Live SQL on SQLite" in banker.post("/bank/api/intelligence", json={"suggestion": 0}).json()["html"]
    body = banker.post("/bank/api/intelligence", json={"question": "How did web do?"}).json()
    assert body["plan"] is None and "Connect a language model first" in body["html"]


def test_setup_is_tested_before_it_is_saved(unconfigured, banker, monkeypatch):
    sent = []

    def complete(messages, values=None, max_tokens=300):
        sent.append(values)
        if values["INTELLIGENCE_API_KEY"] != "good-token":
            raise intelligence.Unavailable("the endpoint refused the API key (HTTP 401)")
        return '{"function": "summary"}'

    monkeypatch.setattr(intelligence, "_complete", complete)
    form = {"url": "https://inference.example/v1/", "model": "llama-3.1-8b", "key": "bad", "timeout": "20"}
    response = banker.post("/bank/api/intelligence/setup", json=form)
    assert response.status_code == 400 and "refused the API key" in response.json()["error"]
    assert not intelligence.enabled() and "inference.example" not in unconfigured.read_text()

    assert banker.post("/bank/api/intelligence/setup", json={**form, "url": "ftp://x"}).status_code == 400
    assert banker.post("/bank/api/intelligence/setup", json={**form, "model": ""}).status_code == 400
    assert len(sent) == 1

    response = banker.post("/bank/api/intelligence/setup", json={**form, "key": "good-token"})
    assert response.status_code == 200 and "good-token" not in response.text
    saved = unconfigured.read_text()
    assert "BANK_NAME=Meridian Bank" in saved and "INTELLIGENCE_URL=https://inference.example/v1\n" in saved
    assert "INTELLIGENCE_API_KEY=good-token" in saved and saved.count("INTELLIGENCE_URL=") == 1
    assert intelligence.enabled() and os.environ["INTELLIGENCE_MODEL"] == "llama-3.1-8b"

    # Changing the settings later keeps the saved key when it is left blank, and the page never shows it.
    assert banker.post("/bank/api/intelligence/setup", json={**form, "key": "", "timeout": "45"}).status_code == 200
    assert "INTELLIGENCE_TIMEOUT=45" in unconfigured.read_text() and sent[-1]["INTELLIGENCE_API_KEY"] == "good-token"
    page = banker.get("/bank").text
    assert "good-token" not in page and "Saved · leave blank to keep it" in page


def test_the_panel_follows_the_reviewer_across_bank_pages(banker):
    for path in ("/bank", "/bank/applications", "/bank/verification", "/bank/customers", "/bank/architecture"):
        page = banker.get(path).text
        assert 'id="assistant"' in page and "data-ask-open" in page, path
    assert 'id="ask-launcher"' not in banker.get("/bank").text
    assert 'id="assistant"' not in TestClient(app).get("/").text
    assert 'id="assistant"' not in TestClient(app).get("/bank/architecture").text


def test_endpoints_require_sign_in(model):
    assert TestClient(app).post("/bank/api/intelligence", json={"suggestion": 0}).status_code == 401
    assert TestClient(app).post("/bank/api/intelligence/setup", json={"url": "https://x/v1"}).status_code == 401


def test_suggestions_answer_without_the_model(model, banker):
    page = banker.get("/bank").text
    assert "Ask Intelligence" in page and intelligence.SUGGESTIONS[0][0] in page
    for index in range(len(intelligence.SUGGESTIONS)):
        body = banker.post("/bank/api/intelligence", json={"suggestion": index}).json()
        assert body["plan"] and "Live SQL on SQLite" in body["html"], index
    assert model["calls"] == []
    total = metrics.headline()["total"]
    assert f"{total:,} applications" in banker.post("/bank/api/intelligence", json={"suggestion": 0}).json()["html"]


def test_free_text_uses_the_model_only_to_choose_the_function(model, banker):
    model["replies"].append('Sure! {"function": "compare_channels", "params": {"metric": "rejection_rate", '
                            '"range": {"period": "last_30_days"}}} The Marina branch is at 99%.')
    body = banker.post("/bank/api/intelligence", json={"question": "Which channel rejects the most?"}).json()
    assert body["plan"]["function"] == "compare_channels"
    rows = metrics.by_channel(*intelligence.resolve(intelligence.Range(period="last_30_days"))[:2])
    top = max((r for r in rows if r["total"]), key=lambda r: r["rejected_rate"])
    assert f"{top['label']} has the highest rejection rate" in body["html"] and f"{top['rejected_rate']}%" in body["html"]
    assert "99%" not in body["html"]

    # A follow-up sends the earlier question and plan, never the answer or any data.
    model["replies"].append('{"function": "compare_channels", "params": {"metric": "rejection_rate", '
                            '"range": {"period": "last_7_days"}}}')
    history = [{"question": "Which channel rejects the most?", "plan": body["plan"], "html": body["html"]}]
    banker.post("/bank/api/intelligence", json={"question": "And last week?", "history": history})
    sent = json.dumps(model["calls"][-1])
    assert "Which channel rejects the most?" in sent and "last_30_days" in sent
    assert "has the highest" not in sent and top["label"] not in sent.split("Rules:")[-1]
    names = [r[0] for r in sqlite3.connect(os.environ["SQLITE_PATH"]).execute(
        "SELECT full_name FROM customers ORDER BY created_at DESC LIMIT 20")]
    assert not any(name in sent for name in names)


def test_model_errors_are_handled(model, banker):
    model["replies"].append('{"function": "summary", "params": {"channel": "fax"}}')
    model["replies"].append('{"function": "summary", "params": {"channel": "web"}}')
    body = banker.post("/bank/api/intelligence", json={"question": "How is the web portal doing?"}).json()
    assert body["plan"] == {"function": "summary", "params": {"range": {"period": "all"}, "channel": "web"}}
    assert "not valid" in model["calls"][-1][-1]["content"]

    model["replies"].append(intelligence.Unavailable("connection refused"))
    body = banker.post("/bank/api/intelligence", json={"question": "Anything"}).json()
    assert body["plan"] is None and "unavailable" in body["html"]

    model["replies"].append('{"function": "unsupported"}')
    body = banker.post("/bank/api/intelligence", json={"question": "What is Omar Hassan's address?"}).json()
    assert body["plan"] is None and "individual" in body["html"]


def test_new_applications_appear_in_the_next_answer():
    plan = {"function": "summary", "params": {"range": {"period": "today"}}}
    before = intelligence.run(plan)["answer"]["kpis"][0]["value"]
    TestClient(app).post("/scenarios/2-rejected/run", follow_redirects=False)
    after = intelligence.run(plan)["answer"]["kpis"][0]["value"]
    assert int(after.replace(",", "")) == int(before.replace(",", "")) + 1


def test_answer_links_open_matching_application_lists(banker):
    answer = intelligence.run({"function": "exceptions", "params": {"range": {"period": "last_14_days"}}})["answer"]
    href = answer["link"]["href"]
    assert "check=" in href and "start=" in href
    page = banker.get(href).text
    check = href.split("check=")[1].split("&")[0]
    start = href.split("start=")[1].split("&")[0]
    expected = one("SELECT COUNT(DISTINCT a.application_id) FROM applications a JOIN verification_results v "
                   "ON v.application_id = a.application_id WHERE v.check_name = ? AND v.outcome = 'fail' "
                   "AND substr(a.submitted_at, 1, 10) >= ?", check, start)
    assert f"of {expected:,}" in page and "Failed check:" in page
