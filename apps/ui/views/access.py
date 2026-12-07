"""Access rules of the generic screens: roles, scope and required mixins."""

from __future__ import annotations

from django.db.models import Model, QuerySet

from apps.accounts.access import RoleRequiredMixin
from apps.accounts.roles import Role, can_act_as

ANY_STAFF_ROLE: tuple[Role, ...] = tuple(Role)


class SectionAccessMixin:
    """Who may read, change and restore data on a section's screens, and which rows.

    Every screen of a section inherits these, so a list or card can decide
    which buttons to show with the same rule the target views enforce.

    ``scope_queryset(queryset, user)`` narrows any queryset of the section's
    model to the rows ``user`` may reach. Every generic screen fetches through
    it (lists, cards, forms, row actions, comment endpoints), so a row outside
    the scope is a 404 everywhere. An override must fail closed: return
    ``queryset.none()`` for users it does not know how to scope.
    """

    read_roles: tuple[Role, ...] = ANY_STAFF_ROLE
    write_roles: tuple[Role, ...] = (Role.ADMIN,)
    restore_roles: tuple[Role, ...] = (Role.ADMIN,)

    @classmethod
    def scope_queryset(cls, queryset: QuerySet, user) -> QuerySet:
        """The rows of ``queryset`` that ``user`` may reach (default: all of them)."""
        return queryset

    @classmethod
    def is_scoped(cls) -> bool:
        """Whether the section narrows rows per user (overrides ``scope_queryset``)."""
        return cls.scope_queryset.__func__ is not SectionAccessMixin.scope_queryset.__func__

    def can_read(self, user) -> bool:
        return can_act_as(user, *self.read_roles)

    def can_write(self, user) -> bool:
        return can_act_as(user, *self.write_roles)

    def can_restore(self, user) -> bool:
        return can_act_as(user, *self.restore_roles)


class ScopedObjectMixin(SectionAccessMixin):
    """Single-object screens: the object is looked up inside ``scope_queryset``.

    Overrides ``get_object`` rather than ``get_queryset`` so a subclass that
    customises its queryset (``select_related``, archived rows) stays scoped.
    """

    def get_object(self, queryset: QuerySet | None = None) -> Model:
        if queryset is None:
            queryset = self.get_queryset()
        return super().get_object(self.scope_queryset(queryset, self.request.user))


class ReadRequiredMixin(SectionAccessMixin, RoleRequiredMixin):
    @property
    def allowed_roles(self) -> tuple[Role, ...]:  # type: ignore[override]
        return self.read_roles


class WriteRequiredMixin(SectionAccessMixin, RoleRequiredMixin):
    @property
    def allowed_roles(self) -> tuple[Role, ...]:  # type: ignore[override]
        return self.write_roles


class RestoreRequiredMixin(SectionAccessMixin, RoleRequiredMixin):
    @property
    def allowed_roles(self) -> tuple[Role, ...]:  # type: ignore[override]
        return self.restore_roles
