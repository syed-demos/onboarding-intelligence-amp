"""Every business figure the bank portal shows, counted from the four tables.

The Executive Overview, the Verification Centre and the tests all read from
here, so there is one definition of each figure. The SQL is limited to what
SQLite and Impala both accept: COUNT, SUM over CASE, substr on text dates and
GROUP BY position.
"""

from datetime import date, timedelta

from app.db import query
from app.settings import CHANNELS, DEMO_AS_OF
from app.verify import EXCEPTION_NAMES, FAIL_LABELS, OPEN_STATUSES

TREND_DAYS = 30
CHANNEL_NAMES = dict(CHANNELS)
_OPEN = ", ".join(f"'{s}'" for s in OPEN_STATUSES)


def headline() -> dict:
    """Key figures for the Executive Overview, each with the basis it is a share of."""
    row = query(
        f"""
        SELECT COUNT(*) AS total,
          SUM(CASE WHEN status = 'approved' AND decision_source = 'auto' THEN 1 ELSE 0 END) AS auto_approved,
          SUM(CASE WHEN status = 'approved' AND decision_source <> 'auto' THEN 1 ELSE 0 END) AS reviewer_approved,
          SUM(CASE WHEN status IN ({_OPEN}) THEN 1 ELSE 0 END) AS pending,
          SUM(CASE WHEN status = 'under_review' THEN 1 ELSE 0 END) AS under_review,
          SUM(CASE WHEN status = 'info_requested' THEN 1 ELSE 0 END) AS info_requested,
          SUM(CASE WHEN status = 'rejected' THEN 1 ELSE 0 END) AS rejected,
          SUM(CASE WHEN substr(submitted_at, 1, 10) = '{DEMO_AS_OF}' THEN 1 ELSE 0 END) AS today,
          SUM(CASE WHEN is_live = 1 THEN 1 ELSE 0 END) AS live,
          AVG(processing_ms) AS avg_ms,
          SUM(CASE WHEN processing_ms IS NOT NULL THEN 1 ELSE 0 END) AS timed
        FROM applications
        """
    )[0]
    figures = {key: int(value or 0) for key, value in row.items() if key != "avg_ms"}
    total = figures["total"]
    figures["approved"] = figures["auto_approved"] + figures["reviewer_approved"]
    figures["accounts_opened"] = int(query(
        "SELECT COUNT(*) AS n FROM customers WHERE source = 'onboarding'")[0]["n"] or 0)
    figures["auto_rate"] = _rate(figures["auto_approved"], total)
    figures["rejected_rate"] = _rate(figures["rejected"], total)
    figures["avg_seconds"] = round(float(row["avg_ms"] or 0) / 1000, 1)
    return figures


def outcomes(figures: dict) -> list:
    """(css class, label, count) in the order the outcome bar is drawn."""
    return [
        ("auto", "Automatically approved", figures["auto_approved"]),
        ("reviewer", "Reviewer approved", figures["reviewer_approved"]),
        ("review", "Pending resolution", figures["pending"]),
        ("rejected", "Rejected", figures["rejected"]),
    ]


def trend(days: int = TREND_DAYS) -> list:
    """Applications submitted and accounts opened per day, for the days up to the demo date."""
    end = date.fromisoformat(DEMO_AS_OF)
    return daily((end - timedelta(days=days - 1)).isoformat(), end.isoformat())


# Filtered figures for the Ask Intelligence assistant. start and end are inclusive ISO
# dates or None; channel is a CHANNELS id or None. With no filters, window() equals headline().

def data_range() -> tuple:
    """The first and last day the data covers."""
    first = query("SELECT MIN(substr(submitted_at, 1, 10)) AS d FROM applications")[0]["d"] or DEMO_AS_OF
    return first, DEMO_AS_OF


