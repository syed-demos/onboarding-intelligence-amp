# Onboarding Intelligence

A reusable Cloudera demonstration of digital account opening for a fictional bank, Meridian Bank. One Python application serves everything:

- **Customer portal.** Open an account in five screens (welcome, about you, document, selfie, consent). OCR reads the document and fills in the details; a face model compares the selfie with the document photo while the applicant watches each stage. The applicant gets an account confirmation, a rejection with the reason, or a reference to track a specialist review. Duplicate applications are stopped before any checks run.
- **Bank portal.** Reviewers sign in under a fictional name.
  - **Executive Overview:** business KPIs, a 30-day trend, outcomes and the top exceptions, all queried live. Optionally, **Ask Intelligence** answers questions about the same data in plain language (see below).
  - **Applications:** every live and historical application.
  - **Verification Centre:** the applications that need a decision, each with its evidence, face score against the threshold, checks and a recommended action that lists every failed check. Every decision is recorded under the reviewer's name and reaches the applicant within seconds.
  - **Customers:** everyone onboarded digitally, plus existing customers, searchable by name, email, customer ID, account, document number, phone or application reference. Each customer opens a profile with their photo, address, occupation, identity document and the onboarding checks that opened the account.
  - **Architecture:** how Cloudera runs it.

It is a sales demonstration, not a KYC product. Meridian Bank is fictional, every person and document is synthetic, and the pages say so.

**One process, four tables, one source of truth.** FastAPI, RapidOCR, OpenCV and seven business rules, on SQLite locally or Impala on Iceberg on Cloudera. Every figure on every page is a query against the same tables. No Node, and no external APIs except the optional assistant's model endpoint.

## Show it in about ten minutes

Two browser windows side by side: the customer portal on the left, the bank portal on the right. The **Presenter** button at the bottom right of the customer journey holds the four scenarios: **Walk through** fills each screen so you can narrate it; **Run now** submits straight away.

1. **Executive Overview** (right). Open <http://127.0.0.1:8000/bank>, choose a reviewer and sign in with `demo`.
2. **Instant approval** (left). Open <http://127.0.0.1:8000/apply> and walk through **Instant approval**. Omar Hassan's passport is read, his selfie matches, and he sees "Welcome aboard, Omar!" with his account number. The overview's totals change without a reload.
3. **Automatic rejection.** Run **Automatic rejection**. Sara Nasser's ID card expired, so she is told why straight away.
4. **Face mismatch.** Run **Face mismatch**. The selfie on Ahmed Karim's application is a different person, so he goes to specialist review. Leave his status page open.
5. **Resolve.** In the **Verification Centre**, open Ahmed's case. Approval is unavailable while the face check fails. Press **Request information**. On his status page press **Presenter: use replacement selfie**, then **Send to Meridian Bank**. The case is re-verified and passes; approve it. His status page turns to the account confirmation, and the history shows each step under the name of the person or system that took it.
6. **Duplicate.** Run **Duplicate application**. Omar is told he already has an account. The original reference is shown only in the browser that submitted it.
7. **Ask Intelligence.** On the Executive Overview press **Ask Intelligence** (connect the model once in the setup form if asked) and ask "Which channel has the highest rejection rate?", then "And last week?". Each answer shows its figures, chart or table, the date range, the source and a link to the matching applications. Ask about today: the applications you just submitted are counted.
8. **Architecture.** Close on the Architecture page: the same code runs on the laptop and on Cloudera.

`make reset` restores the seeded history. Applicants can come back through **Track application** with their reference and date of birth.

## Local deployment

Python 3.10 or newer:

```bash
make setup    # creates .venv, installs dependencies, downloads the face models, generates the data
make demo     # http://127.0.0.1:8000
make reset    # back to the seeded history
make test
```

`make setup PY=python3` if `python3.12` is not the command on that machine. Without Make:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python scripts/fetch_models.py
.venv/bin/python data/generate.py
.venv/bin/python -m app.run
```

`fetch_models.py` downloads two small ONNX face models from the OpenCV model zoo once. Before a customer meeting, run `.venv/bin/python scripts/check_ai.py`: it must print `PASS` (the fields of all three scenario documents, a face match for the first two and not the third).

The camera needs a secure origin: `http://127.0.0.1` or the HTTPS Cloudera Application URL. On a plain-HTTP LAN address use the upload field.

