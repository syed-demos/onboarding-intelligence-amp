"""Two portals in one process: the customer applies and tracks, the bank reviews and decides."""

import json
import secrets
import shutil
import tempfile
import threading
import time
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from starlette.middleware.sessions import SessionMiddleware

from app import charts, db, intelligence, metrics, process
from app.db import query
from app.ocr import read_document
from app.settings import (BANK_DEMO_PASSWORD, BANK_NAME, CHANNELS, CITIES, DEMO_AS_OF, FACE_MIN, OCCUPATIONS,
                          PRODUCT_NAME, REVIEWERS, ROOT, demo_now, session_secret, upload_dir)
from app.verify import CHECK_LABELS, FAIL_LABELS, OPEN_STATUSES, STATUS_LABELS, exception_of, recommend

app = FastAPI(title="Onboarding Intelligence")
app.add_middleware(SessionMiddleware, secret_key=session_secret(), same_site="lax")
templates = Jinja2Templates(directory=ROOT / "app" / "templates")
app.mount("/static", StaticFiles(directory=ROOT / "app" / "static"), name="static")
app.mount("/fonts", StaticFiles(directory=ROOT / "data" / "fonts"), name="fonts")

CHANNEL_NAMES = dict(CHANNELS)
IMAGE_TYPES = {".png", ".jpg", ".jpeg"}
MEDIA_FOLDERS = ("uploads", "specimens", "scenarios", "faces", "selfies")
SCENARIO_FILES = {"document.png", "selfie.jpg", "replacement-selfie.jpg"}
QUEUES = {
    "review": "Requires attention",
    "live": "Live, last 60 minutes",
}
DOC_TYPES = [("passport", "Passport"), ("id_card", "National ID card")]
ACTORS = {"system": "Verification engine", "customer": "Applicant", "bank": "Bank"}
# Background verification jobs, so the applicant can watch the real stages. One process, so memory is enough.
JOBS: dict = {}
JOBS_LOCK = threading.Lock()


def _common(request: Request, **extra) -> dict:
    return {
        "bank_name": BANK_NAME, "product_name": PRODUCT_NAME, "as_of": DEMO_AS_OF, "status_labels": STATUS_LABELS,
        "channel_names": CHANNEL_NAMES, "channels": CHANNELS, "labels": CHECK_LABELS,
        "fail_labels": FAIL_LABELS, "doc_types": DOC_TYPES, "face_min": FACE_MIN,
        "reviewer": request.session.get("bank") or "", "signed_in": bool(request.session.get("bank")),
        "actors": ACTORS, "assistant": intelligence.config(),
        "suggestions": [q for q, _ in intelligence.SUGGESTIONS], **extra,
    }


def _page(request: Request, name: str, **extra):
    return templates.TemplateResponse(request, name, _common(request, **extra))


@app.get("/health")
def health():
    return {"ok": True, "database": _database_ready()}


# Customer portal

@app.get("/", response_class=HTMLResponse)
def landing(request: Request):
    if not _database_ready():
        return _page(request, "setup.html", portal="customer")
    return _page(request, "landing.html", portal="customer")


@app.get("/apply", response_class=HTMLResponse)
def apply_form(request: Request, message: str = ""):
    return _page(request, "apply.html", portal="customer", scenarios=_scenarios(), message=message,
                 stages=process.STAGES, cities=list(CITIES), occupations=OCCUPATIONS)


@app.post("/apply")
async def apply(
    request: Request,
    name: str = Form(...),
    dob: str = Form(...),
    email: str = Form(...),
    phone: str = Form(...),
    nationality: str = Form(""),
    doc_type: str = Form(...),
    doc_number: str = Form(...),
    address: str = Form(""),
    city: str = Form(""),
    occupation: str = Form(""),
    consent: str = Form(""),
    document: UploadFile = File(...),
    selfie: UploadFile | None = File(None),
):
    """The same application without JavaScript: processed in the request, then the status page."""
    form = {"name": name, "dob": dob, "email": email, "phone": phone, "nationality": nationality,
            "doc_type": doc_type, "doc_number": doc_number, "address": address, "city": city, "occupation": occupation}
    folder = Path(tempfile.mkdtemp(prefix="apply-"))
    try:
        error = await _prepare(form, consent, document, selfie, folder)
        if error:
            return RedirectResponse(f"/apply?message={error}", status_code=303)
        result = process.submit(form, folder / form.pop("_doc"), folder / form.pop("_selfie"), _channel(request))
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return _after_submit(request, result)


