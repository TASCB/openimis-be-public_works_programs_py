"""Subproject progress, completion and certificates (SRS FR 3.1.6, 3.1.22-3.1.27).

* Sector data sheets: each sector lists the fields of its subproject data sheet (`PwpSector.data_sheet_fields`); a
  subproject's `details` are checked against them when it is captured or edited. Fields marked `output` are the
  planned outputs that progress is reported against.
* Photos: a baseline photo before work starts (a muster roll cannot be submitted without one), progress photos at the
  checkpoints (every `photo_interval_days` over the first `photo_period_days` of the work) and completion photos.
* Progress updates: the data sheet brought up to date once a month, with person-days and amounts paid to date
  taken from the muster rolls and payrolls. They never change the approved data sheet.
* Completion report: the PAA reports the work ended (COMPLETED, signed off by the CMC, or NOT_COMPLETED, with the
  reason). It is reviewed on the PWP_COMPLETION_APPROVAL flow; approved, it closes the subproject.
* Certificates: TMU issues one certificate per completed subproject, numbered CSPW/<PAA code>/<year>/<0001>, prints
  it (each print counted) and may cancel it with a reason, after which a new one can be issued.
"""
import base64
import binascii
import datetime
import uuid
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db.models import Count, F, Max
from django.utils import timezone

from . import approvals
from .apps import PublicWorksProgramsConfig as Config
from .workflow_models import (PwpCertificate, PwpCmc, PwpCompletionReport, PwpDailyAttendance, PwpMuster,
                              PwpProgressUpdate, PwpSpd, PwpSpdPhoto, PwpStaffAttendance)

PROGRESS = "gql_pwp_progress_perms"
COMPLETION = "gql_pwp_completion_perms"
CERTIFICATE = "gql_pwp_certificate_perms"
REVIEW = "gql_work_attendance_search_perms"

ACTIONS = {
    "upload_photo": PROGRESS, "remove_photo": PROGRESS,
    "save_progress": PROGRESS, "submit_progress": PROGRESS,
    "save_completion": COMPLETION, "submit_completion": COMPLETION,
    "review_completion": REVIEW, "paa_completion": REVIEW, "tmu_completion": REVIEW,
    "issue_certificate": CERTIFICATE, "print_certificate": CERTIFICATE, "cancel_certificate": CERTIFICATE,
}

FIELD_TYPES = ("text", "number", "date")
PHOTO_TYPES = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}
CLOSED = (PwpCompletionReport.COMPLETED, PwpCompletionReport.NOT_COMPLETED)
OPEN_MUSTER = ("DRAFT", "RETURNED", "IN_REVIEW")


def execute(user, action, data):
    if action == "upload_photo":
        return upload_photo(user, data)
    if action == "remove_photo":
        return remove_photo(user, data)
    if action in ("save_progress", "submit_progress"):
        return save_progress(user, data, submit=action == "submit_progress")
    if action == "save_completion":
        return save_completion(user, data)
    if action == "submit_completion":
        return submit_completion(user, data)
    if action in ("review_completion", "paa_completion", "tmu_completion"):
        report = _report_for(user, data["id"], lock=True)
        report = approvals.decide(user, report, data.get("decision"), data.get("comment"))
        return {"id": str(report.pk), "status": report.status}
    if action == "issue_certificate":
        return issue_certificate(user, data)
    if action == "print_certificate":
        return print_certificate(user, data)
    if action == "cancel_certificate":
        return cancel_certificate(user, data)
    raise ValidationError("Unknown progress action.")


# --- helpers ---------------------------------------------------------------------------------------------------

def _today():
    from .workflow import today
    return today()


def _date(value, label="date"):
    if value in (None, ""):
        return None
    try:
        return datetime.date.fromisoformat(str(value))
    except (ValueError, TypeError):
        raise ValidationError(f"Enter a valid {label} (YYYY-MM-DD).")


def _spd_for(user, spd_id, lock=False):
    from .workflow import scoped
    query = PwpSpd.objects.select_related("programme", "location", "sector")
    if lock:
        query = query.select_for_update(of=("self",))
    return scoped(query, user).get(pk=spd_id)


def _report_for(user, report_id, lock=False):
    from .workflow import scoped
    query = PwpCompletionReport.objects.select_related("spd__programme", "spd__location")
    if lock:
        query = query.select_for_update(of=("self",))
    return scoped(query, user, "spd__location").get(pk=report_id)


