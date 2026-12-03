from django import forms

from apps.ui.forms import StyledFormMixin

from .models import Comment


class CommentForm(StyledFormMixin, forms.ModelForm):
    """Only the text: the target and the author come from the request."""

    prefix = "comment"

    class Meta:
        model = Comment
        fields = ["text"]
        widgets = {"text": forms.Textarea(attrs={"rows": 3})}


def focused_comment_form() -> CommentForm:
    """An empty form whose text box takes the cursor once swapped in.

    Only for the answer to a comment just added, so the next note can be typed
    straight away; never on a full page, where it would steal the focus.
    """
    form = CommentForm()
    form.fields["text"].widget.attrs["autofocus"] = True
    return form