@app.post("/api/apply")
async def apply_job(
    request: Request,
    name: str = Form(...),
    dob: str = Form(...),
    email: str = Form(...),
    phone: str = Form(...),
    nationality: str = Form(""),
    doc_type: str = Form(...),
    doc_number: str = Form(...),
    address: str = Form(""),
    city: str = Form(""),
    occupation: str = Form(""),
    consent: str = Form(""),
    document: UploadFile = File(...),
    selfie: UploadFile | None = File(None),
):
    """Start verification in the background and return a job the page polls for its real stage."""
    form = {"name": name, "dob": dob, "email": email, "phone": phone, "nationality": nationality,
            "doc_type": doc_type, "doc_number": doc_number, "address": address, "city": city, "occupation": occupation}
    folder = Path(tempfile.mkdtemp(prefix="apply-"))
    error = await _prepare(form, consent, document, selfie, folder)
    if error:
        shutil.rmtree(folder, ignore_errors=True)
        return JSONResponse({"error": error}, status_code=400)
    doc, selfie_file = folder / form.pop("_doc"), folder / form.pop("_selfie")
    return {"job": _start(request, form, doc, selfie_file, _channel(request), folder)}


@app.post("/api/extract")
async def extract(document: UploadFile = File(...)):
    """Read a document with OCR so the applicant only confirms what was read. Nothing is stored."""
    with tempfile.TemporaryDirectory() as tmp:
        path = await _save_upload(document, Path(tmp) / "document")
        if not path:
            return JSONResponse({"error": "Upload a PNG or JPEG photo of your document."}, status_code=400)
        started = time.monotonic()
        read = read_document(path)
    fields = {key: read.get(key) for key in ("full_name", "dob", "doc_number", "expiry", "nationality")}
    return {
        "fields": fields,
        "doc_type": read.get("doc_type") or "",
        "mrz": read.get("mrz") or "missing",
        "confidence": read.get("mean_confidence") or 0,
        "seconds": round(time.monotonic() - started, 1),
        "error": read.get("error") or "",
    }


@app.get("/api/jobs/{job_id}")
def job_status(request: Request, job_id: str):
    if job_id not in request.session.get("jobs", []):
        return JSONResponse({"error": "Not found"}, status_code=404)
    with JOBS_LOCK:
        job = dict(JOBS.get(job_id) or {})
    if not job:
        return JSONResponse({"error": "Not found"}, status_code=404)
    body = {"stage": job["stage"], "done": job["done"], "error": job["error"]}
    result = job["result"]
    if job["done"] and result:
        if result["kind"] == "created":
            _remember(request, result["reference"])
            body["redirect"] = f"/status/{result['reference']}"
        else:
            body["redirect"] = f"/duplicate/{job_id}"
    return body


@app.get("/duplicate/{job_id}", response_class=HTMLResponse)
def duplicate_page(request: Request, job_id: str):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if job_id not in request.session.get("jobs", []) or not job or not job["result"]:
        return RedirectResponse("/apply", status_code=303)
    return _duplicate(request, job["result"])


@app.post("/scenarios/{scenario_id}/run")
def run_scenario(request: Request, scenario_id: str):
    folder, values = _scenario(scenario_id)
    result = process.submit(_scenario_form(values), folder / values["document"], folder / values["selfie"],
                            values["channel"])
    return _after_submit(request, result)


@app.post("/api/scenarios/{scenario_id}/run")
def run_scenario_job(request: Request, scenario_id: str):
    folder, values = _scenario(scenario_id)
    return {"job": _start(request, _scenario_form(values), folder / values["document"], folder / values["selfie"],
                          values["channel"])}


@app.get("/scenarios/{scenario_id}/files/{name}")
def scenario_file(scenario_id: str, name: str):
    folder, _ = _scenario(scenario_id)
    if name not in SCENARIO_FILES:
        raise HTTPException(404)
    return _file(folder / name)


@app.get("/status", response_class=HTMLResponse)
def status_lookup(request: Request, message: str = ""):
    return _page(request, "lookup.html", portal="customer", message=message)


