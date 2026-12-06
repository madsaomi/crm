"""Comment feeds (apps.comments) as mounted on the student card."""

import re

import pytest
from django.urls import reverse

from apps.accounts.roles import Role
from apps.comments.models import AuthorChangeError, Comment, comments_for
from apps.students.models import Student

pytestmark = pytest.mark.django_db


@pytest.fixture
def student():
    return Student.objects.create(last_name="Иванов", first_name="Иван")


def add_url(student):
    return reverse("students:student_comment_add", args=[student.pk])


def archive_url(student, comment):
    return reverse("students:student_comment_archive", args=[student.pk, comment.pk])


def post_comment(student, author, text="Позвонить маме") -> Comment:
    comment = Comment(target=student, author=author, text=text)
    comment.save()
    return comment


def test_manager_adds_comment_and_is_its_author(client, make_user, student):
    manager = make_user("mgr", Role.MANAGER)
    client.force_login(manager)

    response = client.post(add_url(student), {"comment-text": "Позвонить маме"})

    assert response.status_code == 302
    assert response.url == student.get_absolute_url()
    comment = comments_for(student).get()
    assert comment.author == manager
    assert comment.text == "Позвонить маме"
    assert comment.history.get().history_user == manager


def test_htmx_add_returns_the_feed_fragment(client, make_user, student):
    client.force_login(make_user("mgr", Role.MANAGER))

    response = client.post(
        add_url(student), {"comment-text": "Новый"}, headers={"HX-Request": "true"}
    )

    assert response.status_code == 200
    content = response.content.decode()
    assert 'id="comments"' in content
    assert "Новый" in content
    assert 'id="student-timeline-body" hx-swap-oob="innerHTML"' in content
    assert "<html" not in content


def test_empty_comment_is_rejected(client, make_user, student):
    client.force_login(make_user("mgr", Role.MANAGER))

    response = client.post(add_url(student), {"comment-text": ""}, headers={"HX-Request": "true"})

    assert response.status_code == 200
    assert not comments_for(student).exists()
    assert 'class="field-error"' in response.content.decode()


def test_teacher_cannot_comment_on_students_outside_their_groups(client, make_user, student):
    client.force_login(make_user("someone", Role.TEACHER))

    assert client.post(add_url(student), {"comment-text": "x"}).status_code == 404
    assert not comments_for(student).exists()


def test_supporter_sees_feed_and_can_comment(client, make_user, student):
    post_comment(student, make_user("mgr", Role.MANAGER), text="Видно всем")
    supporter = make_user("sup", Role.SUPPORTER)
    client.force_login(supporter)

    response = client.get(student.get_absolute_url())
    assert response.context["comment_feed"].add_url is not None
    timeline = client.get(reverse("students:student_timeline", args=[student.pk]))
    assert "Видно всем" in timeline.content.decode()

    client.post(add_url(student), {"comment-text": "Отработал пропуск"})
    assert comments_for(student).filter(author=supporter, text="Отработал пропуск").exists()


def test_feed_is_newest_first(make_user, student):
    author = make_user("mgr", Role.MANAGER)
    first = post_comment(student, author, "первый")
    second = post_comment(student, author, "второй")

    assert list(comments_for(student)) == [second, first]


def test_author_archives_own_comment(client, make_user, student):
    author = make_user("mgr", Role.MANAGER)
    comment = post_comment(student, author)
    client.force_login(author)

    response = client.post(archive_url(student, comment))

    assert response.status_code == 302
    comment.refresh_from_db()
    assert comment.is_archived
    assert comment.archived_by == author
    assert not comments_for(student).exists()


def test_other_manager_cannot_archive(client, make_user, student):
    comment = post_comment(student, make_user("author", Role.MANAGER))
    client.force_login(make_user("other", Role.MANAGER))

    assert client.post(archive_url(student, comment)).status_code == 403
    comment.refresh_from_db()
    assert not comment.is_archived


def test_other_managers_get_no_archive_button(client, make_user, student):
    post_comment(student, make_user("author", Role.MANAGER))
    client.force_login(make_user("other", Role.MANAGER))

    feed = client.get(student.get_absolute_url()).context["comment_feed"]

    assert [item.archive_url for item in feed.items] == [None]


def test_admin_archives_anyones_comment(client, make_user, student):
    comment = post_comment(student, make_user("author", Role.MANAGER))
    client.force_login(make_user("boss", Role.ADMIN))

    client.post(archive_url(student, comment))

    comment.refresh_from_db()
    assert comment.is_archived


def test_comment_of_another_record_is_not_reachable(client, make_user, student):
    other = Student.objects.create(last_name="Петров", first_name="Пётр")
    author = make_user("mgr", Role.MANAGER)
    comment = post_comment(other, author)
    client.force_login(author)

    assert client.post(archive_url(student, comment)).status_code == 404


