"""The subproject data sheet (SPDS): the financial year a subproject is planned in, and the sections of the sheet,
kept in `PwpSpd.json_ext` as "financial_year" and "sheet".

Section 1 (identification) is the subproject's own columns plus `financial_year`. Section 2 (population and
beneficiaries) is `sheet["people"]`: men and women for the area's population, the subproject's beneficiaries and its
community management committee (CMC). Section 3 (contributions / cost breakdown) is `sheet["contributions"]`: what
TASAF pays for tools and for labour and what the community gives, per costing item, plus the LGA's contribution. Section 4
(appraisal and approval) is `sheet["appraisal"]`: the dates the subproject went through appraisal and approval, and its
CMC training. Section 5 (assets planned / created) is `sheet["assets"]`: one row per asset with how much is planned
and how much was created; the asset is one of its sector's assets (`PwpSector.json_ext["assets"]`). Later sections add their own keys to `sheet`.
"""
import datetime
import re
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError

# Tanzania's financial year runs from 1 July to 30 June, written "2026/27".
FY_START_MONTH = 7
FY_PATTERN = re.compile(r"^(\d{4})/(\d{2})$")

PEOPLE_GROUPS = ("population", "beneficiaries", "cmc")
PEOPLE_LABELS = {"population": "Population", "beneficiaries": "Beneficiaries", "cmc": "CMC composition"}
SEXES = ("men", "women")
# the costing items of the cost breakdown, in the order the sheet lists them
COSTING_ITEMS = (
    ("foundation_to_roofing", "Foundation to Roofing"),
    ("doors_windows_finishing", "Doors, Windows and Finishing"),
    ("furniture", "Furniture"),
)
COST_COLUMNS = (("tools", "TASAF tools"), ("labour", "TASAF labour"), ("community", "Community"))
CENT = Decimal("0.01")
APPRAISAL_DATES = (
    ("confirmation_date", "Confirmation date"),
    ("application_received", "Date application received"),
    ("desk_appraisal", "Desk appraisal date"),
    ("field_appraisal", "Field appraisal date"),
    ("vc_approval", "Approval date by VC"),
    ("lga_finance_committee", "LGA Finance Committee/SC"),
    ("cmc_training_start", "CMC training start date"),
    ("cmc_training_end", "CMC training end date"),
)
MAX_ASSETS = 50
MAX_SECTOR_ASSETS = 100
SECTIONS = ("people", "contributions", "appraisal", "assets")


def financial_year(spd):
    return (spd.json_ext or {}).get("financial_year", "")


def sheet_of(spd):
    return dict((spd.json_ext or {}).get("sheet") or {})


def sector_assets(sector):
    """A sector's (or a proposed sector change's) assets: [{"name": "Feeder road", "unit": "km"}, ...]. A name kept as a
    plain string (before assets had units) reads with no unit."""
    return [item if isinstance(item, dict) else {"name": str(item), "unit": ""}
            for item in (getattr(sector, "json_ext", None) or {}).get("assets") or []]


def asset_names(assets):
    return [item["name"] if isinstance(item, dict) else str(item) for item in assets or []]


def financial_year_of(day):
    """The financial year a date falls in: 2026-07-01 and 2027-06-30 are both in "2026/27"."""
    first = day.year if day.month >= FY_START_MONTH else day.year - 1
    return f"{first}/{(first + 1) % 100:02d}"


def financial_year_bounds(label):
    first = int(FY_PATTERN.match(label).group(1))
    return datetime.date(first, FY_START_MONTH, 1), datetime.date(first + 1, FY_START_MONTH, 1) - datetime.timedelta(days=1)


def financial_years(start, end):
    """Every financial year that overlaps start..end, oldest first."""
    years, label = [], financial_year_of(start)
    while True:
        years.append(label)
        first, last = financial_year_bounds(label)
        if last >= end:
            return years
        label = financial_year_of(last + datetime.timedelta(days=1))


def clean_financial_year(value, programme):
    """A well-formed financial year ("2026/27") that overlaps the programme's period."""
    label = str(value or "").strip()
    match = FY_PATTERN.match(label)
    if not match or int(match.group(2)) != (int(match.group(1)) + 1) % 100:
        raise ValidationError("Financial year must be written like 2026/27.")
    if label not in financial_years(programme.start_date, programme.end_date):
        raise ValidationError("The financial year must fall within the programme's period.")
    return label


def _count(value, label):
    """A whole number of at least 0 (an int, or a string of digits); None when empty."""
    if value in (None, ""):
        return None
    text = str(value).strip()
    if isinstance(value, bool) or not text.isdigit():
        raise ValidationError(f"{label} must be a whole number of at least 0.")
    return int(text)


