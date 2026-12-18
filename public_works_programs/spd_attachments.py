"""Supporting documents of a subproject data sheet (SPDS step 6). The file arrives as base64 through `executePwp`, is
checked by its content (not its name) and saved to the default storage like subproject photos; its record is kept in
`PwpSpd.json_ext["attachments"]` (removing one marks it removed and keeps the record), and `views.spd_attachment`
serves it to users who may see the subproject.

Documents are added and removed while the subproject is not yet approved: an approved data sheet cannot change.
"""
import base64
import binascii
import io
import uuid
import zipfile

from django.utils import timezone

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage

from .workflow_models import PwpSpd

# attachments belong to the data sheet: whoever may capture or edit one may attach files to it
SHEET = ("gql_pwp_spd_capture_perms", "gql_pwp_spd_update_perms")
ACTIONS = {"upload_spd_attachment": SHEET, "remove_spd_attachment": SHEET}

PDF, DOC, DOCX = "application/pdf", "application/msword", \
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
JPEG, PNG = "image/jpeg", "image/png"
DOCUMENTS = (PDF, DOC, DOCX)
EXTENSIONS = {PDF: "pdf", DOC: "doc", DOCX: "docx", JPEG: "jpg", PNG: "png"}

# key, label, what goes in it, the file types it takes
CATEGORIES = (
    ("community_approval", "Community approval records", "Meeting minutes, resolutions or consent records", DOCUMENTS),
    ("beneficiary_lists", "Beneficiary and committee lists", "Beneficiary registers and CMC membership lists", DOCUMENTS),
    ("technical_costing", "Technical and costing documents", "Drawings, bills of quantities and cost estimates",
     DOCUMENTS),
    ("approval_letters", "Approval and endorsement letters", "Relevant ward, village, PAA or sector approvals",
     DOCUMENTS),
    ("site_photographs", "Site photographs", "Current site conditions and other visual evidence", (JPEG, PNG)),
    ("safeguards_land", "Safeguard and land records", "Land consent and environmental or social safeguards",
     DOCUMENTS),
)
TYPES = {key: types for key, _, _, types in CATEGORIES}
MAX_BYTES = 5 * 1024 * 1024
MAX_PER_CATEGORY = 10


def sniff(raw):
    """The file's type from its first bytes: PDF, Word 97-2003 (an OLE file), Word (a zip holding word/), JPEG, PNG."""
    if raw[:5] == b"%PDF-":
        return PDF
    if raw[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return DOC
    if raw[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                if "word/document.xml" in archive.namelist():
                    return DOCX
        except zipfile.BadZipFile:
            return None
        return None
    if raw[:3] == b"\xff\xd8\xff":
        return JPEG
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return PNG
    return None


def _decode(content):
    text = str(content or "")
    if text.startswith("data:"):
        text = text.partition(",")[2]
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        raise ValidationError("The file could not be read. Choose it again.")


def _spd_for(user, spd_id):
    from .workflow import scoped
    spd = scoped(PwpSpd.objects.select_for_update(of=("self",)), user).get(pk=spd_id)
    if spd.status == "APPROVED":
        raise ValidationError("The subproject is approved, so its data sheet and documents can no longer change.")
    return spd


def records(spd):
    """Every document record of the subproject, removed ones included."""
    return list((spd.json_ext or {}).get("attachments") or [])


def find(spd, attachment_id):
    """The subproject's document with this id, unless removed."""
    return next((row for row in records(spd) if row["id"] == str(attachment_id) and not row.get("removed")), None)


def _save(spd, rows):
    spd.json_ext = {**(spd.json_ext or {}), "attachments": rows}
    spd.save(update_fields=["json_ext", "updated_at"])


def type_names(types):
    return ", ".join(EXTENSIONS[mime].upper() if mime != JPEG else "JPG, JPEG" for mime in types)


def upload(user, data):
    from .workflow import event
    spd = _spd_for(user, data["spd_id"])
    category = str(data.get("category") or "")
    if category not in TYPES:
        raise ValidationError("Choose the kind of document.")
    raw = _decode(data.get("content"))
    if not raw:
        raise ValidationError("The file is empty.")
    if len(raw) > MAX_BYTES:
        raise ValidationError(f"Each file must be {MAX_BYTES // 1048576} MB or smaller.")
    mime = sniff(raw)
    if mime not in TYPES[category]:
        raise ValidationError(f"This kind of document takes {type_names(TYPES[category])} files.")
    rows = records(spd)
    if sum(1 for row in rows if row["category"] == category and not row.get("removed")) >= MAX_PER_CATEGORY:
        raise ValidationError(f"Attach at most {MAX_PER_CATEGORY} files of one kind.")
    name = str(data.get("file_name") or "").replace("\\", "/").rsplit("/", 1)[-1].strip()[:255] \
        or f"document.{EXTENSIONS[mime]}"
    attachment_id = str(uuid.uuid4())
    path = default_storage.save(f"pwp/spd/{spd.pk}/attachments/{attachment_id}.{EXTENSIONS[mime]}", ContentFile(raw))
    rows.append({"id": attachment_id, "category": category, "file_name": name, "file_path": path, "mime_type": mime,
                 "size": len(raw), "created_at": timezone.now().isoformat(), "created_by": str(user.pk)})
    _save(spd, rows)
    event(user, spd, "upload_spd_attachment", spd.status, f"{name} added to {spd.name}")
    return {"id": attachment_id}


def remove(user, data):
    from .workflow import event
    spd = _spd_for(user, data["spd_id"])
    row = find(spd, data["id"])
    if row is None:
        raise ValidationError("This document is no longer attached.")
    rows = [{**item, "removed": True, "removed_by": str(user.pk), "removed_at": timezone.now().isoformat()}
            if item["id"] == row["id"] else item for item in records(spd)]
    _save(spd, rows)
    event(user, spd, "remove_spd_attachment", spd.status, f"{row['file_name']} removed from {spd.name}")
    return {"id": row["id"], "removed": True}


def execute(user, action, data):
    return upload(user, data) if action == "upload_spd_attachment" else remove(user, data)


def listing(spd):
    """The categories with their documents, for the data sheet."""
    files = {}
    for row in records(spd):
        if not row.get("removed"):
            files.setdefault(row["category"], []).append({
                **{key: row[key] for key in ("id", "file_name", "mime_type", "size", "created_at")},
                "url": f"/api/public_works_programs/spds/{spd.pk}/attachments/{row['id']}/"})
    return [{"key": key, "files": files.get(key, [])} for key, *_ in CATEGORIES]
