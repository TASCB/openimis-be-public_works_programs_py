"""A project's implementation and disbursement record, kept in `Project.json_ext["implementation"]`.

social_protection's Project has no columns for these and its create/update mutations do not take `json_ext`, so they
are written here. Other keys of `json_ext` are left as they are.
"""
import datetime
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError

JSON_KEY = "implementation"

DATE_FIELDS = (
    "implementation_start_date",
    "date_reviewed_by_set",
    "disbursement_date_received",
    "completion_date",
    "inauguration_date",
)
DISBURSEMENT_TYPES = ("FULL", "FIRST", "SECOND")
FIELDS = DATE_FIELDS + ("disbursement_type", "disbursement_amount")


def _date(value, field):
    if value in (None, ""):
        return None
    if isinstance(value, datetime.date):
        return value
    try:
        return datetime.date.fromisoformat(str(value))
    except ValueError:
        raise ValidationError(f"{field} must be a date (YYYY-MM-DD).")


def clean(data):
    """The record to store: every field present (None when empty), dates as ISO strings, the amount as a string so
    no precision is lost in JSON. Raises ValidationError when a value is not valid."""
    unknown = set(data) - set(FIELDS)
    if unknown:
        raise ValidationError(f"Unknown implementation fields: {', '.join(sorted(unknown))}.")

    dates = {field: _date(data.get(field), field) for field in DATE_FIELDS}

    kind = data.get("disbursement_type") or None
    if kind is not None:
        kind = str(kind).upper()
        if kind not in DISBURSEMENT_TYPES:
            raise ValidationError("disbursement_type must be FULL, FIRST or SECOND.")

    amount = data.get("disbursement_amount")
    if amount in (None, ""):
        amount = None
    else:
        try:
            amount = Decimal(str(amount))
        except InvalidOperation:
            raise ValidationError("disbursement_amount must be a number.")
        if not amount.is_finite() or amount < 0:
            raise ValidationError("disbursement_amount must be a number of at least 0.")
        amount = amount.quantize(Decimal("0.01"))

    start, completion, inauguration = (dates["implementation_start_date"], dates["completion_date"],
                                       dates["inauguration_date"])
    if start and completion and completion < start:
        raise ValidationError("The completion date cannot be before the implementation start date.")
    if completion and inauguration and inauguration < completion:
        raise ValidationError("The inauguration date cannot be before the completion date.")

    record = {field: value.isoformat() if value else None for field, value in dates.items()}
    record["disbursement_type"] = kind
    record["disbursement_amount"] = str(amount) if amount is not None else None
    return record


def save(project, data, user):
    """Store the cleaned record on the project, keeping the rest of its json_ext. Saving through HistoryModel records
    who changed it and keeps the previous version in the project's history."""
    record = clean(data)
    json_ext = dict(project.json_ext or {})
    json_ext[JSON_KEY] = record
    project.json_ext = json_ext
    project.save(user=user)
    return record