def window(start: str | None = None, end: str | None = None, channel: str | None = None) -> dict:
    """The headline figures for applications submitted in a date range, optionally for one channel."""
    where, params = _scope("a.submitted_at", start, end, channel)
    row = query(
        f"""
        SELECT COUNT(*) AS total,
          SUM(CASE WHEN a.status = 'approved' AND a.decision_source = 'auto' THEN 1 ELSE 0 END) AS auto_approved,
          SUM(CASE WHEN a.status = 'approved' AND a.decision_source <> 'auto' THEN 1 ELSE 0 END) AS reviewer_approved,
          SUM(CASE WHEN a.status IN ({_OPEN}) THEN 1 ELSE 0 END) AS pending,
          SUM(CASE WHEN a.status = 'rejected' THEN 1 ELSE 0 END) AS rejected,
          SUM(a.processing_ms) AS total_ms,
          SUM(CASE WHEN a.processing_ms IS NOT NULL THEN 1 ELSE 0 END) AS timed
        FROM applications a {where}
        """,
        params,
    )[0]
    figures = {key: int(value or 0) for key, value in row.items()}
    where, params = _scope("c.created_at", start, end, channel)
    figures["accounts_opened"] = int(query(
        f"SELECT COUNT(*) AS n FROM customers c LEFT JOIN applications a ON a.application_id = c.application_id "
        f"{where} {'AND' if where else 'WHERE'} c.source = 'onboarding'", params)[0]["n"] or 0)
    return _rates(figures)


def by_channel(start: str | None = None, end: str | None = None) -> list:
    """window() for every channel, in the CHANNELS order."""
    where, params = _scope("a.submitted_at", start, end, None)
    rows = query(
        f"""
        SELECT a.channel AS channel, COUNT(*) AS total,
          SUM(CASE WHEN a.status = 'approved' AND a.decision_source = 'auto' THEN 1 ELSE 0 END) AS auto_approved,
          SUM(CASE WHEN a.status = 'approved' AND a.decision_source <> 'auto' THEN 1 ELSE 0 END) AS reviewer_approved,
          SUM(CASE WHEN a.status IN ({_OPEN}) THEN 1 ELSE 0 END) AS pending,
          SUM(CASE WHEN a.status = 'rejected' THEN 1 ELSE 0 END) AS rejected,
          SUM(a.processing_ms) AS total_ms,
          SUM(CASE WHEN a.processing_ms IS NOT NULL THEN 1 ELSE 0 END) AS timed
        FROM applications a {where} GROUP BY 1
        """,
        params,
    )
    found = {r["channel"]: {k: int(v or 0) for k, v in r.items() if k != "channel"} for r in rows}
    where, params = _scope("c.created_at", start, end, None)
    opened = {r["channel"]: int(r["n"]) for r in query(
        f"SELECT a.channel AS channel, COUNT(*) AS n FROM customers c "
        f"JOIN applications a ON a.application_id = c.application_id "
        f"{where} {'AND' if where else 'WHERE'} c.source = 'onboarding' GROUP BY 1", params)}
    empty = {"total": 0, "auto_approved": 0, "reviewer_approved": 0, "pending": 0, "rejected": 0,
             "total_ms": 0, "timed": 0}
    return [{"channel": code, "label": label, **_rates({**found.get(code, empty), "accounts_opened": opened.get(code, 0)})}
            for code, label in CHANNELS]


def daily(start: str, end: str, channel: str | None = None) -> list:
    """Applications submitted and accounts opened on each day from start to end, zero-filled."""
    where, params = _scope("a.submitted_at", start, end, channel)
    submitted = {r["on_date"]: int(r["n"]) for r in query(
        f"SELECT substr(a.submitted_at, 1, 10) AS on_date, COUNT(*) AS n FROM applications a {where} GROUP BY 1",
        params)}
    where, params = _scope("c.created_at", start, end, channel)
    opened = {r["on_date"]: int(r["n"]) for r in query(
        f"SELECT substr(c.created_at, 1, 10) AS on_date, COUNT(*) AS n FROM customers c "
        f"LEFT JOIN applications a ON a.application_id = c.application_id "
        f"{where} {'AND' if where else 'WHERE'} c.source = 'onboarding' GROUP BY 1", params)}
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    out = []
    for offset in range((last - first).days + 1):
        day = (first + timedelta(days=offset)).isoformat()
        out.append({"day": day, "applications": submitted.get(day, 0), "opened": opened.get(day, 0)})
    return out


