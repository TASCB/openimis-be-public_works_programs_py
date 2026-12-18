"""CS-PW reports (SRS RPT-01 to RPT-11, FR 3.1.3, 3.1.15 and 3.1.16).

Every report is one function taking the user and the filters and returning the same shape, so the Reports page, the
Excel export and the printouts all read it the same way:

    {"code", "title", "srs", "columns": [{"key", "label", "type"}], "rows": [...], "totals": {key: value},
     "summary": {"title", "columns", "rows"} or None, "truncated": bool}

`type` is text, number, money, date or status. Filters (all optional unless a report says so): programme_id,
location_id (any level: rows at or below it), sector_id, year and month, outcome.
Rows are limited to the user's area like every PWP page.
"""
import datetime
from collections import OrderedDict, defaultdict
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import Count, Q

from .workflow import scoped, under
from .workflow_models import (PwpCertificate, PwpCmc, PwpDailyAttendance, PwpLspAssignment, PwpMuster,
                              PwpParticipant, PwpPayrollBatch, PwpSpd, PwpStaffAttendance)

ROW_LIMIT = 10000


def col(key, label, kind="text"):
    return {"key": key, "label": label, "type": kind}


PLACE_COLUMNS = [col("region", "Region"), col("paa", "PAA"), col("ward", "Ward"), col("village", "Village")]


class Places:
    """Region, PAA, ward and village names of locations, looked up once each."""

    def __init__(self):
        self.cache = {}

    def of(self, location):
        if location is None:
            return {"region": "", "paa": "", "ward": "", "village": ""}
        if location.pk not in self.cache:
            names, seen, node = {}, set(), location
            while node is not None and node.pk not in seen:
                seen.add(node.pk)
                names[node.type] = node.name
                node = node.parent
            self.cache[location.pk] = {"region": names.get("R", ""), "paa": names.get("D", ""),
                                       "ward": names.get("W", ""), "village": names.get("V", "")}
        return self.cache[location.pk]


def gender(json_ext):
    value = str((json_ext or {}).get("gender") or (json_ext or {}).get("sex") or "").strip().upper()
    if value in ("M", "MALE", "1", "ME", "MWANAUME"):
        return "M"
    if value in ("F", "FEMALE", "2", "KE", "MWANAMKE"):
        return "F"
    return ""


def age_on(dob, day):
    if not dob:
        return None
    return day.year - dob.year - ((day.month, day.day) < (dob.month, dob.day))


def _period(filters, required=True):
    year, month = filters.get("year"), filters.get("month")
    if year in (None, "") or month in (None, ""):
        if required:
            raise ValidationError("Choose the month of the report.")
        return None, None
    year, month = int(year), int(month)
    if not 1 <= month <= 12 or not 2000 <= year <= 2100:
        raise ValidationError("Choose a valid month.")
    return year, month


def _spds(user, filters):
    spds = scoped(PwpSpd.objects.filter(programme__is_active=True), user)
    if filters.get("programme_id"):
        spds = spds.filter(programme_id=filters["programme_id"])
    if filters.get("sector_id"):
        spds = spds.filter(sector_id=filters["sector_id"])
    if filters.get("location_id"):
        spds = spds.filter(under([int(filters["location_id"])]))
    return spds


def _musters(user, filters, year, month):
    musters = PwpMuster.objects.filter(spd__in=_spds(user, filters))
    if year:
        musters = musters.filter(year=year, month=month)
    return musters


def _cap(rows):
    return rows[:ROW_LIMIT], len(rows) > ROW_LIMIT


def _sum(rows, *keys):
    return {key: sum((Decimal(str(row.get(key) or 0)) for row in rows), Decimal(0)) for key in keys}


def _money(totals):
    return {key: (str(value) if isinstance(value, Decimal) and value != value.to_integral() else
                  (int(value) if isinstance(value, Decimal) else value)) for key, value in totals.items()}


def recipients(household_ids):
    """{household id: the member paid for it}: the primary recipient, else the head (as the payroll pays)."""
    from individual.models import GroupIndividual
    chosen = {}
    for member in GroupIndividual.objects.filter(group_id__in=list(household_ids), is_deleted=False,
                                                 individual__is_deleted=False).select_related("individual").order_by(
            "group_id"):
        current = chosen.get(member.group_id)
        rank = 0 if member.recipient_type == "PRIMARY" else 1 if member.role == "HEAD" else 2
        if current is None or rank < current[0]:
            chosen[member.group_id] = (rank, member.individual)
    return {group_id: person for group_id, (rank, person) in chosen.items() if rank < 2}


