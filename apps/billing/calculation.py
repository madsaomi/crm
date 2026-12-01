"""How much a month of an enrollment costs (SPEC §5.8). Pure: no database.

* A full month is paid as ``BILLABLE_LESSONS_PER_MONTH`` (12) lessons; one
  lesson costs ``price / 12``.
* A month is paid for ``N = max(0, capacity − passed − trial)`` lessons, where
  ``capacity`` is the month's schedule capacity (at most 12, see
  ``apps.attendance.billing.month_capacity``): 12 in a full month, fewer in a
  course's first or last month (Q-13). ``passed`` is the billable lessons of
  the month before the student's first lesson, and ``trial`` is 1 in the
  first month of a student who never studied at the centre (``rules`` decides
  both).
* The discount applies to that amount; then the sum is rounded once, on whole
  thousands (``round_thousands``). Whole numbers with one floor division at
  the end: no fractions, no ``float`` (S7-OOD-01).

Which lessons are billable is not decided here: ``apps.attendance.billing``
keeps the flags, ``services`` counts them and passes the numbers in.
"""

from __future__ import annotations

from dataclasses import dataclass

from apps.attendance.billing import BILLABLE_LESSONS_PER_MONTH


@dataclass(frozen=True)
class DiscountTerms:
    """What a discount does to a month: a ``percent`` off, or a ``fixed_price``
    for the whole month (exactly one of them)."""

    percent: int | None = None
    fixed_price: int | None = None


NO_DISCOUNT = DiscountTerms()


def round_thousands(thousands: int) -> int:
    """The rule of SPEC §5.8 on whole thousands, returned in sums:
    0–4 → down to 0, exactly 5 → stays 5, 6–9 → up to the next ten.

    In thousands: 402,5 → 400; 404 → 400; 405 → 405; 406 → 410.
    ASSUMPTION(Q-02): the part below a thousand is dropped before (the caller
    floors), so 405,5 counts as 405 and stays 405.
    """
    last = thousands % 10
    if last < 5:
        thousands -= last
    elif last > 5:
        thousands += 10 - last
    return max(thousands, 0) * 1000


def billable_count(*, passed: int, trial: bool, capacity: int = BILLABLE_LESSONS_PER_MONTH) -> int:
    """``N = max(0, capacity − passed − trial)``: the lessons the month is paid for.

    ``capacity`` is the month's schedule capacity (``attendance.billing.month_capacity``),
    never more than 12; a full month has 12, so the rule is as SPEC §5.8 wrote
    it. In a course's first or last month (it starts or ends mid-month) the
    capacity is fewer and the student pays for what the month actually has
    (Q-13).
    """
    return max(0, capacity - passed - (1 if trial else 0))


# price × lessons × percent kept, divided once: by 12 lessons, 100 % and 1000 sums.
_DIVISOR = BILLABLE_LESSONS_PER_MONTH * 100 * 1000


def month_amount(price: int, lessons: int, terms: DiscountTerms = NO_DISCOUNT) -> int:
    """What ``lessons`` of a month at ``price`` per month cost after the discount, rounded.

    ``price / 12 × lessons``, a percent discount taking its share off;
    ASSUMPTION(Q-10): a fixed price is the price of a whole month, so in a
    partial first month it is divided the same way (``fixed / 12 × lessons``).

    Whole numbers with a single floor division at the end (S7-OOD-01): dividing
    by 12 first leaves 94 999.99… for 285 000 / 12 × 4 and loses a thousand.
    """
    if terms.fixed_price is not None:
        numerator = terms.fixed_price * lessons * 100
    else:
        numerator = price * lessons * (100 - (terms.percent or 0))
    return round_thousands(numerator // _DIVISOR)
