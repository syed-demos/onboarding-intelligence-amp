"""Ask Intelligence: questions about the onboarding data, answered from live SQL.

The language model has one job: turn a question into a plan, which is the name
of one function below and its parameters, as JSON. The plan is validated, the
function runs the same queries as the Executive Overview (app/metrics.py) on
SQLite or Impala, and every number in the answer is written by this module from
the query result. The model never writes SQL or numbers, and nothing from the
database is sent to it: only the question, earlier questions and earlier plans.

Any OpenAI-compatible chat completions endpoint works. On Cloudera it is a
Cloudera AI Inference endpoint, set in .env or once from the panel's Settings.
Without it, the suggested questions still answer, since they need no model.
"""

import json
import os
from datetime import date, timedelta
from typing import Literal
from urllib.parse import urlencode

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError

from app import charts, db, metrics, settings
from app.settings import CHANNELS, DEMO_AS_OF

CHANNEL_NAMES = dict(CHANNELS)
MAX_QUESTION = 500
MAX_HISTORY = 6

# Named periods, resolved against the demo clock (DEMO_AS_OF), never the real date.
PERIODS = {
    "all": "all data",
    "today": "today",
    "yesterday": "yesterday",
    "last_7_days": "the last 7 days",
    "previous_7_days": "the previous 7 days",
    "last_14_days": "the last 14 days",
    "last_30_days": "the last 30 days",
    "this_week": "this week",
    "last_week": "last week",
}
# Metric name: (label, key in metrics.window(), format).
METRICS = {
    "applications": ("Applications", "total", "count"),
    "approved": ("Approved applications", "approved", "count"),
    "approval_rate": ("Approval rate", "approval_rate", "percent"),
    "auto_approval_rate": ("Automatic approval rate", "auto_rate", "percent"),
    "rejected": ("Rejected applications", "rejected", "count"),
    "rejection_rate": ("Rejection rate", "rejected_rate", "percent"),
    "pending": ("Pending resolution", "pending", "count"),
    "accounts_opened": ("Accounts opened", "accounts_opened", "count"),
    "avg_seconds": ("Average processing time", "avg_seconds", "seconds"),
}
Channel = Literal[tuple(CHANNEL_NAMES)]
Period = Literal[tuple(PERIODS)]
Metric = Literal[tuple(METRICS)]


class Unavailable(Exception):
    """The language model could not be reached or did not return a usable plan."""


class Unanswerable(Exception):
    """A valid plan that the data cannot answer, such as dates outside the data."""