def _name(person):
    return f"{person.first_name} {person.last_name}" if person else ""


# --- RPT-01 / FR 3.1.3 ---------------------------------------------------------------------------------------------

def enrolled(user, filters):
    """Everyone enrolled to work: participants on approved lists (with how their household was targeted), and the
    approved committees' members and the LSPs assigned. Filter on a village for the FR 3.1.3 village list."""
    places, today = Places(), datetime.date.today()
    spds = _spds(user, filters).filter(status="APPROVED")
    rows = []
    participants = PwpParticipant.objects.filter(participant_list__spd__in=spds, participant_list__status="APPROVED",
                                                 exited_on__isnull=True).select_related(
        "individual", "enrollment__household__location__parent__parent__parent", "enrollment__beneficiary",
        "participant_list__spd")
    for participant in participants.order_by("enrollment__household__code", "individual__last_name"):
        household = participant.enrollment.household
        source = participant.enrollment.targeting or (participant.enrollment.beneficiary.json_ext or {}).get(
            "targeting_source") or "PCT_TARGETED"
        person = participant.individual
        rows.append(dict(places.of(household.location), subproject=participant.participant_list.spd.name,
                         role="BENEFICIARY", name=_name(person), sex=gender(person.json_ext),
                         age=age_on(person.dob, today), household=household.code, targeting=source))
    for cmc in PwpCmc.objects.filter(spd__in=spds, status="APPROVED").select_related(
            "spd__location__parent__parent__parent"):
        for member in cmc.members.filter(is_active=True).select_related("individual"):
            person = member.individual
            rows.append(dict(places.of(cmc.spd.location), subproject=cmc.spd.name, role=f"CMC_{member.position}",
                             name=_name(person), sex=gender(person.json_ext), age=age_on(person.dob, today),
                             household="", targeting=""))
    for assignment in PwpLspAssignment.objects.filter(spd__in=spds, lsp__is_active=True).filter(
            Q(end_date__isnull=True) | Q(end_date__gte=today)).select_related(
            "lsp__individual", "spd__location__parent__parent__parent"):
        person = assignment.lsp.individual
        rows.append(dict(places.of(assignment.spd.location), subproject=assignment.spd.name, role="LSP",
                         name=_name(person), sex=gender(person.json_ext), age=age_on(person.dob, today),
                         household="", targeting=""))
    rows.sort(key=lambda row: (row["region"], row["paa"], row["ward"], row["village"], row["subproject"],
                               row["role"] != "BENEFICIARY", row["household"], row["name"]))
    counts = defaultdict(lambda: {"total": 0, "M": 0, "F": 0})
    for row in rows:
        key = ("BENEFICIARY", row["targeting"]) if row["role"] == "BENEFICIARY" else (
            "CMC" if row["role"].startswith("CMC") else "LSP", "")
        counts[key]["total"] += 1
        if row["sex"]:
            counts[key][row["sex"]] += 1
    rows, truncated = _cap(rows)
    return {
        "columns": PLACE_COLUMNS + [col("subproject", "Subproject"), col("role", "Role", "status"),
                                    col("name", "Name"), col("sex", "Sex"), col("age", "Age", "number"),
                                    col("household", "Household"), col("targeting", "Targeting", "status")],
        "rows": rows, "truncated": truncated,
        "totals": {"people": sum(c["total"] for c in counts.values())},
        "summary": {"title": "By role and targeting",
                    "columns": [col("role", "Role", "status"), col("targeting", "Targeting", "status"),
                                col("male", "Male", "number"), col("female", "Female", "number"),
                                col("total", "Total", "number")],
                    "rows": [{"role": role, "targeting": source, "male": c["M"], "female": c["F"], "total": c["total"]}
                             for (role, source), c in sorted(counts.items())]},
    }


# --- RPT-02 --------------------------------------------------------------------------------------------------------

