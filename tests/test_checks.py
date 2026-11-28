from django.core import checks
from django.db import models
from django.test.utils import isolate_apps

from apps.core.checks import base_manager_errors, check_archivable_models
from apps.core.models import ArchivableModel

# The check applies to every ArchivableModel subclass (AuditedModel included).
# ArchivableModel is used here because AuditedModel's history registration
# cannot run inside an isolated app registry.


def test_project_models_pass_the_check():
    assert check_archivable_models() == []


@isolate_apps("tests.testapp")
def test_plain_meta_keeps_inherited_base_manager():  # API-005
    """Django resolves base_manager from the abstract parent even for a plain ``class Meta``."""

    class PlainMeta(ArchivableModel):
        text = models.CharField(max_length=10)

        class Meta:
            app_label = "testapp"

    assert PlainMeta._meta.base_manager.name == "all_objects"
    assert base_manager_errors(PlainMeta) == []


@isolate_apps("tests.testapp")
def test_overriding_base_manager_is_reported():  # API-005
    class Overridden(ArchivableModel):
        text = models.CharField(max_length=10)

        class Meta:
            app_label = "testapp"
            base_manager_name = "objects"

    errors = base_manager_errors(Overridden)

    assert [e.id for e in errors] == ["core.E001"]
    assert errors[0].level == checks.ERROR