## Cloudera deployment: one-click AMP

The repository is an Applied ML Prototype (AMP). `.project-metadata.yaml` tells Cloudera AI how to build the whole demo: it creates the project, installs everything, creates and loads the Iceberg tables on Cloudera Data Warehouse, and starts the Application. The application code is the same as on the laptop; only the database connection changes.

**Before you launch**

- An **Impala virtual warehouse** in the same Cloudera environment as the Cloudera AI workbench. Its Data Connection appears under Project Settings > Data Connections.
- A **workload password** in your Cloudera AI user settings (User Settings > Environment Variables > `WORKLOAD_PASSWORD`).
- **Ranger**: your workload user may create a database (or use an existing one) and create, update and delete Iceberg tables in it.
- **Internet access** from the workbench to PyPI and GitHub, for the Python packages and the two face models.

**Launch**

1. In Cloudera AI, choose **New Project > AMPs**, or **Create a project from Git** with `https://github.com/syed-demos/onboarding-intelligence-amp`. An admin can instead add `catalog.yaml` to the AMP catalog (Site Administration > AMPs) so the demo appears as a tile.
2. Fill in the launch form. `BANK_DEMO_PASSWORD` is required. For the warehouse, give `IMPALA_CONNECTION_NAME`, the Data Connection's name; only without one, give `IMPALA_HOST` and `IMPALA_HTTP_PATH` from the warehouse JDBC URL. Leave user and password empty to use your own workload credentials. Choose the runtime **PBJ Workbench, Python 3.11, Standard** (any Python 3.10 or later works).
3. Launch. The setup runs these steps, each a job you can open and rerun:

| Step | What it does |
|---|---|
| 1 Install dependencies | `pip install -r requirements.txt`, downloads YuNet and SFace |
| 2 Generate demo data | 1,000 synthetic applications with documents and selfies, then `check_ai.py` |
| 3 Check Impala warehouse | connects, then create, insert, update, delete and drop on a scratch Iceberg table |
| 4 Load Iceberg tables | creates `IMPALA_DATABASE` and four Iceberg tables, loads 10,325 rows in multi-row inserts, checks every count, runs every dashboard query on Impala |
| Application | `scripts/amp/start_app.py` starts the app on `CDSW_APP_PORT`, behind Cloudera sign-in |

A **Reset demo data** job is created but not run: run it between demos to clear live submissions and reload the tables. To run without a warehouse, set `DATABASE_PROVIDER=sqlite` at launch; steps 3 and 4 are then skipped.

**If a step fails**, open its job history; the last lines say what to fix:

| Message | Fix |
|---|---|
| set IMPALA_CONNECTION_NAME ... or IMPALA_HOST | No warehouse configured: set one in Project Settings > Environment Variables, then rerun from step 3 |
| no workload password | Set `WORKLOAD_PASSWORD` in your user settings |
| could not connect or open the database | Wrong Data Connection name or host, wrong password, or Ranger denies the database |
| CREATE TABLE failed | Ranger does not allow creating tables in the database |
| UPDATE or DELETE failed | The warehouse lacks Iceberg format-version 2, which reviewer decisions and re-uploads need |
| could not download (step 1) | No internet access: copy the two `.onnx` files into `data/models` and rerun |

After fixing, rerun the failed job and the ones after it, then start the Application from the Applications page.

**Settings, for a manual setup or later changes** (Project Settings > Environment Variables; the Application inherits them):

```bash
DATABASE_PROVIDER=impala
IMPALA_CONNECTION_NAME=      # the warehouse Data Connection, or the next two
IMPALA_HOST=                 # host from the virtual warehouse JDBC URL
IMPALA_HTTP_PATH=cliservice  # httpPath from the JDBC URL
IMPALA_DATABASE=onboarding_intelligence
IMPALA_USER=                 # default HADOOP_USER_NAME
IMPALA_PASSWORD=             # default WORKLOAD_PASSWORD
BANK_DEMO_PASSWORD=          # required; choose your own
SESSION_SECRET=              # optional; otherwise one is kept in data/out/.session-secret
```

