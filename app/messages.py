"""What the applicant reads on the status page, for every outcome."""

from app.settings import ADULT_AGE, BANK_NAME


def first_name(full_name: str) -> str:
    return (full_name or "").strip().split(" ")[0].title() or "there"


def welcome(full_name: str, account_number: str) -> str:
    return (
        f"Welcome to {BANK_NAME}, {first_name(full_name)}. Your account is open. "
        f"Your account number is {account_number}."
    )


def automatic(status: str, failed: list, full_name: str, account_number: str = "", expiry: str = "") -> str:
    if status == "approved":
        return welcome(full_name, account_number)
    if status == "rejected":
        if "document_not_expired" in failed:
            when = f" on {expiry}" if expiry else ""
            return f"Your document expired{when}. Apply again with a valid passport or identity card."
        if "adult" in failed:
            return f"You need to be {ADULT_AGE} or older to open an account."
        if "mrz_valid" in failed:
            return (
                "We could not validate your passport. Apply again with a clear photo of the photo page, "
                "or visit a branch."
            )
        return "We are unable to open your account online. Please visit a branch."
    return (
        "Thank you. We need to check a few details before we open your account. "
        "Our team will review your application. Use your reference to check progress."
    )


def reviewer(action: str, note: str, full_name: str, account_number: str = "") -> str:
    note = (note or "").strip()
    if action == "approve":
        return welcome(full_name, account_number)
    if action == "reject":
        return f"We are unable to open your account. {note}".strip()
    request = (note or "Please upload a clearer document and selfie").rstrip(".")
    return f"We need more information. {request}."


def received_update() -> str:
    return "Thank you. We received your update and our team is reviewing it."
