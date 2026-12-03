"""Short forms in the modal window (task 25, apps/ui/modal.py)."""

import pytest
from django.contrib.messages import get_messages
from django.http import HttpResponse, HttpResponseRedirect
from django.test import RequestFactory
from django.urls import reverse

from apps.billing.balances import student_balance
from apps.billing.models import Payment
from apps.ui.modal import ModalRedirectMiddleware
from tests import test_billing

pytestmark = pytest.mark.django_db

# The money fixtures of tests/test_billing.py.
world = test_billing.world
billed = test_billing.billed

MODAL = {"HTTP_X_CRM_MODAL": "1", "HTTP_HX_REQUEST": "true"}


def _payment_url(pupil, next_url=None):
    url = reverse("billing:student_payment", args=[pupil.pk])
    return f"{url}?next={next_url}" if next_url else url


def test_form_in_the_modal_has_no_app_frame(client, billed):
    client.force_login(billed["manager"])
    response = client.get(_payment_url(billed["pupil"]), **MODAL)
    html = response.content.decode()
    assert response.status_code == 200
    assert "<html" not in html and 'id="modal"' not in html
    assert 'id="modal-title"' in html
    assert 'hx-post="' in html and 'hx-target="#modal-body"' in html
    assert "data-modal-close" in html
    assert "X-CRM-Modal" in response["Vary"]


def test_the_same_form_without_the_header_is_a_full_page(client, billed):
    client.force_login(billed["manager"])
    html = client.get(_payment_url(billed["pupil"])).content.decode()
    assert "<html" in html and '<dialog id="modal"' in html
    assert 'hx-target="#modal-body"' not in html


def test_invalid_input_comes_back_into_the_modal(client, billed):
    client.force_login(billed["manager"])
    pupil = billed["pupil"]
    before = Payment.objects.count()
    response = client.post(
        _payment_url(pupil), {"amount": "0", "paid_on": "2026-09-30", "method": "cash"}, **MODAL
    )
    html = response.content.decode()
    assert response.status_code == 200
    assert "<html" not in html and "HX-Redirect" not in response
    assert 'aria-invalid="true"' in html or 'role="alert"' in html
    assert Payment.objects.count() == before


def test_saved_form_redirects_the_page_with_its_message(client, billed):
    client.force_login(billed["manager"])
    pupil = billed["pupil"]
    card = pupil.get_absolute_url()
    before = student_balance(pupil).amount
    response = client.post(
        _payment_url(pupil, card),
        {"amount": "100 000", "paid_on": "2026-09-30", "method": "cash"},
        **MODAL,
    )
    assert response.status_code == 200
    assert response["HX-Redirect"] == card
    assert student_balance(pupil).amount == before + 100_000
    page = client.get(card)
    assert list(get_messages(page.wsgi_request)) or "messages" in page.context


def test_card_marks_short_forms_for_the_modal(client, billed):
    client.force_login(billed["manager"])
    html = client.get(billed["pupil"].get_absolute_url()).content.decode()
    payment_link = _payment_url(billed["pupil"])
    assert f'href="{payment_link}' in html
    start = html.index(f'href="{payment_link}')
    assert "data-modal" in html[start : html.index(">", start)]


def test_refusal_is_not_turned_into_a_modal(client, billed):
    client.force_login(billed["teacher"])
    response = client.get(_payment_url(billed["pupil"]), **MODAL)
    assert response.status_code in (403, 404)
    assert "HX-Redirect" not in response


@pytest.mark.parametrize("modal", [False, True])
def test_middleware_only_rewrites_modal_redirects(modal):
    request = RequestFactory().post("/x/", **({"HTTP_X_CRM_MODAL": "1"} if modal else {}))
    response = ModalRedirectMiddleware(lambda _r: HttpResponseRedirect("/card/"))(request)
    if modal:
        assert response.status_code == 200 and response["HX-Redirect"] == "/card/"
    else:
        assert response.status_code == 302 and response["Location"] == "/card/"


def test_middleware_leaves_modal_pages_alone():
    request = RequestFactory().get("/x/", HTTP_X_CRM_MODAL="1")
    response = ModalRedirectMiddleware(lambda _r: HttpResponse("form"))(request)
    assert response.status_code == 200 and response.content == b"form"
    assert "X-CRM-Modal" in response["Vary"]


def test_modal_asks_before_dropping_a_filled_form(client, billed):
    client.force_login(billed["manager"])
    form = client.get(_payment_url(billed["pupil"]), **MODAL).content.decode()
    assert "data-warn-unsaved" in form
    page = client.get(reverse("billing:debtor_list")).content.decode()
    assert 'data-unsaved-question="Закрыть окно? Введённое не сохранится."' in page


def test_payment_message_names_the_student_and_what_is_left(client, billed):
    client.force_login(billed["manager"])
    pupil = billed["pupil"]
    debt = -student_balance(pupil).amount
    url = _payment_url(pupil, reverse("billing:debtor_list"))
    form = {"paid_on": "2026-09-30", "method": "cash"}
    client.post(url, {**form, "amount": str(debt - 1000)}, **MODAL)
    first = [str(m) for m in get_messages(client.get("/").wsgi_request)]
    assert any(pupil.full_name in m and "Осталось долга" in m for m in first), first
    client.post(url, {**form, "amount": "1000"}, **MODAL)
    second = [str(m) for m in get_messages(client.get("/").wsgi_request)]
    assert any("Долга больше нет." in m for m in second), second