@app.post("/status")
def status_find(request: Request, reference: str = Form(...), dob: str = Form(...)):
    found = process.lookup(reference, dob)
    if not found:
        return RedirectResponse(
            "/status?message=We could not find an application with that reference and date of birth.",
            status_code=303,
        )
    _remember(request, found["reference"])
    return RedirectResponse(f"/status/{found['reference']}", status_code=303)


@app.get("/status/{reference}", response_class=HTMLResponse)
def status_page(request: Request, reference: str, message: str = ""):
    found = _owned(request, reference)
    if not found:
        return RedirectResponse("/status", status_code=303)
    return _page(request, "status.html", portal="customer", status=_status_json(found), message=message,
                 replacement=_demo_replacement(found))


@app.get("/api/status/{reference}")
def status_api(request: Request, reference: str, dob: str = ""):
    found = process.lookup(reference, dob) if dob else _owned(request, reference)
    if not found:
        return JSONResponse({"error": "Not found"}, status_code=404)
    return _status_json(found)


@app.post("/status/{reference}/reupload")
async def status_reupload(
    request: Request,
    reference: str,
    document: UploadFile | None = File(None),
    selfie: UploadFile | None = File(None),
):
    found = _owned(request, reference)
    if not found:
        return RedirectResponse("/status", status_code=303)
    if found["status"] != "info_requested":
        return RedirectResponse(f"/status/{reference}", status_code=303)
    with tempfile.TemporaryDirectory() as tmp:
        doc_file = await _save_upload(document, Path(tmp) / "document") if document and document.filename else None
        selfie_file = await _save_upload(selfie, Path(tmp) / "selfie") if selfie and selfie.filename else None
        if not doc_file and not selfie_file:
            return RedirectResponse(f"/status/{reference}?message=Upload a new document or selfie as a PNG or JPEG.",
                                    status_code=303)
        process.reupload(found["application_id"], doc_file, selfie_file)
    return RedirectResponse(f"/status/{reference}", status_code=303)


# Bank portal

@app.get("/bank/login", response_class=HTMLResponse)
def bank_login_form(request: Request, message: str = ""):
    return _page(request, "login.html", portal="bank", message=message, reviewers=REVIEWERS)


@app.post("/bank/login")
def bank_login(request: Request, password: str = Form(...), reviewer: str = Form("")):
    if not secrets.compare_digest(password, BANK_DEMO_PASSWORD):
        return RedirectResponse("/bank/login?message=That password is not right.", status_code=303)
    request.session["bank"] = reviewer if reviewer in REVIEWERS else REVIEWERS[0]
    return RedirectResponse("/bank", status_code=303)


@app.post("/bank/logout")
def bank_logout(request: Request):
    request.session.pop("bank", None)
    return RedirectResponse("/", status_code=303)


@app.get("/bank", response_class=HTMLResponse)
def bank_overview(request: Request, tab: str = ""):
    if not _bank(request):
        return _to_login()
    if tab:
        return RedirectResponse("/bank/customers" if tab == "customers" else f"/bank/verification?tab={tab}",
                                status_code=307)
    if not _database_ready():
        return _page(request, "setup.html", portal="bank")
    figures = metrics.headline()
    days = metrics.trend()
    return _page(request, "overview.html", portal="bank", page="overview", figures=figures,
                 outcomes=metrics.outcomes(figures), chart=charts.trend(days), days=days,
                 reasons=metrics.exception_reasons(), insights=metrics.insights(), fingerprint=_fingerprint())


class AskBody(BaseModel):
    question: str = ""
    suggestion: int | None = None
    history: list = []


class SetupBody(BaseModel):
    url: str = ""
    model: str = ""
    key: str = ""
    timeout: str = "30"


@app.post("/bank/api/intelligence/setup")
def bank_intelligence_setup(request: Request, body: SetupBody):
    """Connect Ask Intelligence to a model endpoint. Saved only after a successful test call."""
    if not _bank(request):
        return JSONResponse({"error": "Sign in"}, status_code=401)
    error = intelligence.configure(body.url, body.model, body.key, body.timeout)
    if error:
        return JSONResponse({"error": error}, status_code=400)
    return {"ok": True, "config": intelligence.config()}


