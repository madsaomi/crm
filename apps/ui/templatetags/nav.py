"""``{% load nav %}`` — ``{% is_current link as current %}`` marks the open page in the menu.

Reads ``section_key`` and ``nav_key`` from the page context; a page that sets
neither (the sign-in page, an error page) simply has no current link.
"""

from django import template

register = template.Library()


@register.simple_tag(takes_context=True)
def is_current(context, link) -> bool:
    return link.is_current(context.get("section_key") or "", context.get("nav_key") or "")