def clean_people(data):
    """{"population": {"men": 120, "women": 130}, "beneficiaries": {...}, "cmc": {...}}; a count left empty is None.
    Beneficiaries cannot outnumber the population of the same sex."""
    if not isinstance(data, dict):
        raise ValidationError("Population and beneficiary details must be an object.")
    unknown = set(data) - set(PEOPLE_GROUPS)
    if unknown:
        raise ValidationError(f"Unknown population groups: {', '.join(sorted(unknown))}.")
    people = {}
    for group in PEOPLE_GROUPS:
        row = data.get(group) or {}
        if not isinstance(row, dict) or set(row) - set(SEXES):
            raise ValidationError(f"{PEOPLE_LABELS[group]} takes only men and women.")
        people[group] = {sex: _count(row.get(sex), f"{PEOPLE_LABELS[group]} ({sex})") for sex in SEXES}
    for sex in SEXES:
        population, beneficiaries = people["population"][sex], people["beneficiaries"][sex]
        if population is not None and beneficiaries is not None and beneficiaries > population:
            raise ValidationError(f"Beneficiaries ({sex}) cannot be more than the population ({sex}).")
    return people


def _amount(value, label):
    """An amount of money of at least 0 with at most two decimals, as a Decimal; 0 when empty."""
    if value in (None, ""):
        return Decimal("0.00")
    try:
        amount = Decimal(str(value).strip())
    except InvalidOperation:
        amount = None
    if isinstance(value, bool) or amount is None or not amount.is_finite() or amount < 0:
        raise ValidationError(f"{label} must be an amount of at least 0.")
    if amount != amount.quantize(CENT):
        raise ValidationError(f"{label} takes at most two decimals.")
    return amount.quantize(CENT)


def clean_contributions(data):
    """{"items": {"furniture": {"tools": "100.00", "labour": ..., "community": ...}, ...}, "lga": "50.00"}. Every
    costing item and column is stored (0.00 when left empty), amounts as strings so JSON keeps every cent, with the
    totals worked out here: TASAF = tools + labour, community, LGA and their sum."""
    if not isinstance(data, dict) or set(data) - {"items", "lga"}:
        raise ValidationError("Contributions take the costing items and the LGA contribution only.")
    items = data.get("items") or {}
    keys = dict(COSTING_ITEMS)
    if not isinstance(items, dict) or set(items) - set(keys):
        raise ValidationError(f"Unknown costing items: {', '.join(sorted(set(items) - set(keys)))}.")
    cleaned, tasaf, community = {}, Decimal(0), Decimal(0)
    for key, label in COSTING_ITEMS:
        row = items.get(key) or {}
        columns = dict(COST_COLUMNS)
        if not isinstance(row, dict) or set(row) - set(columns):
            raise ValidationError(f"{label} takes only tools, labour and community.")
        amounts = {column: _amount(row.get(column), f"{label} ({columns[column]})") for column in columns}
        tasaf += amounts["tools"] + amounts["labour"]
        community += amounts["community"]
        cleaned[key] = {column: str(amount) for column, amount in amounts.items()}
    lga = _amount(data.get("lga"), "LGA contribution")
    return {"items": cleaned, "lga": str(lga), "tasaf": str(tasaf), "community": str(community),
            "total": str(tasaf + community + lga)}


def _date(value, label):
    if value in (None, ""):
        return None
    try:
        return datetime.date.fromisoformat(str(value)).isoformat()
    except ValueError:
        raise ValidationError(f"{label} must be a date (YYYY-MM-DD).")


def clean_appraisal(data):
    """Every appraisal date, ISO or None when empty; CMC training cannot end before it starts."""
    labels = dict(APPRAISAL_DATES)
    if not isinstance(data, dict) or set(data) - set(labels):
        raise ValidationError(f"Unknown appraisal dates: {', '.join(sorted(set(data or {}) - set(labels)))}.")
    dates = {key: _date(data.get(key), label) for key, label in APPRAISAL_DATES}
    if dates["cmc_training_start"] and dates["cmc_training_end"] \
            and dates["cmc_training_end"] < dates["cmc_training_start"]:
        raise ValidationError("CMC training cannot end before it starts.")
    return dates