@app.post("/bank/api/intelligence")
def bank_intelligence(request: Request, body: AskBody):
    """Ask Intelligence. Read-only: it can only run the analytical functions in app/intelligence.py."""
    if not _bank(request):
        return JSONResponse({"error": "Sign in"}, status_code=401)
    if body.suggestion is not None:
        result = intelligence.suggestion(body.suggestion)
    else:
        result = intelligence.ask(body.question, body.history)
    html = templates.env.get_template("_answer.html").render(answer=result["answer"])
    return {"plan": result["plan"], "html": html}


@app.get("/bank/verification", response_class=HTMLResponse)
def bank_verification(request: Request, tab: str = "review"):
    if not _bank(request):
        return _to_login()
    if not _database_ready():
        return _page(request, "setup.html", portal="bank")
    tab = tab if tab in QUEUES else "review"
    rows = _queue_rows(tab)
    figures = metrics.headline()
    return _page(request, "verification.html", portal="bank", page="verification", tab=tab, tabs=QUEUES,
                 rows=rows, exceptions=_exceptions([r["application_id"] for r in rows]),
                 tab_counts=_queue_counts(figures), figures=figures, reasons=metrics.exception_reasons(),
                 fingerprint=_fingerprint(), now=demo_now())


@app.get("/bank/customers", response_class=HTMLResponse)
def bank_customers(request: Request, q: str = "", source: str = "onboarding"):
    if not _bank(request):
        return _to_login()
    if not _database_ready():
        return _page(request, "setup.html", portal="bank")
    source = source if source in metrics.CUSTOMER_SOURCES else "onboarding"
    found = metrics.customers(q=q, source=source)
    # Searching should not be interrupted by a reload when an application arrives.
    return _page(request, "customers.html", portal="bank", page="customers", rows=found["rows"],
                 matched=found["total"], q=q, source=source, sources=metrics.CUSTOMER_SOURCES,
                 counts=metrics.customer_counts(), fingerprint="" if q else _fingerprint())


@app.get("/bank/customers/{customer_id}", response_class=HTMLResponse)
def bank_customer(request: Request, customer_id: str):
    if not _bank(request):
        return _to_login()
    profile = metrics.customer(customer_id)
    if not profile:
        raise HTTPException(404, "Customer not found")
    order = list(CHECK_LABELS)
    profile["checks"].sort(key=lambda c: order.index(c["check_name"]) if c["check_name"] in order else 99)
    reviewers = [e["actor"] for e in profile["events"] if e["actor"] not in ACTORS]
    return _page(request, "customer.html", portal="bank", page="customers", c=profile,
                 application=profile["application"], age=_age(profile["dob"]),
                 expired=bool(profile["doc_expiry"]) and profile["doc_expiry"] < DEMO_AS_OF,
                 decided_by=reviewers[-1] if reviewers else "")


@app.get("/bank/customers/{customer_id}/photo")
def bank_customer_photo(request: Request, customer_id: str):
    if not _bank(request):
        raise HTTPException(401)
    found = query("SELECT photo_path FROM customers WHERE customer_id = ?", (customer_id,))
    if not found or not found[0]["photo_path"]:
        raise HTTPException(404)
    return _file(ROOT / found[0]["photo_path"])


@app.get("/bank/architecture", response_class=HTMLResponse)
def bank_architecture(request: Request):
    return _page(request, "architecture.html", portal="bank", page="architecture", provider=db.provider())


@app.get("/bank/api/fingerprint")
def bank_fingerprint(request: Request):
    if not _bank(request):
        return JSONResponse({"error": "Sign in"}, status_code=401)
    return {"fingerprint": _fingerprint()}


