from django import forms

from apps.ui.forms import StyledFormMixin, selectable

from .models import Branch, Direction, Level, Room, Textbook


class BranchForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = Branch
        fields = ["name", "address"]


class RoomForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = Room
        fields = ["branch", "name", "capacity"]

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["branch"].queryset = selectable(Branch.objects.all(), [self.instance.branch_id])


class DirectionForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = Direction
        fields = ["name"]


class LevelForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = Level
        fields = ["direction", "name", "order"]

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["direction"].queryset = selectable(
            Direction.objects.all(), [self.instance.direction_id]
        )


class TextbookForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = Textbook
        fields = ["name", "direction"]

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["direction"].queryset = selectable(
            Direction.objects.all(), [self.instance.direction_id]
        )
