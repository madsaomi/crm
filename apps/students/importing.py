"""Students from an Excel file (task 31): the centre moves off Google Sheets.

Three steps, each a plain function so they are tested without the web layer:

1. ``read_workbook`` — the first sheet as a header row and text cells;
2. ``guess_mapping`` — which CRM field each column holds, by its header;
3. ``plan_rows`` — what each row becomes: a new student, a duplicate of one
   already in the CRM (or earlier in the file), or an error.

Only a missing name is an error. A grade, date or phone the parser cannot
read is not lost: it goes into the student's note, with a warning in the
preview, so a messy sheet still imports and nothing typed there disappears.
"""

from __future__ import annotations

import datetime
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import IO

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from openpyxl import load_workbook
from simple_history.utils import bulk_create_with_history

from . import phones
from .models import MAX_GRADE, Contact, ContactKind, Student, StudentImport

MAX_ROWS = 3000
MAX_COLUMNS = 40
MAX_CELL_LENGTH = 500

NAME_FIELDS = ("last_name", "first_name", "middle_name")
PHONE_FIELDS = {
    "phone_own": ContactKind.OWN,
    "phone_mother": ContactKind.MOTHER,
    "phone_father": ContactKind.FATHER,
    "phone_other": ContactKind.OTHER,
}


@dataclass(frozen=True)
class ImportField:
    key: str
    label: object
    # Lower-case header words that point to this field; the first match wins.
    hints: tuple[str, ...]


FIELDS = (
    ImportField("full_name", _("Full name (one column)"), ("фио", "ф.и.о", "full name", "ученик")),
    ImportField("last_name", _("Last name"), ("фамилия", "last name", "surname")),
    ImportField("first_name", _("First name"), ("имя", "first name", "name")),
    ImportField("middle_name", _("Middle name"), ("отчество", "middle name", "patronymic")),
    ImportField("birth_date", _("Date of birth"), ("дата рождения", "рожд", "birth", "д.р")),
    ImportField(
        "institution", _("School or university"), ("школа", "вуз", "учеба", "school", "univer")
    ),
    ImportField("grade", _("Grade / year"), ("класс", "курс", "grade", "year")),
    ImportField("phone_mother", _("Mother's phone"), ("мам", "мать", "mother")),
    ImportField("phone_father", _("Father's phone"), ("пап", "отец", "father")),
    ImportField("phone_own", _("Student's phone"), ("телефон", "тел", "phone", "номер")),
    ImportField("phone_other", _("Other phone"), ("другой", "доп", "other")),
    ImportField("note", _("Note"), ("примеч", "коммент", "заметк", "note", "comment")),
)
FIELD_KEYS = {item.key for item in FIELDS}


class ImportFileError(ValueError):
    """The upload is not a readable .xlsx sheet with a header row."""


def _cell_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime.datetime):
        value = value.date()
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return " ".join(str(value).split())[:MAX_CELL_LENGTH]


def read_workbook(file: IO[bytes]) -> tuple[list[str], list[list[str]]]:
    """The first sheet: its first non-empty row as the header, then the rows.

    Empty rows are skipped; at most ``MAX_ROWS`` rows and ``MAX_COLUMNS``
    columns are read, so a huge sheet fails fast instead of filling memory.
    """
    try:
        workbook = load_workbook(file, read_only=True, data_only=True)
    except Exception as error:  # openpyxl raises many types for a bad file
        raise ImportFileError(gettext("This is not an Excel (.xlsx) file.")) from error
    try:
        sheet = workbook.worksheets[0]
        header: list[str] | None = None
        rows: list[list[str]] = []
        for raw in sheet.iter_rows(max_col=MAX_COLUMNS, values_only=True):
            cells = [_cell_text(value) for value in raw]
            if not any(cells):
                continue
            if header is None:
                header = cells
                continue
            if len(rows) == MAX_ROWS:
                raise ImportFileError(
                    gettext("The sheet has more than %(limit)d rows; split it into parts.")
                    % {"limit": MAX_ROWS}
                )
            rows.append(cells)
    finally:
        workbook.close()
    if header is None:
        raise ImportFileError(gettext("The first sheet is empty."))
    width = len(header)
    while width and not header[width - 1]:
        width -= 1
    if not width:
        raise ImportFileError(gettext("The first row has no column names."))
    return header[:width], [(row + [""] * width)[:width] for row in rows]