@app.get("/bank/applications", response_class=HTMLResponse)
def bank_applications(request: Request, status: str = "", channel: str = "", day: str = "", q: str = "",
                      start: str = "", end: str = "", check: str = ""):
    if not _bank(request):
        return _to_login()
    where, params = ["1 = 1"], []
    if start:
        where.append("substr(submitted_at, 1, 10) >= ?")
        params.append(start)
    if end:
        where.append("substr(submitted_at, 1, 10) <= ?")
        params.append(end)
    if check:
        where.append("application_id IN (SELECT application_id FROM verification_results "
                     "WHERE check_name = ? AND outcome = 'fail')")
        params.append(check)
    if status:
        where.append("status = ?")
        params.append(status)
    if channel:
        where.append("channel = ?")
        params.append(channel)
    if day:
        where.append("substr(submitted_at, 1, 10) = ?")
        params.append(day)
    if q:
        where.append("(reference = ? OR lower(declared_name) LIKE ?)")
        params.extend([q.strip().upper(), f"%{q.strip().lower()}%"])
    clause = " AND ".join(where)
    total = query(f"SELECT COUNT(*) AS n FROM applications WHERE {clause}", tuple(params))[0]["n"]
    rows = query(
        f"""
        SELECT application_id, reference, declared_name, channel, status, decision_source, submitted_at, is_live,
          doc_path
        FROM applications WHERE {clause}
        ORDER BY submitted_at DESC, application_id DESC LIMIT 100
        """,
        tuple(params),
    )
    return _page(request, "applications.html", portal="bank", page="applications", rows=rows, total=total,
                 status=status, channel=channel, day=day, q=q, start=start, end=end, check=check,
                 exceptions=_exceptions([r["application_id"] for r in rows]))


@app.get("/bank/applications/{application_id}", response_class=HTMLResponse)
def bank_case(request: Request, application_id: str, message: str = ""):
    if not _bank(request):
        return _to_login()
    application = process.get(application_id)
    if not application:
        raise HTTPException(404, "Application not found")
    checks = query("SELECT * FROM verification_results WHERE application_id = ?", (application_id,))
    order = list(CHECK_LABELS)
    checks.sort(key=lambda row: order.index(row["check_name"]) if row["check_name"] in order else 99)
    events = query("SELECT * FROM application_events WHERE application_id = ? ORDER BY event_at, event_id",
                   (application_id,))
    customer = None
    if application["customer_id"]:
        found = query("SELECT * FROM customers WHERE customer_id = ?", (application["customer_id"],))
        customer = found[0] if found else None
    extracted = json.loads(application["extracted_json"] or "{}")
    crops = {kind: _crop(application_id, kind).is_file() for kind in ("doc-face", "selfie-face")}
    is_open = application["status"] in OPEN_STATUSES
    return _page(request, "case.html", portal="bank", page="verification" if is_open else "applications",
                 application=application,
                 checks=checks, events=events, customer=customer, extracted=extracted, crops=crops,
                 is_open=is_open, message=message, advice=recommend(checks, application["status"]) if is_open else None,
                 exception=exception_of([c["check_name"] for c in checks if c["outcome"] == "fail"]))


@app.post("/bank/applications/{application_id}/decision")
def bank_decision(request: Request, application_id: str, action: str = Form(...), note: str = Form("")):
    if not _bank(request):
        return _to_login()
    application = process.get(application_id)
    if not application:
        raise HTTPException(404, "Application not found")
    back = f"/bank/applications/{application_id}"
    if application["status"] not in OPEN_STATUSES:
        return RedirectResponse(f"{back}?message=This application is already decided.", status_code=303)
    if action in ("reject", "request_info") and not note.strip():
        return RedirectResponse(f"{back}?message=Add a note that tells the applicant why.", status_code=303)
    try:
        process.decide(application_id, action, note, reviewer=_bank(request))
    except process.FaceUnresolved as error:
        return RedirectResponse(f"{back}?message={error}", status_code=303)
    except ValueError as error:
        raise HTTPException(400, str(error))
    return RedirectResponse(back, status_code=303)


@app.get("/bank/media/{application_id}/{kind}")
def bank_media(request: Request, application_id: str, kind: str):
    if not _bank(request):
        raise HTTPException(401)
    if kind in ("doc-face", "selfie-face"):
        path = _crop(application_id, kind)
    elif kind in ("doc", "selfie"):
        application = process.get(application_id)
        stored = application and application[f"{kind}_path" if kind == "selfie" else "doc_path"]
        if not stored:
            raise HTTPException(404)
        path = ROOT / stored
    else:
        raise HTTPException(404)
    return _file(path)


# Old v1 addresses

@app.get("/new")
def old_new():
    return RedirectResponse("/apply", status_code=307)


@app.get("/applications")
def old_applications():
    return RedirectResponse("/bank/applications", status_code=307)


@app.get("/applications/{application_id}")
def old_application(application_id: str):
    return RedirectResponse(f"/bank/applications/{application_id}", status_code=307)


@app.get("/story")
def old_story():
    return RedirectResponse("/bank", status_code=307)


# Helpers