def _district(location):
    seen = set()
    while location is not None and location.pk not in seen:
        if location.type == "D":
            return location
        seen.add(location.pk)
        location = location.parent
    return None


def _closed(spd):
    return spd.implementation_status in CLOSED


def implementation_status(spd):
    """What the subproject's work stands at, as pages show it: the stored status, or COMPLETION_SUBMITTED while a
    completion report is in review."""
    if not _closed(spd):
        report = PwpCompletionReport.objects.filter(spd=spd).first()
        if report and report.status == PwpCompletionReport.IN_REVIEW:
            return "COMPLETION_SUBMITTED"
    return spd.implementation_status


def require_open(spd):
    """No more muster rolls once the work is reported ended."""
    if _closed(spd):
        raise ValidationError("This subproject's work is closed by its completion report. No more muster rolls.")
    report = PwpCompletionReport.objects.filter(spd=spd, status=PwpCompletionReport.IN_REVIEW).exists()
    if report:
        raise ValidationError("This subproject's completion report is in review. No more muster rolls.")


def mark_started(spd):
    """A subproject's first muster roll starts its work (called by workflow when a muster roll is created)."""
    if spd.implementation_status == "NOT_STARTED":
        spd.implementation_status = "IN_PROGRESS"
        spd.save(update_fields=["implementation_status", "updated_at"])


# --- sector data sheets ------------------------------------------------------------------------------------------

def clean_data_sheet_fields(fields):
    """Check and normalise a sector's data sheet field list."""
    if fields in (None, ""):
        return []
    if not isinstance(fields, list) or len(fields) > 50:
        raise ValidationError("Give the data sheet as a list of at most 50 fields.")
    cleaned, keys = [], set()
    for field in fields:
        if not isinstance(field, dict):
            raise ValidationError("Each data sheet field needs a key, a label and a type.")
        label = str(field.get("label") or "").strip()
        key = str(field.get("key") or "").strip().lower().replace(" ", "_") or \
            "".join(ch if ch.isalnum() else "_" for ch in label.lower()).strip("_")
        kind = str(field.get("type") or "text").strip().lower()
        if not key or not label:
            raise ValidationError("Each data sheet field needs a key and a label.")
        if not key.replace("_", "").isalnum() or len(key) > 50 or len(label) > 100:
            raise ValidationError(f"Use letters, digits and _ for the key of {label}, and keep labels short.")
        if key in keys:
            raise ValidationError(f"The data sheet lists {key} twice.")
        if kind not in FIELD_TYPES:
            raise ValidationError(f"The type of {label} must be text, number or date.")
        output = bool(field.get("output"))
        if output and kind != "number":
            raise ValidationError(f"{label} is a planned output, so it must be a number.")
        keys.add(key)
        cleaned.append({"key": key, "label": label, "type": kind, "required": bool(field.get("required")),
                        "unit": str(field.get("unit") or "").strip()[:20], "output": output})
    return cleaned


def check_details(sector, details):
    """The subproject's data sheet (`details`) against its sector's fields: required ones filled, numbers and dates
    valid. Values of fields the sector does not list are kept as they are."""
    if not isinstance(details, dict):
        raise ValidationError("SPD details must be an object.")
    fields = getattr(sector, "data_sheet_fields", None) or []
    missing = []
    for field in fields:
        if not field.get("key"):
            continue
        value = details.get(field["key"])
        if value in (None, ""):
            if field.get("required"):
                missing.append(field["label"])
            continue
        if field["type"] == "number":
            try:
                number = Decimal(str(value))
                if not number.is_finite() or number < 0:
                    raise ValueError()
            except (ValueError, ArithmeticError):
                raise ValidationError(f"{field['label']} must be a number of at least 0.")
        elif field["type"] == "date":
            _date(value, field["label"])
    if missing:
        raise ValidationError(f"Fill in the {sector.name} data sheet: {', '.join(missing)}.")
    return details


def planned_outputs(spd):
    """[{"key", "label", "unit", "planned"}] for the sector's output fields, from the approved data sheet."""
    rows = []
    for field in (spd.sector.data_sheet_fields or []) if spd.sector_id else []:
        if field.get("output"):
            value = (spd.details or {}).get(field["key"])
            rows.append({"key": field["key"], "label": field["label"], "unit": field.get("unit", ""),
                         "planned": str(value) if value not in (None, "") else None})
    return rows


# --- photos ------------------------------------------------------------------------------------------------------

