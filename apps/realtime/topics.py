"""Stable channel group names and the access rules registered by each screen."""

import re
from collections.abc import Callable
from functools import cache
from hashlib import sha256

from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import ImproperlyConfigured
from django.db.models import Model

AccessRule = Callable[[AbstractBaseUser, str], bool]
_rules: dict[str, AccessRule] = {}
_topic_pattern = re.compile(r"[a-z0-9.]{1,90}")


def topic_for(obj: Model, *, namespace: str | None = None) -> str:
    return topic_for_record(namespace or obj._meta.label_lower, obj.pk)


def topic_for_record(prefix: str, pk: int) -> str:
    return f"{prefix}.{pk}"


def topic_for_page(path: str) -> str:
    return f"page.{sha256(path.encode()).hexdigest()}"


def register_topic_access(prefix: str, fn: AccessRule) -> None:
    if _rules.setdefault(prefix, fn) is not fn:
        raise ImproperlyConfigured(f"Realtime access already registered for {prefix}")


def can_access_topic(user: AbstractBaseUser, topic: str) -> bool:
    if not user.is_authenticated or not user.is_active or not _topic_pattern.fullmatch(topic):
        return False
    prefix, _, key = topic.rpartition(".")
    if (rule := _rules.get(prefix)) is not None:
        return rule(user, key)
    if (rule := _rules.get(topic)) is not None:
        return rule(user, "")
    return False


@cache
def record_access(model, scope) -> AccessRule:
    def allowed(user, key):
        return (
            key.isdecimal()
            and len(key) <= 19
            and 0 < int(key) <= 2**63 - 1
            and str(int(key)) == key
            and scope(model.all_objects.filter(pk=key), user).exists()
        )

    return allowed
