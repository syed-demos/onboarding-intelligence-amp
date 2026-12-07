"""Read an identity card or passport with RapidOCR.

The specimen documents print each field as `LABEL: value`, and passports also
carry a machine-readable zone. Labels are the fallback. The MRZ is used only
when its check digits validate, because a bad read of the MRZ is worse than
the label.
"""

import re

_engine = None

MONTHS = {name: i for i, name in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1
)}

# Spaces are optional because OCR often returns FULLNAME rather than FULL NAME.
LABELS = [
    (re.compile(r"FULL\s*NAME\s*:?\s*(.*)$"), "full_name"),
    (re.compile(r"DATE\s*OF\s*BIRTH\s*:?\s*(.*)$"), "dob"),
    (re.compile(r"DOCUMENT\s*NUMBER\s*:?\s*(.*)$"), "doc_number"),
    (re.compile(r"\bID\s*NUMBER\s*:?\s*(.*)$"), "doc_number"),
    (re.compile(r"DATE\s*OF\s*EXPIRY\s*:?\s*(.*)$"), "expiry"),
    (re.compile(r"NATIONALITY\s*:?\s*(.*)$"), "nationality"),
]


def get_engine():
    global _engine
    if _engine is None:
        from rapidocr_onnxruntime import RapidOCR
        _engine = RapidOCR()
    return _engine


def read_document(path) -> dict:
    """Return extracted fields. Never raises: a failure comes back as an empty read."""
    try:
        lines = _recognize(path)
    except Exception as exc:
        return {"mean_confidence": 0.0, "raw_lines": [], "error": str(exc), "doc_type": ""}
    return parse_lines(lines)


def _recognize(path) -> list:
    out = get_engine()(str(path))
    result = out[0] if isinstance(out, tuple) else out
    if result is None:
        return []
    txts = getattr(result, "txts", None)
    if txts is not None:
        scores = list(getattr(result, "scores", []) or [])
        return [{"text": str(t), "score": float(scores[i]) if i < len(scores) else 0.0} for i, t in enumerate(txts)]
    lines = []
    for item in result:
        lines.append({"text": str(item[1]), "score": float(item[2])})
    return lines


def parse_lines(lines: list) -> dict:
    normed = [{"text": _norm(l["text"]), "score": float(l.get("score") or 0)} for l in lines if _norm(l.get("text", ""))]
    fields = {}
    for line in normed:
        for pattern, key in LABELS:
            match = pattern.search(line["text"])
            if not match or key in fields:
                continue
            value = _clean_value(key, match.group(1))
            if value:
                fields[key] = {"value": value, "confidence": round(line["score"], 4)}
    doc_type = ""
    blob = " ".join(l["text"] for l in normed)
    if "PASSPORT" in blob:
        doc_type = "passport"
    elif "IDENTITY" in blob:
        doc_type = "id_card"
    mrz = _read_mrz(normed)
    if mrz is None:
        mrz_status = "missing"
    elif not mrz["valid"]:
        mrz_status = "invalid"
    else:
        mrz_status = "valid"
        for key, value in mrz["fields"].items():
            # The MRZ carries a three-letter country code; the printed nationality reads better.
            if key == "nationality" and key in fields:
                continue
            fields[key] = {"value": value, "confidence": mrz["confidence"]}
        doc_type = doc_type or "passport"
    core = ["full_name", "dob", "doc_number", "expiry"]
    scores = [fields[k]["confidence"] if k in fields else 0.0 for k in core]
    return {
        "full_name": fields.get("full_name"),
        "dob": fields.get("dob"),
        "doc_number": fields.get("doc_number"),
        "expiry": fields.get("expiry"),
        "nationality": fields.get("nationality"),
        "doc_type": doc_type,
        "mean_confidence": round(sum(scores) / len(scores), 4),
        "raw_lines": [l["text"] for l in normed],
        "mrz_used": mrz_status == "valid",
        "mrz": mrz_status,
        "mrz_confidence": mrz["confidence"] if mrz else 0.0,
    }