def failed_checks(start: str | None = None, end: str | None = None, channel: str | None = None) -> list:
    """Failed verification checks on applications submitted in the range, most common first."""
    where, params = _scope("a.submitted_at", start, end, channel)
    rows = query(
        f"""
        SELECT v.check_name AS check_name, COUNT(*) AS n,
          SUM(CASE WHEN a.status = 'rejected' THEN 1 ELSE 0 END) AS rejected,
          SUM(CASE WHEN a.status IN ({_OPEN}) THEN 1 ELSE 0 END) AS pending
        FROM verification_results v JOIN applications a ON a.application_id = v.application_id
        {where} {'AND' if where else 'WHERE'} v.outcome = 'fail'
        GROUP BY 1 ORDER BY 2 DESC, 1
        """,
        params,
    )
    return [{"check_name": r["check_name"], "label": FAIL_LABELS.get(r["check_name"], r["check_name"]),
             "n": int(r["n"]), "rejected": int(r["rejected"] or 0), "pending": int(r["pending"] or 0)} for r in rows]


OPENED_GROUPS = {"city": "c.city", "occupation": "c.occupation", "channel": "a.channel"}


def opened_by(group: str, start: str | None = None, end: str | None = None) -> list:
    """Accounts opened through digital onboarding in the range, counted by city, occupation or channel."""
    column = OPENED_GROUPS[group]
    where, params = _scope("c.created_at", start, end, None)
    rows = query(
        f"SELECT {column} AS grp, COUNT(*) AS n FROM customers c "
        f"LEFT JOIN applications a ON a.application_id = c.application_id "
        f"{where} {'AND' if where else 'WHERE'} c.source = 'onboarding' GROUP BY 1 ORDER BY 2 DESC, 1",
        params,
    )
    names = CHANNEL_NAMES if group == "channel" else {}
    return [{"key": r["grp"] or "", "label": names.get(r["grp"], r["grp"] or "Not provided"), "n": int(r["n"])}
            for r in rows]


def _scope(column: str, start: str | None, end: str | None, channel: str | None) -> tuple:
    """A WHERE clause on a text timestamp column and the channel, with its parameters."""
    where, params = [], []
    if start:
        where.append(f"substr({column}, 1, 10) >= ?")
        params.append(start)
    if end:
        where.append(f"substr({column}, 1, 10) <= ?")
        params.append(end)
    if channel:
        where.append("a.channel = ?")
        params.append(channel)
    return ("WHERE " + " AND ".join(where)) if where else "", tuple(params)


def _rates(figures: dict) -> dict:
    total = figures["total"]
    figures["approved"] = figures["auto_approved"] + figures["reviewer_approved"]
    figures["auto_rate"] = _rate(figures["auto_approved"], total)
    figures["approval_rate"] = _rate(figures["approved"], total)
    figures["rejected_rate"] = _rate(figures["rejected"], total)
    figures["avg_seconds"] = round(figures["total_ms"] / figures["timed"] / 1000, 1) if figures["timed"] else 0.0
    return figures


def exception_reasons() -> list:
    """Why the open applications stopped, most common first. One application can fail more than one check."""
    rows = query(
        f"""
        SELECT v.check_name AS check_name, COUNT(*) AS n FROM verification_results v
        JOIN applications a ON a.application_id = v.application_id
        WHERE v.outcome = 'fail' AND a.status IN ({_OPEN})
        GROUP BY 1 ORDER BY 2 DESC
        """
    )
    return [{"check_name": r["check_name"], "n": int(r["n"]),
             "label": EXCEPTION_NAMES.get(r["check_name"], r["check_name"])} for r in rows]