def test_author_is_immutable(make_user, student):
    comment = post_comment(student, make_user("author", Role.MANAGER))
    comment = Comment.objects.get(pk=comment.pk)
    comment.author = make_user("someone", Role.MANAGER)

    with pytest.raises(AuthorChangeError):
        comment.save()


def test_text_can_still_be_saved_by_author(make_user, student):
    comment = post_comment(student, make_user("author", Role.MANAGER))
    comment = Comment.objects.get(pk=comment.pk)
    comment.text = "исправлено"

    comment.save()

    assert Comment.objects.get(pk=comment.pk).text == "исправлено"


def test_author_cannot_be_posted(client, make_user, student):
    manager = make_user("mgr", Role.MANAGER)
    other = make_user("other", Role.MANAGER)
    client.force_login(manager)

    client.post(add_url(student), {"comment-text": "x", "comment-author": str(other.pk)})

    assert comments_for(student).get().author == manager


def test_comment_access_comes_from_the_card_view(make_user, student):  # API-026
    from apps.students.views import StudentDetailView

    assert StudentDetailView.get_comment_roles() == (
        Role.ADMIN,
        Role.MANAGER,
        Role.SUPPORTER,
        Role.TEACHER,
    )
    assert StudentDetailView.can_comment(make_user("mgr", Role.MANAGER), student)
    assert StudentDetailView.can_comment(make_user("sup", Role.SUPPORTER), student)
    assert not StudentDetailView.can_comment(make_user("t", Role.TEACHER), student)


def test_htmx_feed_uses_the_same_rule_as_the_card(client, make_user, student, monkeypatch):
    """API-026: the re-rendered feed asks the host view, it does not assume access."""
    from apps.students.views import StudentDetailView

    author = make_user("mgr", Role.MANAGER)
    comment = post_comment(student, author)
    client.force_login(author)
    calls = []
    original = StudentDetailView.can_comment.__func__

    def spy(cls, user, target):
        calls.append(target)
        return original(cls, user, target)

    monkeypatch.setattr(StudentDetailView, "can_comment", classmethod(spy))

    response = client.post(archive_url(student, comment), headers={"HX-Request": "true"})

    assert response.status_code == 200
    assert len(calls) >= 2  # the gate and the re-rendered feed


def test_comment_urls_needs_a_comment_host():
    from django.core.exceptions import ImproperlyConfigured

    from apps.comments.urls import comment_urls
    from apps.students.views import StudentListView

    with pytest.raises(ImproperlyConfigured, match="CommentFeedMixin"):
        comment_urls("students", host_view=StudentListView)


def test_comment_roles_must_be_able_to_read_the_record():  # API-035
    from django.core.exceptions import ImproperlyConfigured

    from apps.comments.urls import comment_urls
    from apps.students.views import StudentDetailView

    class TeachersCannotRead(StudentDetailView):
        read_roles = (Role.ADMIN, Role.MANAGER)
        comment_roles = (Role.MANAGER, Role.TEACHER)

    with pytest.raises(ImproperlyConfigured, match="read_roles"):
        comment_urls("students", host_view=TeachersCannotRead)


TEXTAREA_AUTOFOCUS = re.compile(r"<textarea[^>]*autofocus")


def test_htmx_add_puts_the_cursor_back_in_the_text_box(client, make_user, student):
    client.force_login(make_user("mgr", Role.MANAGER))

    response = client.post(
        add_url(student), {"comment-text": "Новый"}, headers={"HX-Request": "true"}
    )

    content = response.content.decode()
    assert TEXTAREA_AUTOFOCUS.search(content)
    # The text box is empty again and the timeline is still refreshed.
    assert 'id="student-timeline-body" hx-swap-oob="innerHTML"' in content


def test_text_box_takes_no_focus_on_the_card_or_after_an_archive(client, make_user, student):
    author = make_user("mgr", Role.MANAGER)
    comment = post_comment(student, author)
    client.force_login(author)

    card = client.get(student.get_absolute_url())
    assert card.status_code == 200
    assert 'name="comment-text"' in card.content.decode()
    assert not TEXTAREA_AUTOFOCUS.search(card.content.decode())

    archived = client.post(archive_url(student, comment), headers={"HX-Request": "true"})
    assert archived.status_code == 200
    assert not TEXTAREA_AUTOFOCUS.search(archived.content.decode())


def test_a_rejected_comment_leaves_focus_to_the_error(client, make_user, student):
    # feedback.js focuses the invalid field; no autofocus competes with it.
    client.force_login(make_user("mgr", Role.MANAGER))

    response = client.post(add_url(student), {"comment-text": ""}, headers={"HX-Request": "true"})

    assert 'class="field-error"' in response.content.decode()
    assert not TEXTAREA_AUTOFOCUS.search(response.content.decode())
