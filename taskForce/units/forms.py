from django import forms
from django.utils.translation import gettext_lazy as _

from taskForce.tasks.transfer import transfer_options
from taskForce.units.models import Unit, Membership


class BaseUnitForm(forms.ModelForm):
    class Meta:
        model = Unit
        fields = ("name", )

        labels = {
            "name": _("Name"),
        }

        widgets = {
            "name": forms.TextInput(attrs={"placeholder": _("Name")}),
            "invite_code": forms.TextInput(attrs={"placeholder": _("Invite Code")}),
        }


class CreateUnitForm(BaseUnitForm):
    bring = forms.MultipleChoiceField(
        label=_("Bring missions from your Lone Wolf base (optional)"),
        help_text=_("They move to the new unit: your Lone Wolf base keeps its missions, but empty."),
        widget=forms.CheckboxSelectMultiple,
        required=False,
    )

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        options = transfer_options(user.personal_unit)
        if options:
            self.fields["bring"].choices = options
        else:
            del self.fields["bring"]


class RenameUnitForm(BaseUnitForm):
    pass


class JoinUnitForm(forms.Form):
    invite_code = forms.UUIDField(
        label=_("Clearance code"),
    )

    def clean_invite_code(self):
        code = self.cleaned_data["invite_code"]

        try:
            self.unit = Unit.objects.get(invite_code=code)
        except Unit.DoesNotExist:
            raise forms.ValidationError(_("No unit matches this clearance code."))

        if self.unit.personal_for_id is not None:
            raise forms.ValidationError(_("This unit doesn't take new members."))

        return code