Each job runs a two-line entry script in `scripts/amp/` (`install.py`, `generate_data.py`, `check_warehouse.py`, `load_warehouse.py`, `reset.py`). Cloudera AI runs these in a Jupyter kernel, so they only import and call a step; the work runs as ordinary Python subprocesses. The same steps by hand, in a session: `python scripts/amp/setup.py install`, then `data`, `check-warehouse`, `load-warehouse`. `python scripts/check_impala.py --queries` prints every dashboard, customer and assistant figure; run it on the laptop with `DATABASE_PROVIDER=sqlite` and on Cloudera, and the figures must be identical.

Impala has no unique constraints, so duplicates are stopped in `app/process.py` before anything is written. Documents and selfies stay in the project filesystem. The application keeps one warehouse connection per worker thread and checks it after a minute idle.

## Ask Intelligence (optional)

A conversational panel on the Executive Overview, backed by a model on **Cloudera AI Inference**. The **Ask Intelligence** button is always shown. Until a model is connected, the panel opens on a one-time setup form: enter the endpoint URL, model id, API key and timeout, and press **Test and save**. The app makes one test call, and only if it succeeds writes the settings to `.env` (permissions 600) and turns the assistant on, with no restart. **Settings** in the panel changes them later; leave the key blank to keep the saved one. The key is never sent back to the browser. **Skip** leaves the suggested questions working, since they need no model. Everything else in the app works without it.

You can also set the same variables in `.env` or as Application environment variables:

```bash
INTELLIGENCE_URL=        # OpenAI-compatible base URL of the Cloudera AI Inference endpoint, ending in /v1
INTELLIGENCE_MODEL=      # the model id served by that endpoint
INTELLIGENCE_API_KEY=    # a token that can call the endpoint
INTELLIGENCE_TIMEOUT=30
```

How it works, all in `app/intelligence.py`:

1. The model receives the question, the last few questions and the plans chosen for them, and a list of seven analytical functions: `summary`, `compare_channels`, `compare_periods`, `trend`, `exceptions`, `outcomes` and `accounts_opened`. It replies with JSON naming one function and its parameters (date range, channel, metric, grouping).
2. The plan is validated (known function, known channel and metric, real dates). An invalid plan gets one retry; anything else is reported as unsupported.
3. The function runs the same queries as the dashboard (`app/metrics.py`), on SQLite or Impala. Every number, sentence, chart and table in the answer is written by the application from the query result. Relative dates such as "last week" are resolved against `DEMO_AS_OF`.

What the model never gets or does: no database rows, no customer names, documents or photos, no SQL, no access to decisions. Its own wording is discarded, so it cannot change a figure. The questions typed by the user are sent to the endpoint, so treat them like any other text sent to that service.

The suggested questions map straight to a plan, so they answer instantly and do not call the model. While the panel is open the page holds its live reload so a conversation is not interrupted; the conversation stays in the browser tab. With the endpoint unreachable, free-text questions say so and the suggestions keep working.

To add a question type, add a parameter model and a function in `app/intelligence.py`, register it in `FUNCTIONS`, and add a test that compares its figures with SQL.

## How a decision is made

Seven rules in `app/verify.py`. Only facts read with confidence reject; anything uncertain goes to a person. A rejecting rule needs the field it relies on read at `CERTAIN_MIN` confidence or more.

| Rule | If it fails |
| --- | --- |
| Document readable (OCR confidence at least `READABLE_MIN`, all fields read) | Review |
| Document not expired on `DEMO_AS_OF` | Reject. Review if read uncertainly |
| Passport MRZ check digits valid (passports only) | Reject. Review if not read or read uncertainly |
| Name, date of birth and number match the document | Review |
| Applicant is `ADULT_AGE` or older | Reject. Review if read uncertainly |
| Selfie matches the document photo (SFace score at least `FACE_MIN`) | Review |
| Email and phone not used with a different document | Review |

All pass: approved, with a customer row and a synthetic account number. A reviewer cannot approve while the face check fails; a replacement selfie is re-verified first.

## Where the figures come from

