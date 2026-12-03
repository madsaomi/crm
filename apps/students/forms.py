from __future__ import annotations

from django import forms
from django.utils.translation import gettext_lazy as _

from apps.ui.forms import ArchivingInlineFormSet, StyledFormMixin, selectable

from .models import Contact, Family, Student
from .phones import normalize_phone

DATE_INPUT_FORMATS = ["%Y-%m-%d", "%d.%m.%Y"]


def student_choice_label(student: Student) -> str:
    name = f"{student.last_name} {student.first_name}"
    summary = student.study_summary
    return f"{name} · {summary}" if summary else name


class StudentChoiceField(forms.ModelChoiceField):
    use_student_picker = True

    def label_from_instance(self, student: Student) -> str:
        return student_choice_label(student)


class FamilyChoiceField(forms.ModelChoiceField):
    """Families are often unnamed, so each option also lists its students."""

    def label_from_instance(self, family: Family) -> str:
        members = ", ".join(student.full_name for student in family.students.all())
        return f"{family} ({members})" if members else str(family)


class StudentForm(StyledFormMixin, forms.ModelForm):
    """The student's own fields; family is picked from the list or started here."""

    new_family_name = forms.CharField(
        label=_("Or start a new family"),
        max_length=100,
        required=False,
        help_text=_(
            "Type a name, e.g. the parents' surname, to create a family with this student. "
            "Add brothers and sisters to it from their own forms."
        ),
    )

    field_order = [
        "last_name",
        "first_name",
        "middle_name",
        "birth_date",
        "occupation_type",
        "institution",
        "grade",
        "studied_before",
        "source",
        "family",
        "new_family_name",
        "note",
    ]

    fieldsets = [
        (_("Name and birth date"), ["last_name", "first_name", "middle_name", "birth_date"]),
        (_("Study"), ["occupation_type", "institution", "grade", "studied_before"]),
        (_("Source and family"), ["source", "family", "new_family_name"]),
        (_("Note"), ["note"]),
    ]

    class Meta:
        model = Student
        fields = [
            "last_name",
            "first_name",
            "middle_name",
            "birth_date",
            "occupation_type",
            "institution",
            "grade",
            "studied_before",
            "source",
            "family",
            "note",
        ]
        field_classes = {"family": FamilyChoiceField}
        widgets = {
            "birth_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "note": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["birth_date"].input_formats = DATE_INPUT_FORMATS
        self.fields["family"].queryset = selectable(
            Family.objects.prefetch_related("students"), [self.instance.family_id]
        )

    def clean(self) -> dict:
        cleaned = super().clean()
        if cleaned.get("family") and cleaned.get("new_family_name"):
            self.add_error(
                "new_family_name",
                _("Choose an existing family or start a new one, not both."),
            )
        return cleaned

    def save(self, commit: bool = True) -> Student:
        """With ``commit=False`` nothing is written, so no new family is created
        either; the caller then sets ``instance.family`` itself."""
        name = self.cleaned_data.get("new_family_name")
        if commit and name:
            family = Family(name=name)
            family.save()
            self.instance.family = family
        return super().save(commit=commit)


class ContactForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = Contact
        fields = ["kind", "kind_label", "phone"]
        widgets = {"phone": forms.TextInput(attrs={"inputmode": "tel", "autocomplete": "off"})}

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.initial["phone"] = self.instance.phone_display

    def clean_phone(self) -> str:
        return normalize_phone(self.cleaned_data["phone"])


ContactFormSet = forms.inlineformset_factory(
    Student,
    Contact,
    form=ContactForm,
    formset=ArchivingInlineFormSet,
    extra=1,
    can_delete=True,
)