def _database_ready() -> bool:
    try:
        query("SELECT COUNT(*) AS n FROM application_events")
        return True
    except Exception:
        return False


def _channel(request: Request) -> str:
    return "mobile" if "Mobi" in request.headers.get("user-agent", "") else "web"


async def _prepare(form: dict, consent: str, document, selfie, folder: Path) -> str:
    """Validate an application and save its two images in folder. Returns an error, or "" when ready."""
    if not consent:
        return "Please agree to the identity checks before you submit."
    if form["doc_type"] not in dict(DOC_TYPES):
        return "Choose a passport or a national ID card."
    if not selfie or not selfie.filename:
        return "Take a selfie with the camera, or upload a photo of your face."
    doc_file = await _save_upload(document, folder / "document")
    selfie_file = await _save_upload(selfie, folder / "selfie")
    if not doc_file or not selfie_file:
        return "Upload PNG or JPEG images. PDF is not supported in this demo."
    form["_doc"], form["_selfie"] = doc_file.name, selfie_file.name
    return ""


def _start(request: Request, form: dict, document: Path, selfie: Path, channel: str, cleanup: Path | None = None) -> str:
    job_id = uuid.uuid4().hex[:12]
    with JOBS_LOCK:
        if len(JOBS) > 200:
            for old in sorted(JOBS, key=lambda k: JOBS[k]["created"])[:100]:
                JOBS.pop(old, None)
        JOBS[job_id] = {"stage": "received", "done": False, "result": None, "error": "", "created": time.time()}

    def progress(stage: str) -> None:
        with JOBS_LOCK:
            JOBS[job_id]["stage"] = stage

    def work() -> None:
        try:
            result = process.submit(form, document, selfie, channel, progress=progress)
            update = {"result": result}
        except Exception as error:
            update = {"error": f"We could not complete the checks: {error}"}
        finally:
            if cleanup:
                shutil.rmtree(cleanup, ignore_errors=True)
        with JOBS_LOCK:
            JOBS[job_id].update(update, done=True)

    threading.Thread(target=work, daemon=True).start()
    request.session["jobs"] = (request.session.get("jobs", []) + [job_id])[-10:]
    return job_id


def _scenario(scenario_id: str):
    base = (ROOT / "data" / "scenarios").resolve()
    folder = (base / scenario_id).resolve()
    values_path = folder / "values.json"
    if folder.parent != base or not values_path.exists():
        raise HTTPException(404, "Unknown scenario")
    return folder, json.loads(values_path.read_text())


def _scenario_form(values: dict) -> dict:
    form = {key: values[key] for key in ("name", "dob", "email", "phone", "nationality", "doc_type", "doc_number")}
    return {**form, **{key: values.get(key, "") for key in ("address", "city", "occupation")}}


def _demo_replacement(application: dict) -> str:
    """The presenter's replacement selfie for a scenario applicant who was asked for a new one."""
    if application["status"] != "info_requested":
        return ""
    for values in _scenarios():
        if values.get("replacement") and values["doc_number"] == application["declared_doc_number"]:
            return f"/scenarios/{values['id']}/files/{values['replacement']}"
    return ""


async def _save_upload(upload: UploadFile | None, stem: Path) -> Path | None:
    if not upload or not upload.filename:
        return None
    suffix = Path(upload.filename).suffix.lower()
    if suffix not in IMAGE_TYPES:
        return None
    dest = stem.with_suffix(suffix)
    dest.write_bytes(await upload.read())
    return dest


def _after_submit(request: Request, result: dict):
    if result["kind"] == "created":
        _remember(request, result["reference"])
        return RedirectResponse(f"/status/{result['reference']}", status_code=303)
    return _duplicate(request, result)


def _duplicate(request: Request, result: dict):
    """Never reveal an existing reference unless this browser was already given it."""
    known = result.get("reference") in request.session.get("refs", [])
    return _page(request, "duplicate.html", portal="customer", duplicate=result,
                 reference=result.get("reference") if known else "")


def _remember(request: Request, reference: str) -> None:
    refs = [r for r in request.session.get("refs", []) if r != reference]
    request.session["refs"] = (refs + [reference])[-10:]


def _owned(request: Request, reference: str):
    reference = (reference or "").strip().upper()
    if reference not in request.session.get("refs", []):
        return None
    rows = query("SELECT * FROM applications WHERE reference = ?", (reference,))
    return rows[0] if rows else None