def subprojects_by_sector(user, filters):
    places = Places()
    spds = _spds(user, filters).select_related("sector", "location__parent__parent__parent").annotate(
        participant_count=Count("participant_list__participants", filter=Q(
            participant_list__participants__exited_on__isnull=True), distinct=True))
    rows, by_sector = [], OrderedDict()
    for spd in spds.order_by("sector__name", "name"):
        rows.append(dict(places.of(spd.location), sector=spd.sector.name, subproject=spd.name,
                         start_date=str(spd.start_date), end_date=str(spd.end_date), budget=str(spd.budget),
                         status=spd.status, implementation=spd.implementation_status,
                         participants=spd.participant_count))
        entry = by_sector.setdefault(spd.sector.name, {"sector": spd.sector.name, "subprojects": 0, "approved": 0,
                                                       "budget": Decimal(0)})
        entry["subprojects"] += 1
        entry["approved"] += spd.status == "APPROVED"
        entry["budget"] += spd.budget
    rows, truncated = _cap(rows)
    return {
        "columns": [col("sector", "Sector"), col("subproject", "Subproject")] + PLACE_COLUMNS + [
            col("start_date", "Start", "date"), col("end_date", "End", "date"), col("budget", "Budget", "money"),
            col("status", "Status", "status"), col("implementation", "Work", "status"),
            col("participants", "Participants", "number")],
        "rows": rows, "truncated": truncated,
        "totals": _money(dict(subprojects=len(rows), **_sum(rows, "budget", "participants"))),
        "summary": {"title": "By sector",
                    "columns": [col("sector", "Sector"), col("subprojects", "Subprojects", "number"),
                                col("approved", "Approved", "number"), col("budget", "Budget", "money")],
                    "rows": [dict(entry, budget=str(entry["budget"])) for entry in by_sector.values()]},
    }


# --- RPT-03 / RPT-04 -----------------------------------------------------------------------------------------------

MUSTER_STATES = ("DRAFT", "IN_REVIEW", "RETURNED", "APPROVED")


def muster_summary(user, filters):
    """Muster rolls of a month by PAA: how many at each status, paid, and running subprojects with no roll yet."""
    year, month = _period(filters)
    places = Places()
    first = datetime.date(year, month, 1)
    last = (first + datetime.timedelta(days=32)).replace(day=1) - datetime.timedelta(days=1)
    rows = OrderedDict()

    def entry(location):
        place = places.of(location)
        key = (place["region"], place["paa"])
        return rows.setdefault(key, dict(region=place["region"], paa=place["paa"], total=0, no_roll=0, paid=0,
                                         present_days=0, **{state.lower(): 0 for state in MUSTER_STATES}))

    musters = _musters(user, filters, year, month).select_related("spd__location__parent__parent__parent").annotate(
        present=Count("attendance", filter=Q(attendance__present=True)))
    with_roll = set()
    for muster in musters:
        row = entry(muster.spd.location)
        row["total"] += 1
        row[muster.status.lower()] = row.get(muster.status.lower(), 0) + 1
        row["paid"] += muster.payroll_id is not None
        row["present_days"] += muster.present
        with_roll.add(muster.spd_id)
    running = _spds(user, filters).filter(status="APPROVED", participant_list__status="APPROVED",
                                          start_date__lte=last, end_date__gte=first).exclude(
        implementation_status__in=("COMPLETED", "NOT_COMPLETED")).exclude(pk__in=with_roll).select_related(
        "location__parent__parent__parent")
    for spd in running:
        entry(spd.location)["no_roll"] += 1
    result = sorted(rows.values(), key=lambda row: (row["region"], row["paa"]))
    return {
        "columns": [col("region", "Region"), col("paa", "PAA"), col("total", "Muster rolls", "number"),
                    col("draft", "Recording", "number"), col("in_review", "In review", "number"),
                    col("returned", "Returned", "number"), col("approved", "Approved", "number"),
                    col("paid", "In payroll", "number"), col("no_roll", "Running without a roll", "number"),
                    col("present_days", "Present days", "number")],
        "rows": result, "truncated": False,
        "totals": _money(_sum(result, "total", "draft", "in_review", "returned", "approved", "paid", "no_roll",
                              "present_days")),
        "summary": None,
    }


