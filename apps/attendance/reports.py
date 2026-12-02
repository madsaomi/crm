"""Monthly attendance and departures, aggregated in SQL."""

from calendar import monthrange
from dataclasses import dataclass
from datetime import date

from django.db.models import Count, F, Q, Window

from apps.accounts.models import User
from apps.groups.models import Enrollment, EnrollmentStatus, Group

from .models import Attendance, AttendanceStatus, LessonStatus

LOW_ATTENDANCE_PERCENT = 70


@dataclass(frozen=True)
class Marks:
    present: int
    absent: int
    excused: int
    lessons: int

    @property
    def missed(self) -> int:
        return self.absent + self.excused

    @property
    def percent(self) -> float | None:
        total = self.present + self.missed
        return self.present * 100 / total if total else None

    @property
    def low(self) -> bool:
        percent = self.percent
        return percent is not None and percent < LOW_ATTENDANCE_PERCENT


@dataclass(frozen=True)
class GroupRow:
    group: Group
    students_start: int
    students_end: int
    marks: Marks
    left: int


@dataclass(frozen=True)
class TeacherRow:
    teacher: User
    groups: int
    students: int
    marks: Marks
    left: int


@dataclass(frozen=True)
class AttendanceReport:
    marks: Marks
    left: int
    groups: list[GroupRow]
    teachers: list[TeacherRow]
    departures: list[Enrollment]


def _marks_by(queryset, field):
    counts = _mark_counts()
    return {
        pk: Marks(*values)
        for pk, *values in queryset.values(field).annotate(**counts).values_list(field, *counts)
    }


def _mark_counts():
    return {
        "present": Count("pk", filter=Q(status=AttendanceStatus.PRESENT)),
        "absent": Count("pk", filter=Q(status=AttendanceStatus.ABSENT)),
        "excused": Count("pk", filter=Q(status=AttendanceStatus.EXCUSED)),
        "lessons": Count("lesson_id", distinct=True),
    }


def _enrolled_on(day: date) -> Q:
    return Q(start_date__lte=day) & (Q(end_date__isnull=True) | Q(end_date__gte=day))


def attendance_report(month: date, groups) -> AttendanceReport:
    """Use inclusive enrollment dates and count unique students within each scope."""
    first = month.replace(day=1)
    last = month.replace(day=monthrange(month.year, month.month)[1])
    group_ids = groups.order_by().values("pk")
    marks = Attendance.objects.filter(
        lesson__group_id__in=group_ids,
        lesson__date__range=(first, last),
        lesson__archived_at__isnull=True,
        lesson__status=LessonStatus.PLANNED,
        enrollment__archived_at__isnull=True,
        status__in=AttendanceStatus.values,
    ).order_by()
    enrollments = (
        Enrollment.objects.filter(group_id__in=group_ids, start_date__lte=last)
        .filter(Q(end_date__isnull=True) | Q(end_date__gte=first))
        .order_by()
    )
    left = Q(status=EnrollmentStatus.LEFT, end_date__range=(first, last))

    group_marks = _marks_by(marks, "lesson__group_id")
    teacher_marks = _marks_by(marks, "lesson__group__teacher_id")
    roster = {
        row["group_id"]: row
        for row in enrollments.values("group_id").annotate(
            students_start=Count("student_id", distinct=True, filter=_enrolled_on(first)),
            students_end=Count("student_id", distinct=True, filter=_enrolled_on(last)),
            departed=Count("student_id", distinct=True, filter=left),
        )
    }
    teacher_roster = {
        row["group__teacher_id"]: row
        for row in enrollments.values("group__teacher_id").annotate(
            students=Count("student_id", distinct=True),
            departed=Count("student_id", distinct=True, filter=left),
        )
    }
    empty_marks = Marks(0, 0, 0, 0)
    group_rows = []
    teachers = {}
    reported_groups = (
        groups.filter(
            Q(pk__in=enrollments.values("group_id")) | Q(pk__in=marks.values("lesson__group_id"))
        )
        .select_related("teacher", "level")
        .annotate(teacher_group_count=Window(Count("pk"), partition_by=F("teacher_id")))
    )
    for group in reported_groups:
        counts = roster.get(group.pk, {})
        group_rows.append(
            GroupRow(
                group=group,
                students_start=counts.get("students_start", 0),
                students_end=counts.get("students_end", 0),
                marks=group_marks.get(group.pk, empty_marks),
                left=counts.get("departed", 0),
            )
        )
        teachers[group.teacher_id] = group

    teacher_rows = [
        TeacherRow(
            teacher=group.teacher,
            groups=group.teacher_group_count,
            students=teacher_roster.get(pk, {}).get("students", 0),
            marks=teacher_marks.get(pk, empty_marks),
            left=teacher_roster.get(pk, {}).get("departed", 0),
        )
        for pk, group in sorted(
            teachers.items(), key=lambda item: (str(item[1].teacher).casefold(), item[0])
        )
    ]
    departures = list(
        enrollments.filter(left)
        .select_related("student", "group__teacher", "group__level")
        .order_by("end_date", "student__last_name", "student__first_name", "pk")
    )
    return AttendanceReport(
        marks=Marks(**marks.aggregate(**_mark_counts())),
        left=enrollments.aggregate(departed=Count("student_id", distinct=True, filter=left))[
            "departed"
        ],
        groups=group_rows,
        teachers=teacher_rows,
        departures=departures,
    )
