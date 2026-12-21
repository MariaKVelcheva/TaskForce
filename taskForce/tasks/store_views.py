from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from taskForce.tasks.models import Store, Task, TaskType


class StoreForm(forms.ModelForm):
    class Meta:
        model = Store
        fields = ("name", "colour")
        labels = {"name": _("Store name"), "colour": _("Colour")}

    def clean_name(self):
        name = self.cleaned_data["name"]
        taken = (
            Store.objects
            .filter(task_id=self.instance.task_id, name__iexact=name)
            .exclude(pk=self.instance.pk)
            .exists()
        )
        if taken:
            raise forms.ValidationError(
                _("There is already a store called %(name)s."),
                params={"name": name},
                code="duplicate",
            )
        return name


def _groceries_for(user, task_pk):
    return get_object_or_404(Task.objects.visible_to(user), pk=task_pk, type=TaskType.GROCERIES)


def _back(request):
    next_url = request.POST.get("next")
    if next_url and url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure(),
    ):
        return redirect(next_url)
    return redirect("deploy-location", "supply")


def _report_errors(request, form):
    for errors in form.errors.values():
        messages.error(request, errors[0])


@login_required
@require_POST
def add_store(request, task_pk):
    groceries = _groceries_for(request.user, task_pk)
    form = StoreForm(request.POST, instance=Store(task=groceries))
    if form.is_valid():
        form.save()
    else:
        _report_errors(request, form)
    return _back(request)


@login_required
@require_POST
def edit_store(request, task_pk, store_pk):
    groceries = _groceries_for(request.user, task_pk)
    store = get_object_or_404(Store, pk=store_pk, task=groceries)
    form = StoreForm(request.POST, instance=store)
    if form.is_valid():
        form.save()
    else:
        _report_errors(request, form)
    return _back(request)


@login_required
@require_POST
def delete_store(request, task_pk, store_pk):
    groceries = _groceries_for(request.user, task_pk)
    store = get_object_or_404(Store, pk=store_pk, task=groceries)
    name = store.name
    store.delete()
    messages.success(request, _("%(name)s removed. Its items can now be bought anywhere.") % {"name": name})
    return _back(request)