def _norm(text: str) -> str:
    text = text.upper().replace("：", ":")
    return re.sub(r"\s+", " ", text).strip()


def _clean_value(key: str, value: str) -> str:
    if key in ("dob", "expiry"):
        return _parse_date(value)
    if key == "doc_number":
        digits = re.sub(r"\D", "", value)
        return digits
    if key == "full_name":
        value = value.replace("-", " ").replace("/", " ")
        return re.sub(r"[^A-Z ]", "", value).strip()
    return re.sub(r"[^A-Z]", "", value)


def _parse_date(value: str) -> str:
    compact = re.sub(r"[^A-Z0-9]", "", value.upper())
    match = re.search(r"(\d{1,2})([A-Z]{3})(\d{4})", compact)
    if match and match.group(2) in MONTHS:
        return f"{int(match.group(3)):04d}-{MONTHS[match.group(2)]:02d}-{int(match.group(1)):02d}"
    match = re.search(r"(\d{4})(\d{2})(\d{2})", compact)
    if match:
        return f"{match.group(1)}-{match.group(2)}-{match.group(3)}"
    return ""


def _check_digit(field: str) -> str:
    weights = (7, 3, 1)
    total = 0
    for i, ch in enumerate(field):
        if ch.isdigit():
            value = int(ch)
        elif "A" <= ch <= "Z":
            value = ord(ch) - ord("A") + 10
        else:
            value = 0
        total += value * weights[i % 3]
    return str(total % 10)


def _mrz_date(yymmdd: str, kind: str) -> str:
    yy, mm, dd = int(yymmdd[0:2]), int(yymmdd[2:4]), int(yymmdd[4:6])
    if kind == "dob" and 2000 + yy > 2026:
        year = 1900 + yy
    else:
        year = 2000 + yy
    return f"{year:04d}-{mm:02d}-{dd:02d}"


def _read_mrz(lines: list):
    """None when no MRZ was read, valid False when its check digits fail. `<` is often read as `>`."""
    line1 = line2 = None
    score1 = score2 = 0.0
    for line in lines:
        compact = re.sub(r"[^A-Z0-9<>]", "", line["text"]).replace(">", "<")
        if compact.startswith("P<") and "<<" in compact:
            line1, score1 = compact, line["score"]
        if len(compact) >= 28 and compact[0].isdigit() and "DML" in compact:
            line2, score2 = (compact + "<" * 44)[:44], line["score"]
    if not line1 or not line2:
        return None
    number, num_cd = line2[0:9], line2[9]
    dob, dob_cd = line2[13:19], line2[19]
    expiry, exp_cd = line2[21:27], line2[27]
    personal, pers_cd = line2[28:42], line2[42]
    composite = line2[43]
    invalid = {"valid": False, "confidence": round((score1 + score2) / 2, 4)}
    if num_cd != _check_digit(number) or dob_cd != _check_digit(dob) or exp_cd != _check_digit(expiry):
        return invalid
    if pers_cd != _check_digit(personal):
        return invalid
    if composite != _check_digit(number + num_cd + dob + dob_cd + expiry + exp_cd + personal + pers_cd):
        return invalid
    name_field = line1[5:44]
    if "<<" in name_field:
        surname, given = name_field.split("<<", 1)
    else:
        surname, given = name_field, ""
    full = f"{given.replace('<', ' ')} {surname.replace('<', ' ')}"
    full = re.sub(r"\s+", " ", full).strip()
    return {
        "valid": True,
        "confidence": round((score1 + score2) / 2, 4),
        "fields": {
            "full_name": full,
            "doc_number": number.replace("<", ""),
            "dob": _mrz_date(dob, "dob"),
            "expiry": _mrz_date(expiry, "expiry"),
            "nationality": line2[10:13].replace("<", ""),
        },
    }