def _status_json(application: dict) -> dict:
    account = ""
    if application["customer_id"]:
        found = query("SELECT account_number FROM customers WHERE customer_id = ?", (application["customer_id"],))
        account = found[0]["account_number"] if found else ""
    updated = query("SELECT MAX(event_at) AS event_at FROM application_events WHERE application_id = ?",
                    (application["application_id"],))[0]["event_at"]
    return {
        "reference": application["reference"],
        "name": application["declared_name"],
        "first_name": (application["declared_name"] or "").split(" ")[0],
        "status": application["status"],
        "label": STATUS_LABELS.get(application["status"], application["status"]),
        "message": application["customer_message"] or "",
        "account_number": account,
        "account_display": " ".join(account[i:i + 4] for i in range(0, len(account), 4)),
        "submitted_at": application["submitted_at"],
        "updated_at": updated or application["submitted_at"],
    }


def _bank(request: Request) -> str:
    return request.session.get("bank") or ""


def _to_login():
    return RedirectResponse("/bank/login", status_code=303)


def _crop(application_id: str, kind: str) -> Path:
    live = upload_dir() / f"{application_id}-{kind}.png"
    return live if live.is_file() else ROOT / "data" / "specimens" / f"{application_id}-{kind}.png"


def _file(path: Path):
    path = path.resolve()
    allowed = [(ROOT / "data" / name).resolve() for name in MEDIA_FOLDERS] + [upload_dir().resolve()]
    if not any(path.is_relative_to(folder) for folder in allowed) or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path)


def _scenarios() -> list:
    folder = ROOT / "data" / "scenarios"
    if not folder.exists():
        return []
    return [json.loads(path.read_text()) for path in sorted(folder.glob("*/values.json"))]


def _fingerprint() -> str:
    row = query("SELECT COUNT(*) AS n, MAX(event_at) AS event_at FROM application_events")[0]
    return f"{row['n']}-{row['event_at']}"


def _exceptions(application_ids: list) -> dict:
    """The main exception for each application, from its failed checks."""
    if not application_ids:
        return {}
    placeholders = ", ".join("?" * len(application_ids))
    failed = {}
    for r in query(f"SELECT application_id, check_name FROM verification_results "
                   f"WHERE outcome = 'fail' AND application_id IN ({placeholders})", tuple(application_ids)):
        failed.setdefault(r["application_id"], []).append(r["check_name"])
    return {app_id: exception_of(names) or FAIL_LABELS.get(names[0], "") for app_id, names in failed.items()}


def _since() -> str:
    return (demo_now() - timedelta(minutes=60)).strftime("%Y-%m-%d %H:%M:%S")


def _queue_counts(figures: dict) -> dict:
    live = query("SELECT COUNT(*) AS n FROM applications WHERE is_live = 1 AND submitted_at >= ?", (_since(),))
    return {"review": figures["pending"], "live": int(live[0]["n"] or 0)}


def _queue_rows(tab: str) -> list:
    columns = ("application_id, reference, declared_name, channel, status, decision_source, submitted_at, is_live, "
               "face_score, doc_path")
    if tab == "live":
        return query(f"SELECT {columns} FROM applications WHERE is_live = 1 AND submitted_at >= ? "
                     "ORDER BY submitted_at DESC LIMIT 50", (_since(),))
    placeholders = ", ".join("?" * len(OPEN_STATUSES))
    return query(f"SELECT {columns} FROM applications WHERE status IN ({placeholders}) "
                 "ORDER BY is_live DESC, submitted_at DESC LIMIT 50", OPEN_STATUSES)


@app.middleware("http")
async def no_store(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith(("/api/", "/bank/api/")):
        response.headers["Cache-Control"] = "no-store"
    return response


templates.env.filters["ago"] = lambda stamp, now: _ago(stamp, now)


def _age(dob: str):
    try:
        born, today = date.fromisoformat(dob), date.fromisoformat(DEMO_AS_OF)
    except (TypeError, ValueError):
        return None
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def _ago(stamp: str, now: datetime) -> str:
    try:
        then = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return ""
    minutes = int((now - then).total_seconds() // 60)
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes} min ago"
    if minutes < 24 * 60:
        return f"{minutes // 60} h ago"
    return f"{minutes // (24 * 60)} d ago"