def muster_detail(user, filters):
    """Every muster roll of a month, for a PAA (filter on it): where it stands and what it records."""
    year, month = _period(filters)
    places = Places()
    musters = _musters(user, filters, year, month).select_related(
        "spd__location__parent__parent__parent", "created_by").annotate(
        present=Count("attendance", filter=Q(attendance__present=True), distinct=True),
        completed=Count("days", filter=Q(days__status="COMPLETED"), distinct=True),
        staff_days=Count("staff_attendance", filter=Q(staff_attendance__present=True), distinct=True))
    rows = []
    for muster in musters:
        rows.append(dict(places.of(muster.spd.location), subproject=muster.spd.name, status=muster.status,
                         days=f"{muster.completed}/{muster.maximum_days}", present_days=muster.present,
                         staff_days=muster.staff_days, daily_wage=str(muster.daily_wage),
                         amount=str(muster.present * muster.daily_wage),
                         payroll="IN_PAYROLL" if muster.payroll_id else (
                             "AWAITING_PAYROLL" if muster.status == "APPROVED" else ""),
                         updated=muster.updated_at.date().isoformat()))
    rows.sort(key=lambda row: (row["region"], row["paa"], row["ward"], row["village"], row["subproject"]))
    rows, truncated = _cap(rows)
    return {
        "columns": PLACE_COLUMNS + [col("subproject", "Subproject"), col("status", "Status", "status"),
                                    col("days", "Days completed"), col("present_days", "Present days", "number"),
                                    col("staff_days", "CMC/LSP days", "number"),
                                    col("daily_wage", "Daily wage", "money"), col("amount", "Beneficiary amount", "money"),
                                    col("payroll", "Payroll", "status"), col("updated", "Last change", "date")],
        "rows": rows, "truncated": truncated,
        "totals": _money(dict(muster_rolls=len(rows), **_sum(rows, "present_days", "staff_days", "amount"))),
        "summary": None,
    }


# --- RPT-05 --------------------------------------------------------------------------------------------------------

def progress_report(user, filters):
    """Each subproject at work or finished: its latest progress, outputs, photos and checkpoints."""
    from . import progress
    places = Places()
    spds = _spds(user, filters).filter(status="APPROVED").exclude(implementation_status="NOT_STARTED").select_related(
        "sector", "location__parent__parent__parent")
    if filters.get("spd_id"):
        spds = spds.filter(pk=filters["spd_id"])
    rows = []
    for spd in spds.order_by("sector__name", "name")[:ROW_LIMIT + 1]:
        photos = list(spd.photos.filter(is_deleted=False))
        latest = spd.progress_updates.filter(status="SUBMITTED").order_by("-year", "-month").first()
        checkpoints = progress.checkpoints(spd, photos)
        totals = progress.to_date(spd)
        outputs = latest.outputs if latest else progress.planned_outputs(spd)
        rows.append(dict(places.of(spd.location), sector=spd.sector.name, subproject=spd.name,
                         implementation=progress.implementation_status(spd),
                         period=f"{latest.year}-{latest.month:02d}" if latest else "",
                         progress=str(latest.progress_percent) if latest else "",
                         outputs="; ".join(f"{o['label']}: {o.get('actual') or '—'}/{o.get('planned') or '—'} {o.get('unit', '')}".strip()
                                           for o in outputs),
                         person_days=totals["person_days"], paid=str(totals["amount_paid"]), photos=len(photos),
                         baseline="YES" if any(p.kind == "BASELINE" for p in photos) else "NO",
                         checkpoints=f"{sum(1 for c in checkpoints if c['status'] == 'DONE')}/{len(checkpoints)}",
                         overdue=sum(1 for c in checkpoints if c["status"] == "OVERDUE")))
    rows, truncated = _cap(rows)
    return {
        "columns": [col("sector", "Sector"), col("subproject", "Subproject")] + PLACE_COLUMNS + [
            col("implementation", "Work", "status"), col("period", "Latest update"), col("progress", "Progress %", "number"),
            col("outputs", "Outputs (achieved/planned)"), col("person_days", "Person-days", "number"),
            col("paid", "Paid", "money"), col("photos", "Photos", "number"), col("baseline", "Baseline photo", "status"),
            col("checkpoints", "Checkpoints taken"), col("overdue", "Overdue checkpoints", "number")],
        "rows": rows, "truncated": truncated,
        "totals": _money(dict(subprojects=len(rows), **_sum(rows, "person_days", "paid", "photos", "overdue"))),
        "summary": None,
    }


