"""``{% load staff %}`` — ``{% if user|can_see_staff %}`` hides the staff link from teachers."""

from django import template

from apps.staff import policy

register = template.Library()


@register.filter
def can_see_staff(user) -> bool:
    return policy.can_see_staff(user)
