from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models.functions import Lower
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext_lazy as _, ngettext
from django.views.decorators.http import require_POST

from taskForce.tasks.models import GroceryItem, Store, Task, TaskType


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


def _safe_next(request, next_url):
    if next_url and url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure(),
    ):
        return next_url
    return None


def _back(request):
    next_url = _safe_next(request, request.POST.get("next"))
    if next_url:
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


class ItemStoreForm(forms.Form):
    """One row of the sorting page: which store an item is bought at."""

    item = forms.IntegerField(widget=forms.HiddenInput)
    store = forms.TypedChoiceField(coerce=int, empty_value=None, required=False)

    def __init__(self, *args, store_choices, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["store"].choices = store_choices
        self.fields["store"].widget.attrs["class"] = "sort-select"


ItemStoreFormSet = forms.formset_factory(ItemStoreForm, extra=0)


@login_required
def sort_stores(request, task_pk):
    groceries = _groceries_for(request.user, task_pk)
    stores = list(groceries.stores.all())
    # Everything still to buy, plus recurring items resting until they come back.
    items = list(
        GroceryItem.objects
        .filter(task=groceries, is_checked=False)
        .select_related("store")
        .order_by(Lower("name"), "pk")
    )
    by_pk = {item.pk: item for item in items}
    next_url = _safe_next(request, request.POST.get("next") or request.GET.get("next"))
    back_url = next_url or reverse("deploy-location", args=["supply"])

    # Built once and shared by every row, so each dropdown costs no query.
    store_choices = [("", _("Anywhere"))] + [(store.pk, store.name) for store in stores]
    form_kwargs = {"store_choices": store_choices}

    if request.method == "POST":
        formset = ItemStoreFormSet(request.POST, form_kwargs=form_kwargs)
        if formset.is_valid():
            changed = []
            for form in formset:
                item = by_pk.get(form.cleaned_data.get("item"))
                if item is None:
                    continue  # not on this list (bought meanwhile, or not ours): ignore it
                if item.store_id != form.cleaned_data["store"]:
                    item.store_id = form.cleaned_data["store"]
                    changed.append(item)
            # bulk_update writes every change in one statement, inside its own transaction.
            GroceryItem.objects.bulk_update(changed, ["store"])
            if changed:
                messages.success(request, ngettext(
                    "%(count)d item sorted.", "%(count)d items sorted.", len(changed),
                ) % {"count": len(changed)})
            else:
                messages.info(request, _("Nothing changed."))
            return redirect(back_url)
    else:
        formset = ItemStoreFormSet(
            initial=[{"item": item.pk, "store": item.store_id} for item in items],
            form_kwargs=form_kwargs,
        )

    for form in formset:
        form.grocery = by_pk.get(_as_int(form["item"].value()))

    return render(request, "tasks/sort-stores.html", {
        "task": groceries,
        "stores": stores,
        "formset": formset,
        "next_url": next_url,
        "back_url": back_url,
    })


def _as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None