# --- RPT-06 --------------------------------------------------------------------------------------------------------

def participation_by_gender(user, filters):
    """Beneficiaries who worked in a month, and their person-days, by sex and PAA."""
    year, month = _period(filters)
    places = Places()
    attendance = PwpDailyAttendance.objects.filter(muster__in=_musters(user, filters, year, month), present=True)
    rows = OrderedDict()
    seen = set()
    for item in attendance.select_related("worker", "muster__spd__location__parent__parent__parent"):
        place = places.of(item.muster.spd.location)
        row = rows.setdefault((place["region"], place["paa"]), dict(
            region=place["region"], paa=place["paa"], male=0, female=0, unknown=0, total=0,
            male_days=0, female_days=0, unknown_days=0, days=0))
        sex = {"M": "male", "F": "female"}.get(gender(item.worker.json_ext) if item.worker else "", "unknown")
        row[f"{sex}_days"] += 1
        row["days"] += 1
        worker = (place["paa"], item.worker_id or f"household-{item.enrollment_id}")
        if worker not in seen:
            seen.add(worker)
            row[sex] += 1
            row["total"] += 1
    result = sorted(rows.values(), key=lambda row: (row["region"], row["paa"]))
    return {
        "columns": [col("region", "Region"), col("paa", "PAA"), col("female", "Women", "number"),
                    col("male", "Men", "number"), col("unknown", "Sex not recorded", "number"),
                    col("total", "Beneficiaries", "number"), col("female_days", "Women's person-days", "number"),
                    col("male_days", "Men's person-days", "number"), col("days", "Person-days", "number")],
        "rows": result, "truncated": False,
        "totals": _money(_sum(result, "female", "male", "unknown", "total", "female_days", "male_days", "days")),
        "summary": None,
    }


# --- RPT-07, RPT-08, RPT-09, FR 3.1.15 ------------------------------------------------------------------------------

def payment_lines(user, filters, year, month):
    """What the month's approved muster rolls pay: one line per household and subproject (paid through its
    recipient) and per committee member and LSP, at each roll's rates."""
    places = Places()
    musters = list(_musters(user, filters, year, month).filter(status="APPROVED").select_related(
        "spd__location__parent__parent__parent"))
    by_id = {muster.pk: muster for muster in musters}
    lines = []
    households = PwpDailyAttendance.objects.filter(muster__in=musters, present=True).values(
        "muster_id", "enrollment_id", "enrollment__household_id", "enrollment__household__code",
        "enrollment__household__location_id").annotate(days=Count("id"))
    households = list(households)
    payees = recipients({row["enrollment__household_id"] for row in households})
    from location.models import Location
    village = {loc.pk: loc for loc in Location.objects.filter(
        pk__in={row["enrollment__household__location_id"] for row in households}).select_related("parent__parent__parent")}
    for row in households:
        muster = by_id[row["muster_id"]]
        location = village.get(row["enrollment__household__location_id"]) or muster.spd.location
        lines.append(dict(places.of(location), subproject=muster.spd.name, payee_type="BENEFICIARY",
                          payee=_name(payees.get(row["enrollment__household_id"])),
                          household=row["enrollment__household__code"], days=row["days"],
                          rate=str(muster.daily_wage), amount=str(row["days"] * muster.daily_wage),
                          payroll="IN_PAYROLL" if muster.payroll_id else "AWAITING_PAYROLL"))
    staff = PwpStaffAttendance.objects.filter(muster__in=musters, present=True).values(
        "muster_id", "kind", "individual_id", "individual__first_name", "individual__last_name").annotate(days=Count("id"))
    for row in staff:
        muster = by_id[row["muster_id"]]
        rate = muster.cmc_daily_wage if row["kind"] == "CMC" else muster.lsp_daily_wage
        lines.append(dict(places.of(muster.spd.location), subproject=muster.spd.name, payee_type=row["kind"],
                          payee=f"{row['individual__first_name']} {row['individual__last_name']}", household="",
                          days=row["days"], rate=str(rate) if rate is not None else "",
                          amount=str(row["days"] * rate) if rate is not None else "",
                          payroll="IN_PAYROLL" if muster.payroll_id else "AWAITING_PAYROLL"))
    lines.sort(key=lambda line: (line["region"], line["paa"], line["ward"], line["village"], line["subproject"],
                                 line["payee_type"] != "BENEFICIARY", line["payee"]))
    return lines