def _quantity(value, label):
    """How much of an asset (a count, metres, kilometres...): a number of at least 0, kept as a string; None when
    empty."""
    if value in (None, ""):
        return None
    try:
        quantity = Decimal(str(value).strip())
    except InvalidOperation:
        quantity = None
    if isinstance(value, bool) or quantity is None or not quantity.is_finite() or quantity < 0:
        raise ValidationError(f"{label} must be a number of at least 0.")
    return format(quantity.normalize(), "f")


def clean_sector_assets(items):
    """A sector's asset list: [{"name", "unit"}], names trimmed and each listed once (case ignored), at most
    MAX_SECTOR_ASSETS. The unit says what Planned and Created count (number, km, m³...); a plain name has none."""
    if items in (None, ""):
        return []
    if not isinstance(items, list):
        raise ValidationError("A sector's assets must be a list.")
    result, seen = [], set()
    for item in items:
        if isinstance(item, dict):
            if set(item) - {"name", "unit"}:
                raise ValidationError("An asset takes a name and a unit only.")
            name, unit = str(item.get("name") or "").strip(), str(item.get("unit") or "").strip()
        else:
            name, unit = str(item or "").strip(), ""
        if not name:
            if unit:
                raise ValidationError(f"The asset measured in {unit} needs a name.")
            continue
        if len(name) > 200:
            raise ValidationError(f"The asset name {name[:40]}... is longer than 200 characters.")
        if len(unit) > 30:
            raise ValidationError(f"The unit of {name} is longer than 30 characters.")
        if name.lower() in seen:
            raise ValidationError(f"{name} is listed twice.")
        seen.add(name.lower())
        result.append({"name": name, "unit": unit})
    if len(result) > MAX_SECTOR_ASSETS:
        raise ValidationError(f"A sector lists at most {MAX_SECTOR_ASSETS} assets.")
    return result


def clean_assets(data, allowed=None):
    """[{"name": "Classroom", "planned": "2", "created": "1"}, ...]: every row named, each asset once, at most
    MAX_ASSETS rows. With `allowed` (the sector's assets, [{"name", "unit"}]), the name must be one of them and the
    row keeps the asset's unit as it was then."""
    if not isinstance(data, list):
        raise ValidationError("Assets must be a list of rows.")
    if len(data) > MAX_ASSETS:
        raise ValidationError(f"A subproject lists at most {MAX_ASSETS} assets.")
    rows = []
    for number, row in enumerate(data, start=1):
        if not isinstance(row, dict) or set(row) - {"name", "unit", "planned", "created"}:
            raise ValidationError(f"Asset {number} takes only a name, planned and created.")
        name = str(row.get("name") or "").strip()
        if not name:
            raise ValidationError(f"Asset {number} needs a name.")
        if len(name) > 200:
            raise ValidationError(f"Asset {number}'s name is longer than 200 characters.")
        known = {item["name"].lower(): item for item in allowed or []}
        if allowed is not None and name.lower() not in known:
            raise ValidationError(f"{name} is not one of the sector's assets. Choose it from the list.")
        unit = known[name.lower()]["unit"] if name.lower() in known else str(row.get("unit") or "").strip()[:30]
        if name.lower() in {row["name"].lower() for row in rows}:
            raise ValidationError(f"{name} is listed twice: give it one row.")
        rows.append({"name": name, "unit": unit, "planned": _quantity(row.get("planned"), f"{name} (planned)"),
                     "created": _quantity(row.get("created"), f"{name} (created)")})
    return rows


CLEANERS = {"people": clean_people, "contributions": clean_contributions, "appraisal": clean_appraisal,
            "assets": clean_assets}


def clean_sheet(data, current=None, sector=None):
    """The sheet to store: `current` with the sections in `data` checked and replaced. With `sector`, assets must be
    the sector's (an asset the subproject already lists stays allowed after the sector's list changes)."""
    if data in (None, ""):
        return dict(current or {})
    if not isinstance(data, dict):
        raise ValidationError("The subproject data sheet must be an object.")
    unknown = set(data) - set(SECTIONS)
    if unknown:
        raise ValidationError(f"Unknown data sheet sections: {', '.join(sorted(unknown))}.")
    sheet = dict(current or {})
    for section, value in data.items():
        if section == "assets" and sector is not None:
            # an asset the subproject already lists stays allowed (with its unit) after the sector's list changes
            listed = sector_assets(sector)
            names = {item["name"].lower() for item in listed}
            kept = [{"name": row["name"], "unit": row.get("unit", "")} for row in (current or {}).get("assets") or []
                    if row.get("name", "").lower() not in names]
            sheet[section] = clean_assets(value, listed + kept)
        else:
            sheet[section] = CLEANERS[section](value)
    return sheet