def insights() -> list:
    """Where the two most common exceptions concentrate, by channel."""
    face = query(
        """
        SELECT a.channel AS channel, COUNT(*) AS n FROM applications a
        JOIN application_events e ON e.application_id = a.application_id
        WHERE e.from_status IS NULL AND e.note LIKE 'Selfie does not match%'
        GROUP BY 1 ORDER BY 2 DESC
        """
    )
    expired = query(
        """
        SELECT a.channel AS channel, COUNT(*) AS n FROM applications a
        JOIN verification_results v ON v.application_id = a.application_id
        WHERE v.check_name = 'document_not_expired' AND v.outcome = 'fail'
        GROUP BY 1 ORDER BY 2 DESC
        """
    )
    out = []
    if face:
        top, total = face[0], sum(int(r["n"]) for r in face)
        out.append({
            "title": "Facial similarity exceptions",
            "value": int(top["n"]), "of": total,
            "text": f"of {total:,} face-match reviews were from the {_channel(top['channel'])}.",
        })
    if expired:
        top, total = expired[0], sum(int(r["n"]) for r in expired)
        out.append({
            "title": "Expired identity documents",
            "value": int(top["n"]), "of": total,
            "text": f"of {total:,} expired-document rejections were from the {_channel(top['channel'])}.",
        })
    return out


CUSTOMER_SOURCES = {"onboarding": "Onboarded digitally", "existing": "Existing customers", "all": "All customers"}


def customers(q: str = "", source: str = "onboarding", limit: int = 200) -> dict:
    """Customers matching a name, email, customer id, account, document number, phone or application reference."""
    where, params = [], []
    if source in ("onboarding", "existing"):
        where.append("c.source = ?")
        params.append(source)
    q = (q or "").strip()
    if q:
        exact = q.upper().replace(" ", "")
        where.append("(lower(c.full_name) LIKE ? OR lower(c.email) LIKE ? OR upper(c.customer_id) = ? "
                     "OR c.account_number = ? OR upper(c.doc_number) = ? OR a.reference = ? "
                     "OR replace(c.phone, ' ', '') LIKE ?)")
        params.extend([f"%{q.lower()}%", f"%{q.lower()}%", q.upper(), exact, exact, q.upper(),
                       f"%{q.replace(' ', '')}%"])
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    joined = "FROM customers c LEFT JOIN applications a ON a.application_id = c.application_id"
    total = int(query(f"SELECT COUNT(*) AS n {joined} {clause}", tuple(params))[0]["n"] or 0)
    rows = query(
        f"""
        SELECT c.customer_id, c.full_name, c.account_number, c.doc_type, c.created_at, c.application_id,
          c.city, c.source, a.reference, a.channel, a.decision_source
        {joined} {clause} ORDER BY c.created_at DESC, c.customer_id DESC LIMIT ?
        """,
        (*params, limit),
    )
    return {"rows": rows, "total": total}


def customer(customer_id: str) -> dict | None:
    """One customer with the application that opened their account, its checks and its history."""
    found = query("SELECT * FROM customers WHERE customer_id = ?", (customer_id,))
    if not found:
        return None
    profile = dict(found[0])
    application = None
    if profile.get("application_id"):
        rows = query("SELECT * FROM applications WHERE application_id = ?", (profile["application_id"],))
        application = rows[0] if rows else None
    profile["application"] = application
    profile["checks"] = query(
        "SELECT check_name, outcome, found FROM verification_results WHERE application_id = ?",
        (profile["application_id"],)) if application else []
    profile["events"] = query(
        "SELECT actor, to_status, note, event_at FROM application_events WHERE application_id = ? ORDER BY event_at, event_id",
        (profile["application_id"],)) if application else []
    return profile


def customer_counts() -> dict:
    rows = query("SELECT source, COUNT(*) AS n FROM customers GROUP BY 1")
    counts = {r["source"]: int(r["n"]) for r in rows}
    return {"onboarded": counts.get("onboarding", 0), "total": sum(counts.values())}


def _channel(channel_id: str) -> str:
    return CHANNEL_NAMES.get(channel_id, channel_id or "unknown channel")


def _rate(part: int, total: int) -> float:
    return round(part * 100 / total, 1) if total else 0.0