- **Every figure is a live query.** `app/metrics.py` defines each KPI once; the Executive Overview, the Verification Centre and the tests all use it. A live submission changes the overview within seconds.
- **Real in every submission:** OCR (RapidOCR), face detection and comparison (OpenCV YuNet and SFace), the rules, the duplicate check, the processing time, and every row written, including the event history.
- **Seeded:** 300 existing customers and 1,000 applications over the 30 days ending on `DEMO_AS_OF`. Every case a reviewer handled or still has to handle, plus a sample of automatic outcomes, has a rendered document, an independent selfie and a face score from the real model. Processing times are drawn from timings of the real pipeline measured during `make reset` on that machine. Historical rows are labelled "Seeded record". Addresses are in fictional Demoland cities, and each customer's photo is one of the 24 synthetic portraits in `data/faces/` (the closest by gender, region and age), so the same face appears on several customers. A customer onboarded live keeps the selfie that passed verification.
- **Synthetic:** the 24 identities in `data/faces/` were generated by an image model and are not real people. Documents are for the fictional Republic of Demoland, with ID numbers starting 999 and watermarked SPECIMEN.

## Customise

| Change | Where |
| --- | --- |
| Bank and product name | `BANK_NAME` (default "Meridian Bank", fictional) and `PRODUCT_NAME` |
| Bank portal password | `BANK_DEMO_PASSWORD` (default `demo`) |
| Reviewer names at sign-in | `BANK_REVIEWERS`, comma-separated fictional names, then `make reset` |
| Selfie match threshold | `FACE_MIN` (default 0.65; genuine demo selfies score 0.74 or more against the documents, different people 0.59 or less) |
| How certain a read must be before a rule rejects | `CERTAIN_MIN` (default 0.85) |
| Minimum age | `ADULT_AGE` (default 18) |
| Demo date | `DEMO_AS_OF`, then `make reset` so documents and history agree |
| Name match strictness | `NAME_MIN` (default 90, out of 100) |
| OCR confidence needed | `READABLE_MIN` (default 0.5) |
| Volume and outcome mix | `MIX` at the top of `data/generate.py`, then `make reset` |
| Channels | `CHANNELS` in `app/settings.py`, then `make reset` |
| Colours and layout | `app/static/style.css` and `app/templates/` |

## Troubleshooting

| Symptom | What to do |
| --- | --- |
| The landing page says the data is not ready | `make setup` |
| Face check says the model files are missing | `python scripts/fetch_models.py`. It refuses Git LFS pointer files |
| `check_ai.py` fails a field | Compare the scenario image in `data/scenarios/` with "Text the OCR engine returned" on the case page |
| A matching selfie goes to review | Check the score on the case page; poor light or a strong angle lowers it. Lower `FACE_MIN` only if `check_ai.py` still separates the third scenario |
| The camera does nothing | Not a secure origin, or the browser denied the camera. Use the upload field |
| OCR or OpenCV install fails in Workbench | Both are pip wheels, so no system package is needed. Fix the pip error |
| Port already in use | `PORT=8001 python -m app.run` |
| Impala connection fails | `check_impala.py` prints the driver error. Check `IMPALA_CONNECTION_NAME`, or host, port and `IMPALA_HTTP_PATH` from the JDBC URL. See "If a step fails" above |
| An overview figure looks wrong | It is a query on the current data. `make reset` removes demo submissions |
| Ask Intelligence opens on the setup form | No model is connected yet: fill in the form, or set `INTELLIGENCE_URL` and the others on the Application |
| Test and save fails | The message says why: HTTP 401/403 is the API key, HTTP 404 means the URL should be the base ending in `/v1` |
| The assistant says it is unavailable | The endpoint, model id or token is wrong, or the endpoint is scaled to zero. The suggested questions still work |

## Layout

```text
app/            the application: portals, metrics, OCR, face matching, rules, SQLite or Impala
data/           generator, fonts, synthetic faces; generated scenarios and specimen documents
sql/            sqlite.sql and impala.sql, the same four tables
scripts/        check_ai.py, fetch_models.py, check_impala.py, load_impala.py; amp/ holds the AMP steps and their job entry scripts
tests/          rules, check digits, the four scenarios, the bank decisions, the overview figures, the assistant and the AMP
.project-metadata.yaml   the AMP: launch form, setup jobs and the Application
catalog.yaml    an AMP catalog entry, for an admin to add the demo as a tile
assets/         the catalog thumbnail
```

The four tables are `customers`, `applications`, `verification_results` and `application_events`. Images are files, not database blobs.