def payment_schedule(user, filters):
    year, month = _period(filters)
    lines = payment_lines(user, filters, year, month)
    rows, truncated = _cap(lines)
    return {
        "columns": PLACE_COLUMNS + [col("subproject", "Subproject"), col("payee", "Payee"),
                                    col("payee_type", "Paid as", "status"), col("household", "Household"),
                                    col("days", "Person-days", "number"), col("rate", "Daily rate", "money"),
                                    col("amount", "Amount payable", "money"), col("payroll", "Payroll", "status")],
        "rows": rows, "truncated": truncated,
        "totals": _money(dict(payees=len(lines), **_sum(lines, "days", "amount"))),
        "summary": None,
    }


def _payment_totals(lines, keys):
    rows = OrderedDict()
    for line in lines:
        key = tuple(line[k] for k in keys)
        row = rows.setdefault(key, dict({k: line[k] for k in keys}, households=0, beneficiary_days=0,
                                        beneficiary_amount=Decimal(0), cmc_payees=0, cmc_amount=Decimal(0),
                                        lsp_payees=0, lsp_amount=Decimal(0), total=Decimal(0),
                                        in_payroll=Decimal(0)))
        amount = Decimal(line["amount"] or 0)
        if line["payee_type"] == "BENEFICIARY":
            row["households"] += 1
            row["beneficiary_days"] += line["days"]
            row["beneficiary_amount"] += amount
        else:
            kind = line["payee_type"].lower()
            row[f"{kind}_payees"] += 1
            row[f"{kind}_amount"] += amount
        row["total"] += amount
        if line["payroll"] == "IN_PAYROLL":
            row["in_payroll"] += amount
    result = [{k: (str(v) if isinstance(v, Decimal) else v) for k, v in row.items()}
              for _, row in sorted(rows.items())]
    return result


PAYMENT_COLUMNS = [col("households", "Households paid", "number"), col("beneficiary_days", "Person-days", "number"),
                   col("beneficiary_amount", "Beneficiaries", "money"), col("cmc_payees", "CMC members", "number"),
                   col("cmc_amount", "CMC", "money"), col("lsp_payees", "LSPs", "number"),
                   col("lsp_amount", "LSP", "money"), col("total", "Total payable", "money"),
                   col("in_payroll", "In payroll", "money")]
PAYMENT_SUMS = ("households", "beneficiary_days", "beneficiary_amount", "cmc_payees", "cmc_amount", "lsp_payees",
                "lsp_amount", "total", "in_payroll")


def paa_payments(user, filters):
    """RPT-08 and the printable PAA payment summary (FR 3.1.15): the month's payable amounts per PAA."""
    year, month = _period(filters)
    rows = _payment_totals(payment_lines(user, filters, year, month), ("region", "paa"))
    return {"columns": [col("region", "Region"), col("paa", "PAA")] + PAYMENT_COLUMNS, "rows": rows,
            "truncated": False, "totals": _money(_sum(rows, *PAYMENT_SUMS)), "summary": None}


def village_payments(user, filters):
    year, month = _period(filters)
    rows = _payment_totals(payment_lines(user, filters, year, month), ("region", "paa", "ward", "village"))
    return {"columns": PLACE_COLUMNS + PAYMENT_COLUMNS, "rows": rows, "truncated": False,
            "totals": _money(_sum(rows, *PAYMENT_SUMS)), "summary": None}


