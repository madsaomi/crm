"""How much a month of an enrollment costs (SPEC §5.8). Pure: no database.

* A month is paid as ``BILLABLE_LESSONS_PER_MONTH`` (12) lessons; one lesson
  costs ``price / 12``.
* The first month: ``N = max(0, 12 − passed − trial)`` lessons, where
  ``passed`` is the billable lessons of the month before the student's first
  lesson, and ``trial`` is 1 for a student who never studied at the centre.
* The discount applies to that amount; then the sum is rounded once
  (``round_sum``). Whole numbers with one division at the end (``Decimal``
  where a fraction comes in): no ``float`` anywhere.

Which lessons are billable is not decided here: ``apps.attendance.billing``
keeps the flags, ``services`` counts them and passes the numbers in.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal

from apps.attendance.billing import BILLABLE_LESSONS_PER_MONTH

THOUSAND = Decimal(1000)


@dataclass(frozen=True)
class DiscountTerms:
    """What a discount does to a month: a ``percent`` off, or a ``fixed_price``
    for the whole month (exactly one of them)."""

    percent: int | None = None
    fixed_price: int | None = None


NO_DISCOUNT = DiscountTerms()


def round_thousands(thousands: int) -> int:
    """The rule of SPEC §5.8 on whole thousands, returned in sums:
    0–4 → down to 0, exactly 5 → stays 5, 6–9 → up to the next ten."""
    last = thousands % 10
    if last < 5:
        thousands -= last
    elif last > 5:
        thousands += 10 - last
    return max(thousands, 0) * 1000


def round_sum(amount: Decimal | int) -> int:
    """Round a sum in UZS by the last digit of its whole thousands (SPEC §5.8).

    402 500 → 400 000; 404 000 → 400 000; 405 000 → 405 000; 406 000 → 410 000.
    ASSUMPTION(Q-02): the part below a thousand is dropped first, so 405 500
    counts as 405 thousand and stays 405 000.
    """
    thousands = int((Decimal(amount) / THOUSAND).to_integral_value(rounding=ROUND_FLOOR))
    return round_thousands(thousands)


def billable_count(*, passed: int, trial: bool) -> int:
    """``N = max(0, 12 − passed − trial)``: the lessons the month is paid for.

    ASSUMPTION(Q-13): literally as SPEC §5.8 writes it, also in a month with
    fewer than 12 billable lessons (a course starting mid-month).
    """
    return max(0, BILLABLE_LESSONS_PER_MONTH - passed - (1 if trial else 0))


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
