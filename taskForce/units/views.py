from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import OuterRef, Count, Subquery, F
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse, reverse_lazy
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST
from django.views.generic import CreateView, DeleteView, DetailView, FormView, ListView, UpdateView

from taskForce.accounts.models import Avatar
from taskForce.budget.services import funds_panel
from taskForce.redirects import get_next
from taskForce.tasks.models import Task
from taskForce.units.forms import CreateUnitForm, JoinUnitForm, RenameUnitForm
from taskForce.units.models import Membership, Unit
from taskForce.units.services import create_unit, commanded_by

TaskUser = get_user_model()


class CreateUnitView(LoginRequiredMixin, CreateView):
    model = Unit
    form_class = CreateUnitForm
    template_name = "units/create-unit.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs

    def get_success_url(self):
        return reverse("details-unit", kwargs={"pk": self.object.pk})

    def form_valid(self, form):
        bring = form.cleaned_data.get("bring", [])
        self.object = create_unit(
            name=form.cleaned_data["name"],
            commander=self.request.user,
            bring=bring,
        )
        Avatar.objects.filter(user=self.request.user).update(active_unit=self.object)
        if bring:
            labels = dict(form.fields["bring"].choices)
            messages.success(self.request, _("Brought from your Lone Wolf base: %(missions)s.") % {
                "missions": ", ".join(str(labels[key]).split(" — ")[0] for key in bring),
            })
        return HttpResponseRedirect(self.get_success_url())


class DeleteUnitView(LoginRequiredMixin, DeleteView):
    model = Unit
    http_method_names = ["post"]
    success_url = reverse_lazy("index")

    def get_queryset(self):
        return commanded_by(self.request.user).filter(personal_for__isnull=True)


class DetailUnitView(LoginRequiredMixin, DetailView):
    model = Unit
    template_name = "units/details-unit.html"
    context_object_name = "unit"

    def get_queryset(self):
        return Unit.objects.filter(memberships__user=self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        unit = self.object
        tasks = unit.tasks.all()
        memberships = unit.memberships.select_related("user").order_by("role", "user__username")

        is_commander = any(
            m.is_commander and m.user_id == self.request.user.id for m in memberships
        )

        context.update({
            "is_personal": unit.personal_for_id is not None,
            "memberships": memberships,
            "active_tasks": tasks.filter(is_active=True),
            "inactive_tasks": tasks.filter(is_active=False),
            "funds_panel": funds_panel(user=self.request.user, unit=unit),
        })
        return context


class CatalogueUnitView(LoginRequiredMixin, ListView):
    model = Unit
    template_name = "units/catalogue-unit.html"
    context_object_name = "units"

    def get_queryset(self):
        user = self.request.user
        member_count = (
            Membership.objects.filter(unit=OuterRef("pk"))
            .order_by()
            .values("unit")
            .annotate(n=Count("pk"))
            .values("n")
        )
        my_role = Membership.objects.filter(unit=OuterRef("pk"), user=user).values("role")[:1]
        return (
            Unit.objects.filter(memberships__user=user)
            .annotate(user_count=Subquery(member_count), my_role=Subquery(my_role))
            .order_by(F("personal_for").asc(nulls_last=True), "name")
        )


class JoinUnitView(LoginRequiredMixin, FormView):
    template_name = "units/join-unit.html"
    form_class = JoinUnitForm

    def get_initial(self):
        initial = super().get_initial()
        code = self.request.GET.get("code")
        if code:
            initial["invite_code"] = code
        return initial

    def form_valid(self, form):
        unit = form.unit

        _membership, created = Membership.objects.get_or_create(
            user=self.request.user,
            unit=unit,
            defaults={"role": Membership.Role.OPERATIVE},
        )

        if created:
            messages.success(self.request, _("You have joined %(name)s.") % {"name": unit.name})
        else:
            messages.info(self.request, _("You are already a member of this unit."))

        return redirect("details-unit", pk=unit.pk)


@login_required
@require_POST
def switch_unit(request, pk):
    unit = get_object_or_404(Unit, pk=pk, memberships__user=request.user)
    Avatar.objects.filter(user=request.user).update(active_unit=unit)
    return redirect(get_next(request) or reverse("deploy"))


@login_required
@require_POST
def remove_member(request, pk, membership_pk):
    unit = get_object_or_404(commanded_by(request.user), pk=pk)
    membership = get_object_or_404(unit.memberships.select_related("user"), pk=membership_pk)

    if membership.user_id == request.user.id:
        messages.info(request, _("Use Leave to stand down from a unit."))
        return redirect("unit-settings", pk=unit.pk)

    with transaction.atomic():
        Task.objects.filter(unit=unit, assigned_to=membership.user).update(assigned_to=None)
        membership.delete()
        if request.POST.get("reset_code"):
            unit.reset_invite_code()

    messages.success(request, _("%(name)s has been removed.") % {"name": membership.user.username})
    return redirect("unit-settings", pk=unit.pk)


@login_required
@require_POST
def transfer_command(request, pk, membership_pk):
    unit = get_object_or_404(commanded_by(request.user), pk=pk)
    membership = get_object_or_404(unit.memberships, pk=membership_pk)

    with transaction.atomic():
        unit.memberships.filter(role=Membership.Role.COMMANDER).update(role=Membership.Role.OPERATIVE)
        membership.role = Membership.Role.COMMANDER
        membership.save(update_fields=["role"])

    return redirect("unit-settings", pk=unit.pk)


@login_required
@require_POST
def leave_unit(request, pk):
    unit = get_object_or_404(
        Unit.objects.filter(memberships__user=request.user, personal_for__isnull=True),
        pk=pk,
    )

    if unit.memberships.filter(user=request.user, role=Membership.Role.COMMANDER).exists():
        if unit.memberships.count() == 1:
            messages.error(request, _("You are the last member. Delete the unit instead."))
        else:
            messages.error(request, _("Hand over command before leaving."))
        return redirect("details-unit", pk=unit.pk)

    with transaction.atomic():
        Task.objects.filter(unit=unit, assigned_to=request.user).update(assigned_to=None)
        unit.memberships.filter(user=request.user).delete()

    messages.success(request, _("You have left %(name)s.") % {"name": unit.name})
    return redirect("all-units")


@login_required
@require_POST
def reset_invite_code(request, pk):
    unit = get_object_or_404(commanded_by(request.user).filter(personal_for__isnull=True), pk=pk)
    unit.reset_invite_code()
    messages.success(request, _("Invite code reset. Old invite links no longer work."))
    return redirect("unit-settings", pk=unit.pk)


class UnitSettingsView(LoginRequiredMixin, UpdateView):
    model = Unit
    form_class = RenameUnitForm
    template_name = "units/settings-unit.html"
    context_object_name = "unit"

    def get_queryset(self):
        if self.request.method == "POST":
            return commanded_by(self.request.user)
        return Unit.objects.filter(memberships__user=self.request.user)

    def get_success_url(self):
        return reverse("unit-settings", kwargs={"pk": self.object.pk})

    def form_valid(self, form):
        messages.success(self.request, _("Unit renamed."))
        return super().form_valid(form)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        unit = self.object
        is_personal = unit.personal_for_id is not None
        memberships = unit.memberships.select_related("user").order_by("role", "user__username")
        is_commander = any(m.is_commander and m.user_id == self.request.user.id for m in memberships)

        context.update({
            "is_personal": is_personal,
            "is_commander": is_commander,
            "memberships": memberships,
            "invite_url": None if is_personal else unit.get_invite_url(self.request),
        })
        return context



