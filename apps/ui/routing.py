"""URL-name conventions shared by sections: ``url_prefix = "namespace:name"``.

A section's screens are named ``<namespace>:<name>_<screen>`` (``catalog:branch_list``,
``students:student_detail``, ``students:student_comment_add``). This module is
the one place that parses and builds those names.
"""

from __future__ import annotations

from urllib.parse import urlencode

from django.core.exceptions import ImproperlyConfigured


def query_url(url: str, **params: object) -> str:
    """``url`` with the given query parameters; empty ones (``None``, ``""``) are left out."""
    given = {name: str(value) for name, value in params.items() if value not in (None, "")}
    return f"{url}?{urlencode(given)}" if given else url


def split_url_prefix(prefix: str, *, owner: str = "url_prefix") -> tuple[str, str]:
    """``"catalog:branch"`` → ``("catalog", "branch")``; ``ImproperlyConfigured`` otherwise.

    ``owner`` names the setting in the error message (e.g. ``"BranchListView.url_prefix"``).
    """
    namespace, colon, name = prefix.partition(":")
    if not (colon and namespace and name) or ":" in name:
        raise ImproperlyConfigured(f"{owner} must look like 'namespace:name', got {prefix!r}.")
    return namespace, name


def screen_url_name(prefix: str, screen: str, *, owner: str = "url_prefix") -> str:
    """The URL name of one screen: ``screen_url_name("catalog:branch", "list")``."""
    split_url_prefix(prefix, owner=owner)
    return f"{prefix}_{screen}"