def guess_mapping(header: Sequence[str]) -> list[str]:
    """A field key (or ``""`` — skip) for each column, each field used once."""
    used: set[str] = set()
    mapping = []
    for title in header:
        text = title.lower()
        key = ""
        for item in FIELDS:
            if item.key not in used and any(hint in text for hint in item.hints):
                key = item.key
                break
        if key:
            used.add(key)
        mapping.append(key)
    return mapping


def clean_mapping(mapping: Iterable[str], width: int) -> list[str]:
    """``mapping`` from a form, with unknown and repeated keys dropped."""
    used: set[str] = set()
    cleaned = []
    for key in list(mapping)[:width]:
        if key not in FIELD_KEYS or key in used:
            key = ""
        used.add(key)
        cleaned.append(key)
    return cleaned + [""] * (width - len(cleaned))


NEW = "new"
DUPLICATE = "duplicate"
ERROR = "error"

_DATE_FORMATS = ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%y")
_GRADE = re.compile(r"^\s*(\d{1,2})(?!\d)")


def _parse_date(text: str) -> datetime.date | None:
    for fmt in _DATE_FORMATS:
        try:
            parsed = datetime.datetime.strptime(text, fmt).date()
        except ValueError:
            continue
        if 1950 <= parsed.year <= datetime.date.today().year:
            return parsed
    return None


def _parse_grade(text: str) -> int | None:
    match = _GRADE.match(text)
    if match and 1 <= int(match.group(1)) <= MAX_GRADE:
        return int(match.group(1))
    return None


