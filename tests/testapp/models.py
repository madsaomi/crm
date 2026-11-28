from django.db import models

from apps.core.models import AuditedModel


class Note(AuditedModel):
    """Minimal concrete model for exercising the abstract core models."""

    text = models.CharField(max_length=100)
