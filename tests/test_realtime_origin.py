"""The tab that made a change is named in the change notice (apps/realtime/origin.py)."""

import pytest
from django.test import RequestFactory
from simple_history.models import HistoricalRecords

from apps.realtime import origin, publish


@pytest.fixture
def current_request():
    def set_request(**headers):
        HistoricalRecords.context.request = RequestFactory().post("/", **headers)

    yield set_request
    if hasattr(HistoricalRecords.context, "request"):
        del HistoricalRecords.context.request


def test_origin_comes_from_the_current_request(current_request):
    assert origin.current_origin() == ""
    current_request(HTTP_X_CRM_CLIENT="tab-1234abcd")
    assert origin.current_origin() == "tab-1234abcd"
    current_request(HTTP_X_CRM_CLIENT="<script>")
    assert origin.current_origin() == ""


@pytest.mark.django_db
def test_notice_carries_the_origin(
    monkeypatch, current_request, django_capture_on_commit_callbacks
):
    sent = []

    class Layer:
        async def group_send(self, topic, event):
            sent.append(event)

    monkeypatch.setattr(publish, "get_channel_layer", Layer)
    current_request(HTTP_X_CRM_CLIENT="tab-origin-1")
    with django_capture_on_commit_callbacks(execute=True):
        publish.notify_changed("group.1", by=None, kind="attendance")
    assert sent and sent[0]["origin"] == "tab-origin-1"
