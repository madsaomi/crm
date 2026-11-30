"""How much a month of an enrollment costs (SPEC §5.8). Pure: no database.

* A month is paid as ``BILLABLE_LESSONS_PER_MONTH`` (12) lessons; one lesson
  costs ``price / 12``.
* The first month: ``N = max(0, 12 − passed − trial)`` lessons, where
  ``passed`` is the billable lessons of the month before the student's first
  lesson, and ``trial`` is 1 for a student who never studied at the centre.
* The discount applies to that amount; then the sum is rounded once
  (``round_sum``). All arithmetic is ``Decimal``: no ``float`` anywhere.

Which lessons are billable is not decided here: ``apps.attendance.billing``
keeps the flags, ``services`` counts them and passes the numbers in.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal

from apps.attendance.billing import BILLABLE_LESSONS_PER_MONTH

THOUSAND = Decimal(1000)
HUNDRED = Decimal(100)


@dataclass(frozen=True)
class DiscountTerms:
    """What a discount does to a month: a ``percent`` off, or a ``fixed_price``
    for the whole month (exactly one of them)."""

    percent: int | None = None
    fixed_price: int | None = None


NO_DISCOUNT = DiscountTerms()


def round_sum(amount: Decimal) -> int:
    """Round a sum in UZS by the last digit of its whole thousands (SPEC §5.8).

    0–4 → down to 0, exactly 5 → stays 5, 6–9 → up to the next ten:
    402 500 → 400 000; 404 000 → 400 000; 405 000 → 405 000; 406 000 → 410 000.
    ASSUMPTION(Q-02): the part below a thousand is dropped first, so 405 500
    counts as 405 thousand and stays 405 000.
    """
    thousands = int((amount / THOUSAND).to_integral_value(rounding=ROUND_FLOOR))
    last = thousands % 10
    if last < 5:
        thousands -= last
    elif last > 5:
        thousands += 10 - last
    return max(thousands, 0) * 1000


def billable_count(*, passed: int, trial: bool) -> int:
    """``N = max(0, 12 − passed − trial)``: the lessons the month is paid for.

    ASSUMPTION(Q-13): literally as SPEC §5.8 writes it, also in a month with
    fewer than 12 billable lessons (a course starting mid-month).
    """
    return max(0, BILLABLE_LESSONS_PER_MONTH - passed - (1 if trial else 0))


def month_amount(price: int, lessons: int, terms: DiscountTerms = NO_DISCOUNT) -> int:
    """What ``lessons`` of a month at ``price`` per month cost after the discount, rounded.

    ``price / 12 × lessons``; a percent discount takes its share off that;
    ASSUMPTION(Q-10): a fixed price is the price of a whole month, so in a
    partial first month it is divided the same way (``fixed / 12 × lessons``).
    """
    share = Decimal(lessons) / Decimal(BILLABLE_LESSONS_PER_MONTH)
    if terms.fixed_price is not None:
        amount = Decimal(terms.fixed_price) * share
    else:
        amount = Decimal(price) * share
        if terms.percent:
            amount = amount * (HUNDRED - Decimal(terms.percent)) / HUNDRED
    return round_sum(amount)