def _decode(content):
    text = str(content or "")
    if text.startswith("data:"):
        header, _, text = text.partition(",")
        mime = header[5:].split(";")[0]
    else:
        mime = None
    try:
        return base64.b64decode(text, validate=True), mime
    except (binascii.Error, ValueError):
        raise ValidationError("The photo could not be read. Upload a JPEG, PNG or WebP image.")


def _sniff(raw):
    if raw[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return None


def work_start(spd):
    """The first worked day: the earliest recorded attendance, or the subproject's start date."""
    first = PwpDailyAttendance.objects.filter(muster__spd=spd).order_by("work_date").values_list(
        "work_date", flat=True).first()
    return first or spd.start_date


def checkpoints(spd, photos=None):
    """The progress photo checkpoints: day 10, 20 ... of the work period, each with its due date and photo count."""
    interval, period = int(Config.photo_interval_days or 10), int(Config.photo_period_days or 60)
    start = work_start(spd)
    photos = photos if photos is not None else list(spd.photos.filter(is_deleted=False))
    today, rows = _today(), []
    for day in range(interval, period + 1, interval):
        due = start + datetime.timedelta(days=day - 1)
        if due > spd.end_date:
            break
        count = sum(1 for photo in photos if photo.kind == PwpSpdPhoto.PROGRESS and photo.checkpoint_day == day)
        rows.append({"day": day, "due": str(due), "photos": count,
                     "status": "DONE" if count else ("OVERDUE" if due < today and not _closed(spd) else "DUE")})
    return rows


def next_checkpoint(spd, taken_on):
    """The checkpoint a progress photo taken on this day counts for: the latest one due by then."""
    interval, period = int(Config.photo_interval_days or 10), int(Config.photo_period_days or 60)
    worked = (taken_on - work_start(spd)).days + 1
    if worked < interval:
        return None
    return min(period, (worked // interval) * interval)


def upload_photo(user, data):
    from .workflow import event
    spd = _spd_for(user, data["spd_id"], lock=True)
    if spd.status != "APPROVED":
        raise ValidationError("Photos are taken of approved subprojects.")
    kind = str(data.get("kind") or "").upper()
    if kind not in PwpSpdPhoto.KINDS:
        raise ValidationError("Choose a baseline, progress or completion photo.")
    if _closed(spd):
        raise ValidationError("This subproject is closed, so no more photos can be added.")
    taken_on = _date(data.get("taken_on"), "photo date") or _today()
    if taken_on > _today():
        raise ValidationError("The photo date cannot be in the future.")
    raw, declared = _decode(data.get("content"))
    mime = _sniff(raw)
    if mime is None or (declared and declared != mime and declared not in PHOTO_TYPES):
        raise ValidationError("Upload a JPEG, PNG or WebP image.")
    limit = int(Config.photo_max_bytes or 10485760)
    if not raw or len(raw) > limit:
        raise ValidationError(f"The photo must be under {limit // 1048576} MB.")
    checkpoint = None
    if kind == PwpSpdPhoto.PROGRESS:
        if data.get("checkpoint_day") not in (None, ""):
            checkpoint = int(data["checkpoint_day"])
            if checkpoint not in [row["day"] for row in checkpoints(spd)]:
                raise ValidationError("Choose one of the subproject's photo checkpoints.")
        else:
            checkpoint = next_checkpoint(spd, taken_on)
    elif kind == PwpSpdPhoto.COMPLETION and spd.implementation_status == "NOT_STARTED":
        raise ValidationError("Completion photos are taken once the work has started.")
    latitude, longitude = data.get("latitude"), data.get("longitude")
    if (latitude in (None, "")) != (longitude in (None, "")):
        raise ValidationError("Give both latitude and longitude, or neither.")
    if latitude not in (None, ""):
        try:
            latitude, longitude = Decimal(str(latitude)).quantize(Decimal("0.000001")), \
                Decimal(str(longitude)).quantize(Decimal("0.000001"))
        except ArithmeticError:
            raise ValidationError("Latitude and longitude must be numbers.")
        if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
            raise ValidationError("Latitude must be between -90 and 90 and longitude between -180 and 180.")
    else:
        latitude = longitude = None
    photo_id = uuid.uuid4()
    path = default_storage.save(f"pwp/spd/{spd.pk}/{photo_id}.{PHOTO_TYPES[mime]}", ContentFile(raw))
    photo = PwpSpdPhoto.objects.create(id=photo_id, created_by=user, spd=spd, kind=kind, checkpoint_day=checkpoint,
                                       taken_on=taken_on, latitude=latitude, longitude=longitude,
                                       caption=str(data.get("caption") or "").strip()[:500], file_path=path,
                                       mime_type=mime, size=len(raw))
    event(user, photo, "upload_photo", comment=f"{kind.title()} photo of {spd.name}"
                                               + (f", day {checkpoint}" if checkpoint else ""))
    return {"id": str(photo.pk), "checkpoint_day": checkpoint}


def remove_photo(user, data):
    from .workflow import event, scoped
    photo = scoped(PwpSpdPhoto.objects.select_for_update(of=("self",)).select_related("spd"), user,
                   "spd__location").get(pk=data["id"])
    if _closed(photo.spd):
        raise ValidationError("This subproject is closed, so its photos are kept as they are.")
    report = PwpCompletionReport.objects.filter(spd=photo.spd, status=PwpCompletionReport.IN_REVIEW).exists()
    if report and photo.kind == PwpSpdPhoto.COMPLETION:
        raise ValidationError("The completion report is in review with this photo.")
    if not photo.is_deleted:
        photo.is_deleted = True
        photo.save(update_fields=["is_deleted", "updated_at"])
        event(user, photo, "remove_photo", comment=str(data.get("comment") or "").strip())
    return {"id": str(photo.pk), "removed": True}


def require_baseline(muster):
    """A muster roll cannot be submitted before its subproject has a baseline photo (SRS FR 3.1.22)."""
    if Config.baseline_photo_required and not PwpSpdPhoto.objects.filter(
            spd_id=muster.spd_id, kind=PwpSpdPhoto.BASELINE, is_deleted=False).exists():
        raise ValidationError("Upload the subproject's baseline photo (on the Progress tab) before submitting its "
                              "muster roll.")


def photo_rows(photos):
    return [{"id": str(photo.pk), "kind": photo.kind, "checkpoint_day": photo.checkpoint_day,
             "taken_on": str(photo.taken_on), "caption": photo.caption, "mime_type": photo.mime_type,
             "size": photo.size, "latitude": str(photo.latitude) if photo.latitude is not None else None,
             "longitude": str(photo.longitude) if photo.longitude is not None else None,
             "url": f"/api/public_works_programs/photos/{photo.pk}/"} for photo in photos]


# --- progress updates --------------------------------------------------------------------------------------------

def to_date(spd, up_to=None):
    """Person-days recorded on the subproject's approved muster rolls and the amounts paid through payrolls, up to
    the end of the month `up_to` (year, month), or all."""
    musters = PwpMuster.objects.filter(spd=spd, status="APPROVED")
    if up_to:
        year, month = up_to
        musters = musters.filter(year__lt=year) | musters.filter(year=year, month__lte=month)
    days = PwpDailyAttendance.objects.filter(muster__in=musters, present=True).count()
    staff_days = PwpStaffAttendance.objects.filter(muster__in=musters, present=True).count()
    paid = Decimal(0)
    for row in PwpDailyAttendance.objects.filter(muster__in=musters.filter(payroll__isnull=False), present=True).values(
            "muster__daily_wage").annotate(days=Count("id")):
        paid += row["days"] * row["muster__daily_wage"]
    for row in PwpStaffAttendance.objects.filter(muster__in=musters.filter(payroll__isnull=False), present=True).values(
            "kind", "muster__cmc_daily_wage", "muster__lsp_daily_wage").annotate(days=Count("id")):
        rate = row["muster__cmc_daily_wage"] if row["kind"] == PwpStaffAttendance.CMC else row["muster__lsp_daily_wage"]
        paid += row["days"] * (rate or 0)
    # what was actually paid of it (FR 3.1.20, 3.1.23): each paid payroll's lines shared between the rolls they pay
    from . import reconciliation
    from .workflow_models import PwpPayrollBatch
    ids = set(musters.filter(payroll__isnull=False).values_list("pk", flat=True))
    actual = Decimal(0)
    for batch in PwpPayrollBatch.objects.filter(payroll__pwp_musters__in=list(ids)).distinct().select_related("payroll"):
        actual += sum((value[1] for muster_id, value in reconciliation.paid_by_muster(batch).items()
                       if muster_id in ids), Decimal(0))
    return {"person_days": days, "staff_days": staff_days, "amount_due": paid,
            "amount_paid": actual.quantize(Decimal("0.01"))}


def paid_payrolls(spd):
    """The fully paid payrolls this subproject's approved muster rolls were paid in, newest first."""
    from .workflow_models import PwpPayrollBatch
    return list(PwpPayrollBatch.objects.filter(
        paid_at__isnull=False, payroll__pwp_musters__spd=spd, payroll__pwp_musters__status="APPROVED").distinct()
        .order_by("-year", "-month"))


def updates_due(spds):
    """{subproject id: [batch]}: subprojects still at work whose muster rolls were paid in a fully paid payroll, and
    that have no submitted progress update for that payroll's month (SRS FR 3.1.23: the data sheet is brought up to
    date after each payment)."""
    from .workflow_models import PwpPayrollBatch
    open_spds = spds.filter(status="APPROVED").exclude(implementation_status__in=CLOSED)
    pairs = set(PwpMuster.objects.filter(spd__in=open_spds, status="APPROVED", payroll__pwp_batch__paid_at__isnull=False)
                .values_list("spd_id", "payroll__pwp_batch"))
    if not pairs:
        return {}
    batches = PwpPayrollBatch.objects.in_bulk({batch for _, batch in pairs})
    done = set(PwpProgressUpdate.objects.filter(spd_id__in={spd for spd, _ in pairs},
                                                status=PwpProgressUpdate.SUBMITTED).values_list("spd_id", "year", "month"))
    out = {}
    for spd_id, batch_id in pairs:
        batch = batches[batch_id]
        if (spd_id, batch.year, batch.month) not in done:
            out.setdefault(spd_id, []).append(batch)
    return out


def photos_overdue(spds):
    """Subprojects at work with a progress photo checkpoint past its due date and no photo (SRS FR 3.1.22)."""
    out = []
    for spd in spds.filter(status="APPROVED", implementation_status="IN_PROGRESS"):
        if any(row["status"] == "OVERDUE" for row in checkpoints(spd)):
            out.append(spd.pk)
    return out


def _outputs(spd, given):
    """Planned outputs with the actuals given ({key: actual} or [{key, actual}])."""
    if isinstance(given, list):
        given = {str(row.get("key")): row.get("actual") for row in given if isinstance(row, dict)}
    if not isinstance(given or {}, dict):
        raise ValidationError("Give the outputs achieved as a list.")
    rows = []
    for row in planned_outputs(spd):
        actual = (given or {}).get(row["key"])
        if actual not in (None, ""):
            try:
                value = Decimal(str(actual))
                if not value.is_finite() or value < 0:
                    raise ValueError()
            except (ValueError, ArithmeticError):
                raise ValidationError(f"The {row['label']} achieved must be a number of at least 0.")
            actual = str(value)
        else:
            actual = None
        rows.append(dict(row, actual=actual))
    return rows


def save_progress(user, data, submit=False):
    from .workflow import event
    spd = _spd_for(user, data["spd_id"], lock=True)
    if spd.status != "APPROVED" or spd.implementation_status == "NOT_STARTED":
        raise ValidationError("Report progress once the subproject's work has started.")
    if _closed(spd):
        raise ValidationError("This subproject is closed by its completion report.")
    year, month = int(data["year"]), int(data["month"])
    if not 1 <= month <= 12 or datetime.date(year, month, 1) > _today():
        raise ValidationError("Choose the current or a past month.")
    update = PwpProgressUpdate.objects.select_for_update().filter(spd=spd, year=year, month=month).first()
    created = update is None
    if created:
        update = PwpProgressUpdate(spd=spd, year=year, month=month, created_by=user, progress_percent=0)
    elif update.status != PwpProgressUpdate.DRAFT:
        raise ValidationError(f"The {year}-{month:02d} progress update is already submitted.")
    if "outputs" in data or created:
        update.outputs = _outputs(spd, data.get("outputs"))
    if "progress_percent" in data:
        try:
            percent = Decimal(str(data["progress_percent"]))
            if not 0 <= percent <= 100:
                raise ValueError()
        except (ValueError, ArithmeticError):
            raise ValidationError("Progress must be a percentage between 0 and 100.")
        latest = PwpProgressUpdate.objects.filter(spd=spd, status=PwpProgressUpdate.SUBMITTED).exclude(pk=update.pk)
        before = latest.filter(year__lt=year).aggregate(Max("progress_percent"))["progress_percent__max"]
        if before is not None and percent < before:
            raise ValidationError(f"Progress cannot fall below the {before}% reported in an earlier month.")
        update.progress_percent = percent
    if "remarks" in data:
        update.remarks = str(data.get("remarks") or "").strip()[:2000]
    totals = to_date(spd, (year, month))
    update.person_days_to_date = totals["person_days"]
    update.amount_due_to_date, update.amount_paid_to_date = totals["amount_due"], totals["amount_paid"]
    update.payroll_batch = next((batch for batch in paid_payrolls(spd)
                                 if (batch.year, batch.month) == (year, month)), None)
    if submit:
        update.status = PwpProgressUpdate.SUBMITTED
    update.save()
    event(user, update, "submit_progress" if submit else "save_progress", "" if created else PwpProgressUpdate.DRAFT,
          f"{year}-{month:02d}: {update.progress_percent}%")
    return {"id": str(update.pk), "status": update.status}


def progress_rows(spd):
    return [{"id": str(row.pk), "year": row.year, "month": row.month, "outputs": row.outputs,
             "progress_percent": str(row.progress_percent), "person_days_to_date": row.person_days_to_date,
             "amount_due_to_date": str(row.amount_due_to_date), "amount_paid_to_date": str(row.amount_paid_to_date),
             "remarks": row.remarks, "status": row.status, "updated_at": row.updated_at.isoformat(),
             "payroll": {"id": str(row.payroll_batch_id), "year": row.payroll_batch.year,
                         "month": row.payroll_batch.month} if row.payroll_batch_id else None}
            for row in spd.progress_updates.select_related("payroll_batch").order_by("-year", "-month")]


# --- completion ---------------------------------------------------------------------------------------------------

def save_completion(user, data):
    from .workflow import event
    spd = _spd_for(user, data["spd_id"], lock=True)
    if spd.status != "APPROVED" or spd.implementation_status != "IN_PROGRESS":
        raise ValidationError("Report completion of a subproject whose work is in progress.")
    report = PwpCompletionReport.objects.select_for_update().filter(spd=spd).first()
    created = report is None
    if created:
        report = PwpCompletionReport(spd=spd, created_by=user, completion_date=_today())
    elif report.status not in PwpCompletionReport.EDITABLE:
        raise ValidationError("The completion report is in review or approved and cannot be changed.")
    outcome = str(data.get("outcome") or report.outcome).upper()
    if outcome not in CLOSED:
        raise ValidationError("Choose COMPLETED or NOT_COMPLETED.")
    report.outcome = outcome
    if "completion_date" in data:
        report.completion_date = _date(data["completion_date"], "completion date")
    if report.completion_date is None or report.completion_date > _today():
        raise ValidationError("The completion date cannot be in the future.")
    if report.completion_date < spd.start_date:
        raise ValidationError("The completion date cannot be before the subproject starts.")
    if "outputs" in data or created:
        report.outputs = _outputs(spd, data.get("outputs"))
    for field in ("cmc_signoff_by", "not_completed_reason", "remarks"):
        if field in data:
            setattr(report, field, str(data.get(field) or "").strip()[:255 if field == "cmc_signoff_by" else 4000])
    if "cmc_signoff_on" in data:
        report.cmc_signoff_on = _date(data["cmc_signoff_on"], "sign-off date")
    totals = to_date(spd)
    report.total_person_days, report.total_paid = totals["person_days"], totals["amount_paid"]
    report.save()
    event(user, report, "save_completion", "" if created else report.status, outcome)
    return {"id": str(report.pk), "status": report.status}


def check_completion(report):
    """What must hold to send a completion report for review, and again when it is approved."""
    spd = report.spd
    if report.outcome == PwpCompletionReport.COMPLETED:
        if not report.cmc_signoff_by or not report.cmc_signoff_on:
            raise ValidationError("Record the committee's sign-off (who and when) for a completed subproject.")
        if report.cmc_signoff_on < report.completion_date:
            raise ValidationError("The committee signs off on or after the completion date.")
        if not PwpSpdPhoto.objects.filter(spd=spd, kind=PwpSpdPhoto.COMPLETION, is_deleted=False).exists():
            raise ValidationError("Upload at least one completion photo before reporting the subproject completed.")
        missing = [row["label"] for row in report.outputs if row.get("actual") in (None, "")]
        if missing:
            raise ValidationError(f"Give the outputs achieved: {', '.join(missing)}.")
    elif not report.not_completed_reason:
        raise ValidationError("Explain why the subproject was not completed.")
    still_open = PwpMuster.objects.filter(spd=spd, status__in=OPEN_MUSTER)
    if still_open.exists():
        months = ", ".join(f"{m.year}-{m.month:02d}" for m in still_open.order_by("year", "month")[:3])
        raise ValidationError(f"Submit and approve the subproject's open muster rolls first ({months}).")
    if PwpMuster.objects.filter(spd=spd, year__gt=report.completion_date.year).exists() or \
            PwpMuster.objects.filter(spd=spd, year=report.completion_date.year,
                                     month__gt=report.completion_date.month).exists():
        raise ValidationError("The subproject has muster rolls after the completion date.")


def submit_completion(user, data):
    from .workflow import event
    report = _report_for(user, data["id"], lock=True)
    if report.status not in PwpCompletionReport.EDITABLE:
        raise ValidationError("Only a draft or returned completion report can be sent for review.")
    check_completion(report)
    totals = to_date(report.spd)
    report.total_person_days, report.total_paid = totals["person_days"], totals["amount_paid"]
    previous = report.status
    approvals.start_review(user, report)
    report.save()
    event(user, report, "submit_completion", previous, data.get("comment", ""))
    return {"id": str(report.pk), "status": report.status}


def apply_completion(report):
    """The completion report is approved: the subproject's work is closed (called by approvals.sync)."""
    report = PwpCompletionReport.objects.select_related("spd").get(pk=report.pk)
    check_completion(report)
    spd = PwpSpd.objects.select_for_update().get(pk=report.spd_id)
    spd.implementation_status = report.outcome
    spd.completed_on = report.completion_date
    spd.save(update_fields=["implementation_status", "completed_on", "updated_at"])


def completion_row(report, user=None):
    if report is None:
        return None
    return {"id": str(report.pk), "outcome": report.outcome, "completion_date": str(report.completion_date),
            "outputs": report.outputs, "total_person_days": report.total_person_days,
            "total_paid": str(report.total_paid), "cmc_signoff_by": report.cmc_signoff_by,
            "cmc_signoff_on": str(report.cmc_signoff_on) if report.cmc_signoff_on else None,
            "not_completed_reason": report.not_completed_reason, "remarks": report.remarks, "status": report.status,
            "review": approvals.review(report, user) if user is not None else None}


# --- certificates -------------------------------------------------------------------------------------------------

def issue_certificate(user, data):
    from .workflow import event
    spd = _spd_for(user, data["spd_id"], lock=True)
    if spd.implementation_status != PwpCompletionReport.COMPLETED:
        raise ValidationError("A certificate is issued once the subproject's completion report is approved as "
                              "completed.")
    if spd.certificates.filter(is_cancelled=False).exists():
        raise ValidationError("This subproject already has a certificate. Cancel it to issue a new one.")
    paa = _district(spd.location)
    if paa is None:
        raise ValidationError("The subproject's PAA could not be found from its location.")
    issued_on = _date(data.get("issued_on"), "issue date") or _today()
    if issued_on > _today() or (spd.completed_on and issued_on < spd.completed_on):
        raise ValidationError("Issue the certificate on or after the completion date, and not in the future.")
    # numbers run per PAA and year; the PAA's certificates are locked so two issues never take the same number
    list(PwpCertificate.objects.select_for_update().filter(paa=paa, year=issued_on.year))
    sequence = (PwpCertificate.objects.filter(paa=paa, year=issued_on.year).aggregate(Max("sequence"))[
        "sequence__max"] or 0) + 1
    certificate = PwpCertificate.objects.create(
        created_by=user, spd=spd, paa=paa, year=issued_on.year, sequence=sequence, issued_on=issued_on,
        number=f"CSPW/{paa.code}/{issued_on.year}/{sequence:04d}")
    event(user, certificate, "issue_certificate", comment=f"{certificate.number} for {spd.name}")
    return {"id": str(certificate.pk), "number": certificate.number}


def print_certificate(user, data):
    from .workflow import event, scoped
    certificate = scoped(PwpCertificate.objects.select_for_update(of=("self",)).select_related("spd"), user,
                         "spd__location").get(pk=data["id"])
    if certificate.is_cancelled:
        raise ValidationError("This certificate is cancelled.")
    certificate.prints = F("prints") + 1
    certificate.save(update_fields=["prints", "updated_at"])
    certificate.refresh_from_db()
    event(user, certificate, "print_certificate", comment=f"Print {certificate.prints}")
    return dict(certificate_print(certificate), prints=certificate.prints)


def cancel_certificate(user, data):
    from .workflow import event, scoped
    certificate = scoped(PwpCertificate.objects.select_for_update(of=("self",)), user, "spd__location").get(
        pk=data["id"])
    reason = str(data.get("reason") or data.get("comment") or "").strip()
    if certificate.is_cancelled:
        raise ValidationError("This certificate is already cancelled.")
    if not reason:
        raise ValidationError("Give the reason for cancelling the certificate.")
    certificate.is_cancelled, certificate.cancelled_reason = True, reason[:2000]
    certificate.cancelled_by, certificate.cancelled_at = user, timezone.now()
    certificate.save()
    event(user, certificate, "cancel_certificate", comment=reason)
    return {"id": str(certificate.pk), "is_cancelled": True}


def certificate_row(certificate):
    return {"id": str(certificate.pk), "number": certificate.number, "issued_on": str(certificate.issued_on),
            "prints": certificate.prints, "is_cancelled": certificate.is_cancelled,
            "cancelled_reason": certificate.cancelled_reason,
            "cancelled_at": certificate.cancelled_at.isoformat() if certificate.cancelled_at else None}


def certificate_print(certificate):
    """Everything the printed certificate shows (RPT-11)."""
    from .workflow import lineage
    spd = PwpSpd.objects.select_related("programme", "location", "sector").get(pk=certificate.spd_id)
    report = PwpCompletionReport.objects.filter(spd=spd).first()
    cmc = PwpCmc.objects.filter(spd=spd).first()
    chair = cmc.members.filter(is_active=True, position="CHAIR").select_related("individual").first() if cmc else None
    places = {location.type: location.name for location in lineage(spd.location)}
    return {"number": certificate.number, "issued_on": str(certificate.issued_on),
            "programme": spd.programme.name, "subproject": spd.name, "sector": spd.sector.name if spd.sector_id else "",
            "region": places.get("R", ""), "paa": places.get("D", ""), "ward": places.get("W", ""),
            "village": places.get("V", ""), "start_date": str(spd.start_date),
            "completion_date": str(spd.completed_on) if spd.completed_on else None, "budget": str(spd.budget),
            "outputs": report.outputs if report else [],
            "total_person_days": report.total_person_days if report else 0,
            "total_paid": str(report.total_paid) if report else "0",
            "cmc": cmc.name if cmc else "",
            "cmc_chair": f"{chair.individual.first_name} {chair.individual.last_name}" if chair else "",
            "cmc_signoff_by": report.cmc_signoff_by if report else "",
            "is_cancelled": certificate.is_cancelled}


def spd_progress(spd, user):
    """The progress tab of a subproject page."""
    photos = list(spd.photos.filter(is_deleted=False).order_by("taken_on", "created_at"))
    report = PwpCompletionReport.objects.filter(spd=spd).first()
    certificates = list(spd.certificates.order_by("-created_at"))
    totals = to_date(spd)
    return {"implementation_status": implementation_status(spd),
            "completed_on": str(spd.completed_on) if spd.completed_on else None,
            "work_start": str(work_start(spd)), "photos": photo_rows(photos), "checkpoints": checkpoints(spd, photos),
            "has_baseline": any(photo.kind == PwpSpdPhoto.BASELINE for photo in photos),
            "planned_outputs": planned_outputs(spd), "progress": progress_rows(spd),
            "to_date": {"person_days": totals["person_days"], "staff_days": totals["staff_days"],
                        "amount_due": str(totals["amount_due"]), "amount_paid": str(totals["amount_paid"])},
            "updates_due": [{"payroll_id": str(batch.pk), "year": batch.year, "month": batch.month,
                             "paid_at": batch.paid_at.isoformat()}
                            for batch in updates_due(type(spd).objects.filter(pk=spd.pk)).get(spd.pk, [])],
            "completion": completion_row(report, user),
            "certificate": next((certificate_row(c) for c in certificates if not c.is_cancelled), None),
            "cancelled_certificates": [certificate_row(c) for c in certificates if c.is_cancelled],
            "photo_interval_days": int(Config.photo_interval_days or 10),
            "photo_period_days": int(Config.photo_period_days or 60),
            "photo_max_bytes": int(Config.photo_max_bytes or 10485760)}


__all__ = ["ACTIONS", "execute", "apply_completion", "check_details", "clean_data_sheet_fields", "mark_started",
           "require_open",
           "require_baseline", "spd_progress", "implementation_status", "certificate_print"]