@dataclass
class PlannedRow:
    number: int  # the row's line in the sheet as people see it (header is 1)
    student: dict = field(default_factory=dict)
    contacts: list[tuple[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    status: str = NEW
    duplicate_of: Student | None = None

    @property
    def full_name(self) -> str:
        return " ".join(self.student.get(key, "") for key in NAME_FIELDS if self.student.get(key))

    @property
    def phones_display(self) -> str:
        return ", ".join(phones.format_phone(phone) for _kind, phone in self.contacts)

    def match_key(self) -> tuple[str, str]:
        return (
            self.student.get("last_name", "").casefold(),
            self.student.get("first_name", "").casefold(),
        )


def _parse_row(number: int, cells: Sequence[str], mapping: Sequence[str]) -> PlannedRow:
    row = PlannedRow(number=number)
    values = {key: cells[index] for index, key in enumerate(mapping) if key and cells[index]}
    notes = [values["note"]] if values.get("note") else []

    if full := values.get("full_name"):
        parts = full.split()
        row.student.update(zip(NAME_FIELDS, [*parts[:2], " ".join(parts[2:])], strict=False))
    for key in NAME_FIELDS:
        if values.get(key):
            row.student[key] = values[key][:100]
    for key in NAME_FIELDS:
        row.student[key] = row.student.get(key, "")[:100]
    if not row.student["last_name"] or not row.student["first_name"]:
        row.errors.append(gettext("No last name or first name."))

    if text := values.get("birth_date"):
        if (birth_date := _parse_date(text)) is not None:
            row.student["birth_date"] = birth_date
        else:
            row.warnings.append(
                gettext("Date of birth not recognised: %(value)s") % {"value": text}
            )
            notes.append(gettext("Date of birth: %(value)s") % {"value": text})
    if text := values.get("institution"):
        row.student["institution"] = text[:150]
    if text := values.get("grade"):
        if (grade := _parse_grade(text)) is not None:
            row.student["grade"] = grade
        else:
            row.warnings.append(gettext("Grade not recognised: %(value)s") % {"value": text})
            notes.append(gettext("Grade / year: %(value)s") % {"value": text})

    for key, kind in PHONE_FIELDS.items():
        if not (text := values.get(key)):
            continue
        try:
            phones.validate_phone(text)
        except ValidationError:
            row.warnings.append(gettext("Phone not recognised: %(value)s") % {"value": text})
            notes.append(gettext("Phone: %(value)s") % {"value": text})
            continue
        phone = phones.normalize_phone(text)
        if all(phone != existing for _kind, existing in row.contacts):
            row.contacts.append((kind, phone))

    row.student["note"] = "\n".join(notes)
    if row.errors:
        row.status = ERROR
    return row


def _existing_matches(rows: Sequence[PlannedRow]) -> dict[tuple[str, str], list[Student]]:
    """CRM students (not archived) whose last and first name match a row's, with contacts."""
    keys = {row.match_key() for row in rows if row.status == NEW}
    if not keys:
        return {}
    condition = Q()
    for last, first in keys:
        condition |= Q(last_name__iexact=last, first_name__iexact=first)
    found: dict[tuple[str, str], list[Student]] = {}
    for student in Student.objects.filter(condition).prefetch_related("contacts"):
        key = (student.last_name.casefold(), student.first_name.casefold())
        found.setdefault(key, []).append(student)
    return found


def _same_person(numbers: set[str], birth_date, other_numbers: set[str], other_birth) -> bool:
    """Two records with the same name: the same student?"""
    if numbers & other_numbers:
        return True
    if birth_date and other_birth:
        return birth_date == other_birth
    if numbers and other_numbers:
        return False  # both have phones and none is shared
    return True  # nothing tells them apart


def plan_rows(rows: Sequence[Sequence[str]], mapping: Sequence[str]) -> list[PlannedRow]:
    """What each sheet row becomes; two queries whatever the number of rows.

    A row is a duplicate when a student with the same last and first name —
    in the CRM or earlier in the file — shares a phone, or has the same date
    of birth, or nothing tells them apart (see ``_same_person``).
    """
    planned = [_parse_row(index + 2, cells, mapping) for index, cells in enumerate(rows)]
    existing = _existing_matches(planned)
    seen: dict[tuple[str, str], list[PlannedRow]] = {}
    for row in planned:
        if row.status != NEW:
            continue
        key = row.match_key()
        own_phones = {phone for _kind, phone in row.contacts}
        birth = row.student.get("birth_date")
        for student in existing.get(key, ()):
            other = {contact.phone for contact in student.contacts.all()}
            if _same_person(own_phones, birth, other, student.birth_date):
                row.status, row.duplicate_of = DUPLICATE, student
                break
        else:
            for earlier in seen.get(key, ()):
                other = {phone for _kind, phone in earlier.contacts}
                if _same_person(own_phones, birth, other, earlier.student.get("birth_date")):
                    row.status = DUPLICATE
                    row.warnings.append(
                        gettext("Same student as row %(row)d.") % {"row": earlier.number}
                    )
                    break
        if row.status == NEW:
            seen.setdefault(key, []).append(row)
    return planned


def students_and_contacts(rows: Iterable[PlannedRow]) -> list[tuple[Student, list[Contact]]]:
    """Unsaved students (and their contacts) for the rows to import."""
    return [
        (
            Student(**row.student),
            [Contact(kind=kind, phone=phone) for kind, phone in row.contacts],
        )
        for row in rows
        if row.status == NEW
    ]


class AlreadyImportedError(Exception):
    """The sheet was imported before (a second click, or another tab)."""


@transaction.atomic
def run_import(batch_id: int, *, by) -> StudentImport:
    """Create the new students of a previewed sheet, in one transaction.

    The batch row is locked first, so a double submit waits and then finds
    it imported instead of creating every student twice. The duplicate check
    runs again here: the CRM may have changed since the preview.
    """
    batch = StudentImport.objects.select_for_update().get(pk=batch_id)
    if batch.imported_at is not None:
        raise AlreadyImportedError
    planned = plan_rows(batch.rows, batch.mapping)
    pairs = students_and_contacts(planned)
    reason = gettext("Imported from %(file)s") % {"file": batch.file_name}
    students = [student for student, _contacts in pairs]
    bulk_create_with_history(students, Student, default_user=by, default_change_reason=reason)
    contacts = []
    for student, student_contacts in pairs:
        for contact in student_contacts:
            contact.student = student
            contacts.append(contact)
    bulk_create_with_history(contacts, Contact, default_user=by, default_change_reason=reason)
    batch.imported_at = timezone.now()
    batch.imported_count = len(students)
    batch.skipped_count = len(planned) - len(students)
    batch.rows = []
    batch.save(update_fields=["imported_at", "imported_count", "skipped_count", "rows"])
    return batch
