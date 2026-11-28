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