class Params(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Range(Params):
    period: Period | None = None
    start: date | None = None
    end: date | None = None


class Summary(Params):
    range: Range = Range(period="all")
    channel: Channel | None = None


class CompareChannels(Params):
    range: Range = Range(period="all")
    metric: Metric = "applications"


class ComparePeriods(Params):
    first: Range = Range(period="last_7_days")
    second: Range = Range(period="previous_7_days")
    channel: Channel | None = None


class Trend(Params):
    range: Range = Range(period="last_30_days")
    channel: Channel | None = None


class Exceptions(Params):
    range: Range = Range(period="all")
    channel: Channel | None = None


class Outcomes(Params):
    range: Range = Range(period="all")
    channel: Channel | None = None


class AccountsOpened(Params):
    range: Range = Range(period="all")
    group_by: Literal["city", "occupation", "channel"] = "city"


# Questions offered in the panel. Each maps straight to a plan, so it needs no model call.
SUGGESTIONS = [
    ("How are we performing overall?", {"function": "summary", "params": {}}),
    ("Which channel has the highest rejection rate?",
     {"function": "compare_channels", "params": {"metric": "rejection_rate"}}),
    ("Show the daily trend for the last 14 days", {"function": "trend", "params": {"range": {"period": "last_14_days"}}}),
    ("Why are applications failing verification?", {"function": "exceptions", "params": {}}),
    ("Compare the last 7 days with the previous 7 days",
     {"function": "compare_periods", "params": {"first": {"period": "previous_7_days"},
                                                "second": {"period": "last_7_days"}}}),
    ("What is the outcome mix for the Mobile app?", {"function": "outcomes", "params": {"channel": "mobile"}}),
    ("Where are new customers based?", {"function": "accounts_opened", "params": {"group_by": "city"}}),
]


def enabled() -> bool:
    return bool(os.environ.get("INTELLIGENCE_URL", "").strip())


def config() -> dict:
    """The connection settings, without the API key, which never leaves the server."""
    return {"url": os.environ.get("INTELLIGENCE_URL", "").strip(),
            "model": os.environ.get("INTELLIGENCE_MODEL", "").strip(),
            "timeout": os.environ.get("INTELLIGENCE_TIMEOUT", "30").strip() or "30",
            "has_key": bool(os.environ.get("INTELLIGENCE_API_KEY", "").strip())}


def configure(url: str, model: str, key: str = "", timeout: str = "30") -> str:
    """Test a connection and save it to .env. Returns "" on success, otherwise what went wrong.

    A blank key keeps the saved one, so the settings can be changed without typing it again.
    """
    url, model, key, timeout = (str(v or "").strip() for v in (url, model, key, timeout))
    key = key or os.environ.get("INTELLIGENCE_API_KEY", "").strip()
    if not url.startswith(("https://", "http://")):
        return "The endpoint URL must start with https://"
    if not model:
        return "Enter the model id served by the endpoint."
    try:
        seconds = float(timeout or "30")
    except ValueError:
        return "The timeout must be a number of seconds."
    if not 1 <= seconds <= 300:
        return "The timeout must be between 1 and 300 seconds."
    values = {"INTELLIGENCE_URL": url.rstrip("/"), "INTELLIGENCE_MODEL": model,
              "INTELLIGENCE_API_KEY": key, "INTELLIGENCE_TIMEOUT": f"{seconds:g}"}
    if any(c in v for v in values.values() for c in "\r\n"):
        return "The settings cannot contain line breaks."
    try:
        _complete([{"role": "system", "content": 'Reply with {"function": "summary"}.'},
                   {"role": "user", "content": "Connection test"}], values, max_tokens=20)
    except Unavailable as error:
        return f"Could not reach the model: {str(error)[:200]}"
    settings.save_env(values)
    return ""


def ask(question: str, history: list) -> dict:
    """Answer a free-text question. Returns {"plan", "answer"}; plan is None when nothing ran."""
    question = (question or "").strip()[:MAX_QUESTION]
    if not question:
        return {"plan": None, "answer": _info("Ask a question", "Type a question, or choose one of the suggestions.")}
    if not enabled():
        return {"plan": None, "answer": _info(
            "Connect a language model first",
            "Typed questions need a Cloudera AI Inference endpoint. Open Settings in this panel to connect one. "
            "The suggested questions work without it.")}
    turns = [t for t in (_clean_turn(t) for t in (history or [])[-MAX_HISTORY:]) if t]
    messages = [{"role": "system", "content": _system_prompt()}]
    for turn in turns:
        messages.append({"role": "user", "content": turn["question"]})
        messages.append({"role": "assistant", "content": json.dumps(turn["plan"])})
    messages.append({"role": "user", "content": question})
    try:
        plan = _plan_from(_complete(messages))
        try:
            validate(plan)
        except (ValueError, ValidationError) as error:
            messages += [{"role": "assistant", "content": json.dumps(plan)},
                         {"role": "user", "content": f"That plan is not valid: {_short(error)}. Reply with a corrected plan."}]
            plan = _plan_from(_complete(messages))
    except Unavailable:
        return {"plan": None, "answer": _info(
            "The assistant is unavailable",
            "The language model could not be reached, so free-text questions are paused. "
            "The suggested questions still work, and every figure on this page is live.", tone="error")}
    return run(plan)


def suggestion(index: int) -> dict:
    if not 0 <= index < len(SUGGESTIONS):
        return {"plan": None, "answer": _info("Unknown suggestion", "Choose one of the suggested questions.")}
    return run(SUGGESTIONS[index][1])


def run(plan: dict) -> dict:
    """Validate a plan and answer it from the database."""
    try:
        name, params = validate(plan)
    except (ValueError, ValidationError):
        return {"plan": None, "answer": _unsupported()}
    if name == "unsupported":
        return {"plan": None, "answer": _unsupported()}
    try:
        answer = FUNCTIONS[name][1](params)
    except Unanswerable as error:
        return {"plan": None, "answer": _info("No data for that question", str(error))}
    return {"plan": {"function": name, "params": params.model_dump(mode="json", exclude_none=True)}, "answer": answer}


def validate(plan) -> tuple:
    if not isinstance(plan, dict) or not isinstance(plan.get("function"), str):
        raise ValueError("a plan is an object with a function name")
    name = plan["function"]
    if name == "unsupported":
        return name, None
    if name not in FUNCTIONS:
        raise ValueError(f"unknown function {name!r}")
    params = plan.get("params") or {}
    if not isinstance(params, dict):
        raise ValueError("params must be an object")
    return name, FUNCTIONS[name][0].model_validate(params)


# The analytical functions

def _summary(p: Summary) -> dict:
    scope = _scope(p.range, p.channel)
    f = metrics.window(scope["start"], scope["end"], p.channel)
    if not f["total"]:
        sentence = f"No applications were submitted {scope['phrase']}."
    else:
        sentence = (f"{f['total']:,} applications {scope['phrase']}: {f['auto_rate']}% approved automatically, "
                    f"{f['rejected_rate']}% rejected and {f['pending']:,} still pending.")
    return _answer(
        "Onboarding summary", sentence, scope,
        kpis=[
            {"label": "Applications", "value": f"{f['total']:,}", "sub": scope["dates"]},
            {"label": "Automatic approval rate", "value": f"{f['auto_rate']}%",
             "sub": f"{f['auto_approved']:,} of {f['total']:,}"},
            {"label": "Accounts opened", "value": f"{f['accounts_opened']:,}", "sub": "opened in this period"},
            {"label": "Pending resolution", "value": f"{f['pending']:,}", "sub": f"of {f['total']:,}"},
            {"label": "Rejection rate", "value": f"{f['rejected_rate']}%", "sub": f"{f['rejected']:,} of {f['total']:,}"},
            {"label": "Avg. processing time", "value": f"{f['avg_seconds']}s", "sub": f"over {f['timed']:,} applications"},
        ],
        tables="applications, customers",
        link=_link(scope, "Open these applications"),
    )


def _compare_channels(p: CompareChannels) -> dict:
    scope = _scope(p.range, None)
    label, key, kind = METRICS[p.metric]
    rows = metrics.by_channel(scope["start"], scope["end"])
    ranked = [r for r in rows if r["total"] or kind == "count"]
    ranked.sort(key=lambda r: r[key], reverse=True)
    if not any(r["total"] for r in rows):
        raise Unanswerable(f"No applications were submitted {scope['phrase']}.")
    top, bottom = ranked[0], ranked[-1]
    sentence = (f"{top['label']} has the highest {label.lower()} {scope['phrase']} at {_fmt(top[key], kind)}; "
                f"{bottom['label']} has the lowest at {_fmt(bottom[key], kind)}.")
    return _answer(
        f"{label} by channel", sentence, scope,
        bars=[{"label": r["label"], "value": r[key], "text": _fmt(r[key], kind) + _basis(r, kind)} for r in ranked],
        table={"columns": ["Channel", "Applications", "Approval rate", "Rejection rate", "Pending", "Avg. time"],
               "rows": [[r["label"], f"{r['total']:,}", f"{r['approval_rate']}%", f"{r['rejected_rate']}%",
                         f"{r['pending']:,}", f"{r['avg_seconds']}s"] for r in rows]},
        tables="applications, customers",
        link=_link({**scope, "channel": top["channel"]}, f"Open {top['label']} applications"),
    )


def _compare_periods(p: ComparePeriods) -> dict:
    first, second = _scope(p.first, p.channel), _scope(p.second, p.channel)
    a = metrics.window(first["start"], first["end"], p.channel)
    b = metrics.window(second["start"], second["end"], p.channel)
    shown = ["applications", "auto_approval_rate", "approval_rate", "rejection_rate", "pending", "accounts_opened",
             "avg_seconds"]
    rows = []
    for name in shown:
        label, key, kind = METRICS[name]
        rows.append([label, _fmt(a[key], kind), _fmt(b[key], kind), _change(a[key], b[key], kind)])
    direction = "up" if b["total"] > a["total"] else "down" if b["total"] < a["total"] else "unchanged"
    sentence = (f"Applications were {direction} from {a['total']:,} in {first['label']} to {b['total']:,} in "
                f"{second['label']}; automatic approval went from {a['auto_rate']}% to {b['auto_rate']}%.")
    scope = {**second, "dates": f"{first['dates']} and {second['dates']}", "note": first["note"] or second["note"]}
    return _answer(
        "Period comparison", sentence, scope,
        table={"columns": ["Metric", first["label"].capitalize(), second["label"].capitalize(), "Change"], "rows": rows},
        tables="applications, customers",
        link=_link(second, f"Open applications from {second['label']}"),
    )


def _trend(p: Trend) -> dict:
    scope = _scope(p.range, p.channel)
    first, last = metrics.data_range()
    days = metrics.daily(scope["start"] or first, scope["end"] or last, p.channel)
    total = sum(d["applications"] for d in days)
    opened = sum(d["opened"] for d in days)
    busiest = max(days, key=lambda d: (d["applications"], d["day"]))
    sentence = f"{total:,} applications and {opened:,} accounts opened {scope['phrase']}."
    if total:
        sentence += f" The busiest day was {busiest['day']} with {busiest['applications']:,} applications."
    return _answer(
        "Daily trend", sentence, scope,
        kpis=[{"label": "Applications", "value": f"{total:,}", "sub": f"over {len(days)} days"},
              {"label": "Accounts opened", "value": f"{opened:,}", "sub": scope["dates"]},
              {"label": "Busiest day", "value": busiest["day"][5:] if total else "—",
               "sub": f"{busiest['applications']:,} applications" if total else ""}],
        trend=charts.trend(days, width=440, height=190),
        tables="applications, customers",
        link=_link(scope, "Open these applications"),
    )


def _exceptions(p: Exceptions) -> dict:
    scope = _scope(p.range, p.channel)
    rows = metrics.failed_checks(scope["start"], scope["end"], p.channel)
    total = metrics.window(scope["start"], scope["end"], p.channel)["total"]
    if not rows:
        return _answer("Failed verification checks", f"No checks failed {scope['phrase']}.", scope,
                       tables="verification_results, applications")
    top = rows[0]
    sentence = (f"The most common failed check {scope['phrase']} was {top['label'].lower()}: "
                f"{top['n']:,} of {total:,} applications, {top['pending']:,} of them still pending.")
    return _answer(
        "Failed verification checks", sentence, scope,
        bars=[{"label": r["label"], "value": r["n"],
               "text": f"{r['n']:,} · {r['pending']:,} pending · {r['rejected']:,} rejected"} for r in rows],
        tables="verification_results, applications",
        link=_link({**scope, "check": top["check_name"]}, f"Open applications that failed: {top['label'].lower()}"),
    )


def _outcomes(p: Outcomes) -> dict:
    scope = _scope(p.range, p.channel)
    f = metrics.window(scope["start"], scope["end"], p.channel)
    total = f["total"]
    if not total:
        raise Unanswerable(f"No applications were submitted {scope['phrase']}.")
    parts = [("Automatically approved", f["auto_approved"]), ("Reviewer approved", f["reviewer_approved"]),
             ("Pending resolution", f["pending"]), ("Rejected", f["rejected"])]
    sentence = (f"Of {total:,} applications {scope['phrase']}, {f['auto_approved']:,} were approved automatically "
                f"({f['auto_rate']}%), {f['reviewer_approved']:,} by a reviewer, {f['pending']:,} are pending and "
                f"{f['rejected']:,} were rejected.")
    return _answer(
        "Application outcomes", sentence, scope,
        bars=[{"label": name, "value": n, "text": f"{n:,} · {_pct(n, total)}%"} for name, n in parts],
        tables="applications",
        link=_link(scope, "Open these applications"),
    )


def _accounts_opened(p: AccountsOpened) -> dict:
    scope = _scope(p.range, None)
    rows = metrics.opened_by(p.group_by, scope["start"], scope["end"])
    total = sum(r["n"] for r in rows)
    if not total:
        raise Unanswerable(f"No accounts were opened digitally {scope['phrase']}.")
    noun = {"city": "city", "occupation": "occupation", "channel": "channel"}[p.group_by]
    top = rows[0]
    sentence = (f"{total:,} accounts were opened through digital onboarding {scope['phrase']}. "
                f"The leading {noun} was {top['label']} with {top['n']:,} ({_pct(top['n'], total)}%).")
    return _answer(
        f"Accounts opened by {noun}", sentence, scope,
        bars=[{"label": r["label"], "value": r["n"], "text": f"{r['n']:,} · {_pct(r['n'], total)}%"} for r in rows[:10]],
        tables="customers, applications",
        link={"href": "/bank/customers", "text": "Open Customers"},
    )


FUNCTIONS = {
    "summary": (Summary, _summary, "Headline figures: applications, approval and rejection rates, pending, "
                "accounts opened, average processing time. Params: range, channel."),
    "compare_channels": (CompareChannels, _compare_channels, "Rank every channel on one metric. Params: range, metric."),
    "compare_periods": (ComparePeriods, _compare_periods, "Compare headline figures between two date ranges. "
                        "Params: first, second (each a range), channel."),
    "trend": (Trend, _trend, "Applications and accounts opened per day. Params: range, channel."),
    "exceptions": (Exceptions, _exceptions, "Which verification checks failed and how often (face mismatch, "
                   "details mismatch, expired document, unreadable document...). Params: range, channel."),
    "outcomes": (Outcomes, _outcomes, "Split of automatically approved, reviewer approved, pending and rejected. "
                 "Params: range, channel."),
    "accounts_opened": (AccountsOpened, _accounts_opened, "Accounts opened digitally, counted by city, occupation "
                        "or channel. Params: range, group_by."),
}


# Ranges, wording and links

def resolve(r: Range) -> tuple:
    """(start, end, label, note) for a range. start and end are None for all data."""
    first, last = metrics.data_range()
    today = date.fromisoformat(DEMO_AS_OF)
    if r.start or r.end:
        start, end = r.start or date.fromisoformat(first), r.end or today
        label = f"{start} to {end}"
    else:
        period = r.period or "all"
        if period == "all":
            return None, None, PERIODS["all"], ""
        monday = today - timedelta(days=today.weekday())
        start, end = {
            "today": (today, today),
            "yesterday": (today - timedelta(days=1), today - timedelta(days=1)),
            "last_7_days": (today - timedelta(days=6), today),
            "previous_7_days": (today - timedelta(days=13), today - timedelta(days=7)),
            "last_14_days": (today - timedelta(days=13), today),
            "last_30_days": (today - timedelta(days=29), today),
            "this_week": (monday, today),
            "last_week": (monday - timedelta(days=7), monday - timedelta(days=1)),
        }[period]
        label = PERIODS[period]
    if start > end:
        raise Unanswerable(f"The start date {start} is after the end date {end}.")
    if end.isoformat() < first or start.isoformat() > last:
        raise Unanswerable(f"The data covers {first} to {last}, so there is nothing for {start} to {end}.")
    note = ""
    if start.isoformat() < first or end.isoformat() > last:
        note = f"The data covers {first} to {last}, so the range was limited to those dates."
        start, end = max(start, date.fromisoformat(first)), min(end, today)
    return start.isoformat(), end.isoformat(), label, note


def _scope(r: Range, channel: str | None) -> dict:
    start, end, label, note = resolve(r)
    first, last = metrics.data_range()
    dates = f"{start or first} to {end or last}"
    if start and start == end:
        dates = start
    phrase = f"in {label}" if label != PERIODS["all"] else "across all data"
    if channel:
        phrase += f" through the {CHANNEL_NAMES[channel]}"
    return {"start": start, "end": end, "label": label, "dates": dates, "note": note, "phrase": phrase,
            "channel": channel, "check": None}


def _answer(title, sentence, scope, kpis=None, bars=None, table=None, trend=None, tables="", link=None) -> dict:
    filters = [f"Channel: {CHANNEL_NAMES[scope['channel']]}"] if scope.get("channel") else []
    engine = "Impala" if db.provider() == "impala" else "SQLite"
    return {"kind": "answer", "title": title, "sentence": sentence, "kpis": kpis or [], "bars": bars or [],
            "table": table, "trend": trend, "dates": scope["dates"], "filters": filters, "note": scope.get("note", ""),
            "source": f"Live SQL on {engine} · {tables}", "link": link}


def _info(title: str, text: str, tone: str = "info") -> dict:
    return {"kind": tone, "title": title, "sentence": text}


def _unsupported() -> dict:
    first, last = metrics.data_range()
    return _info("Not something I can answer", (
        "I answer questions about application volumes, approvals, rejections, pending cases, failed checks, "
        f"accounts opened, channels and daily trends, for dates from {first} to {last}. I don't look up individual "
        "customers or applications; use Customers or Applications for that."))


def _link(scope: dict, text: str) -> dict:
    query = {key: scope.get(key) for key in ("start", "end", "channel", "check")}
    return {"href": "/bank/applications?" + urlencode({k: v for k, v in query.items() if v}), "text": text}


def _fmt(value, kind: str) -> str:
    return {"count": f"{int(value):,}", "percent": f"{value}%", "seconds": f"{value}s"}[kind]


def _basis(row: dict, kind: str) -> str:
    return f" of {row['total']:,}" if kind == "percent" else ""


def _change(a, b, kind: str) -> str:
    if kind == "percent":
        diff = round(b - a, 1)
        return f"{diff:+.1f} pts"
    if kind == "seconds":
        return f"{round(b - a, 1):+.1f}s"
    diff = int(b) - int(a)
    return f"{diff:+,}" + (f" ({_pct(diff, a):+}%)" if a else "")


def _pct(part, total) -> float:
    return round(part * 100 / total, 1) if total else 0.0


# The language model

def _system_prompt() -> str:
    first, last = metrics.data_range()
    functions = "\n".join(f"- {name}: {spec[2]}" for name, spec in FUNCTIONS.items())
    return f"""You route questions about a bank's digital account opening data to one analytical function.
Reply with one JSON object and nothing else: {{"function": "<name>", "params": {{...}}}}.

Functions:
{functions}

Parameters:
- range: {{"period": one of {list(PERIODS)}}} or {{"start": "YYYY-MM-DD", "end": "YYYY-MM-DD"}}. Omit for all data.
  Today is {DEMO_AS_OF}. The data covers {first} to {last}.
- channel: one of {json.dumps(CHANNEL_NAMES)} (use the id). Omit for all channels.
- metric (compare_channels): one of {list(METRICS)}.
- group_by (accounts_opened): city, occupation or channel.

Rules:
- For a follow-up, start from your previous plan and change only what the user changed.
- "Compare X with Y" for two periods is compare_periods with first = X and second = Y.
- Questions about a named person, an individual application, documents, photos, predictions, or anything these
  functions cannot answer: reply {{"function": "unsupported"}}.
- Never include figures in your reply. The application computes every number."""


def _complete(messages: list, values: dict | None = None, max_tokens: int = 300) -> str:
    setting = (values or os.environ).get
    url = setting("INTELLIGENCE_URL", "").strip().rstrip("/")
    if not url:
        raise Unavailable("INTELLIGENCE_URL is not set")
    key = setting("INTELLIGENCE_API_KEY", "").strip()
    body = {"model": setting("INTELLIGENCE_MODEL", "").strip(), "messages": messages,
            "temperature": 0, "max_tokens": max_tokens}
    try:
        response = httpx.post(f"{url}/chat/completions", json=body,
                              headers={"Authorization": f"Bearer {key}"} if key else {},
                              timeout=float(setting("INTELLIGENCE_TIMEOUT", "30") or "30"))
        if response.status_code in (401, 403):
            raise Unavailable(f"the endpoint refused the API key (HTTP {response.status_code})")
        if response.status_code == 404:
            raise Unavailable("no chat completions endpoint at that URL (HTTP 404); it usually ends in /v1")
        response.raise_for_status()
        return response.json()["choices"][0]["message"]["content"] or ""
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as error:
        raise Unavailable(str(error)) from error


def _plan_from(text: str) -> dict:
    """The first JSON object in the model's reply."""
    start = (text or "").find("{")
    if start < 0:
        raise Unavailable("The model did not return a plan")
    try:
        plan, _ = json.JSONDecoder().raw_decode(text[start:])
    except ValueError as error:
        raise Unavailable("The model returned malformed JSON") from error
    if not isinstance(plan, dict):
        raise Unavailable("The model did not return a plan")
    return plan


def _clean_turn(turn) -> dict | None:
    """A history turn from the browser, kept only if its plan is still valid."""
    if not isinstance(turn, dict) or not isinstance(turn.get("question"), str):
        return None
    try:
        name, params = validate(turn.get("plan"))
    except (ValueError, ValidationError):
        return None
    if name == "unsupported":
        return None
    return {"question": turn["question"][:MAX_QUESTION],
            "plan": {"function": name, "params": params.model_dump(mode="json", exclude_none=True)}}


def _short(error: Exception) -> str:
    if isinstance(error, ValidationError):
        return "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors()[:3])
    return str(error)