def monthly_payments(user, filters):
    """FR 3.1.16: the month's payrolls, one per programme over every location, with their status in the payment
    pipeline. A payroll is listed when one of its muster rolls lies in the user's area (and the chosen location)."""
    year, month = _period(filters)
    musters = scoped(PwpMuster.objects.filter(year=year, month=month, payroll__isnull=False), user, "spd__location")
    if filters.get("location_id"):
        musters = musters.filter(under([int(filters["location_id"])], "spd__location"))
    batches = PwpPayrollBatch.objects.filter(year=year, month=month, payroll_id__in=musters.values("payroll_id"))\
        .select_related("programme", "region", "payroll")
    if filters.get("programme_id"):
        batches = batches.filter(programme_id=filters["programme_id"])
    rows = []
    for batch in batches.order_by("programme__code", "region__name"):
        breakdown = batch.breakdown or {}
        # payrolls generated per region before they covered the whole month keep their region
        rows.append({"region": batch.region.name if batch.region else "All locations", "programme": batch.programme.code, "payroll": batch.payroll.name,
                     "payroll_status": getattr(batch.payroll, "status", "") or "",
                     "households": batch.households, "present_days": batch.present_days,
                     "beneficiary_amount": (breakdown.get("BENEFICIARY") or {}).get("amount", str(batch.amount)),
                     "cmc_amount": (breakdown.get("CMC") or {}).get("amount", "0"),
                     "lsp_amount": (breakdown.get("LSP") or {}).get("amount", "0"), "amount": str(batch.amount),
                     "created": batch.created_at.date().isoformat()})
    # approved rolls of the month not yet in a payroll
    waiting = _musters(user, filters, year, month).filter(status="APPROVED", payroll__isnull=True).count()
    return {
        "columns": [col("region", "Region"), col("programme", "Programme"), col("payroll", "Payroll"),
                    col("payroll_status", "Payroll status", "status"), col("households", "Households", "number"),
                    col("present_days", "Person-days", "number"), col("beneficiary_amount", "Beneficiaries", "money"),
                    col("cmc_amount", "CMC", "money"), col("lsp_amount", "LSP", "money"),
                    col("amount", "Total", "money"), col("created", "Generated", "date")],
        "rows": rows, "truncated": False,
        "totals": _money(dict(_sum(rows, "households", "present_days", "beneficiary_amount", "cmc_amount",
                                   "lsp_amount", "amount"), musters_awaiting_payroll=waiting)),
        "summary": None,
    }


# --- RPT-10 / RPT-11 -----------------------------------------------------------------------------------------------

def completion_by_sector(user, filters):
    places = Places()
    outcome = str(filters.get("outcome") or "").upper()
    spds = _spds(user, filters).filter(status="APPROVED").exclude(implementation_status="NOT_STARTED").select_related(
        "sector", "location__parent__parent__parent", "completion_report")
    if outcome in ("COMPLETED", "NOT_COMPLETED", "IN_PROGRESS"):
        spds = spds.filter(implementation_status=outcome)
    rows, by_sector = [], OrderedDict()
    for spd in spds.order_by("sector__name", "name"):
        report = getattr(spd, "completion_report", None)
        rows.append(dict(places.of(spd.location), sector=spd.sector.name, subproject=spd.name,
                         implementation=spd.implementation_status, start_date=str(spd.start_date),
                         end_date=str(spd.end_date), completed_on=str(spd.completed_on) if spd.completed_on else "",
                         reason=report.not_completed_reason if report else "", budget=str(spd.budget),
                         person_days=report.total_person_days if report else "",
                         paid=str(report.total_paid) if report else ""))
        entry = by_sector.setdefault(spd.sector.name, {"sector": spd.sector.name, "completed": 0, "not_completed": 0,
                                                       "in_progress": 0})
        entry[spd.implementation_status.lower()] = entry.get(spd.implementation_status.lower(), 0) + 1
    rows, truncated = _cap(rows)
    return {
        "columns": [col("sector", "Sector"), col("subproject", "Subproject")] + PLACE_COLUMNS + [
            col("implementation", "Work", "status"), col("start_date", "Start", "date"),
            col("end_date", "Planned end", "date"), col("completed_on", "Completed on", "date"),
            col("reason", "Why not completed"), col("budget", "Budget", "money"),
            col("person_days", "Person-days", "number"), col("paid", "Paid", "money")],
        "rows": rows, "truncated": truncated, "totals": _money(dict(subprojects=len(rows), **_sum(rows, "budget"))),
        "summary": {"title": "By sector",
                    "columns": [col("sector", "Sector"), col("completed", "Completed", "number"),
                                col("not_completed", "Not completed", "number"),
                                col("in_progress", "Still in progress", "number")],
                    "rows": list(by_sector.values())},
    }


def certificates(user, filters):
    places = Places()
    certs = PwpCertificate.objects.filter(spd__in=_spds(user, filters)).select_related(
        "spd__sector", "spd__location__parent__parent__parent", "paa")
    if filters.get("year") not in (None, ""):
        certs = certs.filter(year=int(filters["year"]))
    rows, by_paa = [], OrderedDict()
    for cert in certs.order_by("paa__name", "year", "sequence"):
        place = places.of(cert.spd.location)
        rows.append(dict(place, number=cert.number, issued_on=str(cert.issued_on), subproject=cert.spd.name,
                         sector=cert.spd.sector.name, prints=cert.prints,
                         status="CANCELLED" if cert.is_cancelled else "ISSUED", cancelled_reason=cert.cancelled_reason))
        entry = by_paa.setdefault(cert.paa.name, {"paa": cert.paa.name, "issued": 0, "cancelled": 0})
        entry["cancelled" if cert.is_cancelled else "issued"] += 1
    rows, truncated = _cap(rows)
    return {
        "columns": [col("number", "Certificate"), col("issued_on", "Issued on", "date"),
                    col("subproject", "Subproject"), col("sector", "Sector")] + PLACE_COLUMNS + [
            col("prints", "Prints", "number"), col("status", "Status", "status"),
            col("cancelled_reason", "Cancellation reason")],
        "rows": rows, "truncated": truncated,
        "totals": {"issued": sum(e["issued"] for e in by_paa.values()),
                   "cancelled": sum(e["cancelled"] for e in by_paa.values())},
        "summary": {"title": "By PAA", "columns": [col("paa", "PAA"), col("issued", "Issued", "number"),
                                                   col("cancelled", "Cancelled", "number")],
                    "rows": list(by_paa.values())},
    }


# --- catalogue -----------------------------------------------------------------------------------------------------

# code: (title, SRS reference, function, filters it uses, whether it needs a month)
REPORTS = OrderedDict([
    ("ENROLLED", ("Enrolled participants, CMCs and LSPs", "RPT-01, FR 3.1.3", enrolled, False)),
    ("SUBPROJECTS", ("Subprojects by sector", "RPT-02", subprojects_by_sector, False)),
    ("MUSTER_SUMMARY", ("Monthly muster roll status", "RPT-03", muster_summary, True)),
    ("MUSTER_DETAIL", ("PAA muster roll status", "RPT-04", muster_detail, True)),
    ("PROGRESS", ("Subproject progress", "RPT-05", progress_report, False)),
    ("GENDER", ("Beneficiaries working by sex", "RPT-06", participation_by_gender, True)),
    ("PAYMENT_SCHEDULE", ("Payment schedule", "RPT-07", payment_schedule, True)),
    ("PAA_PAYMENTS", ("PAA payment report", "RPT-08, FR 3.1.15", paa_payments, True)),
    ("VILLAGE_PAYMENTS", ("Village payment report", "RPT-09", village_payments, True)),
    ("MONTHLY_PAYMENTS", ("Monthly payment report", "FR 3.1.16", monthly_payments, True)),
    ("COMPLETION", ("Completed and uncompleted subprojects by sector", "RPT-10", completion_by_sector, False)),
    ("CERTIFICATES", ("Completion certificates by PAA", "RPT-11", certificates, False)),
    ("SUBPROJECT_RECONCILIATION", ("Subproject payment reconciliation", "FR 3.1.21",
                                   lambda user, filters: _reconciliation().subproject_reconciliation(user, filters), True)),
])
# reports that need a right besides the reports right
REPORT_RIGHTS = {"SUBPROJECT_RECONCILIATION": "gql_pwp_reconciliation_perms"}


def _reconciliation():
    from . import reconciliation
    return reconciliation


def allowed(user, code):
    from .apps import PublicWorksProgramsConfig as Config
    key = REPORT_RIGHTS.get(code)
    return key is None or user.has_perms(getattr(Config, key) or [])


def catalogue(user=None):
    return [{"code": code, "title": title, "srs": srs, "needs_month": month}
            for code, (title, srs, _, month) in REPORTS.items() if user is None or allowed(user, code)]


def run(user, code, filters=None):
    if code not in REPORTS:
        raise ValidationError("Unknown report.")
    if not allowed(user, code):
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied("You do not have permission for this report.")
    filters = {key: value for key, value in (filters or {}).items() if value not in (None, "")}
    title, srs, function, _ = REPORTS[code]
    result = function(user, filters)
    result.update(code=code, title=title, srs=srs, filters=filters,
                  generated_at=datetime.datetime.now().replace(microsecond=0).isoformat())
    return result
