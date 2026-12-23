from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import F, Q
from django.db.models.functions import Lower
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST
from django.views.generic import CreateView, DeleteView, DetailView, ListView, UpdateView

from taskForce.budget.services import funds_panel
from taskForce.redirects import NextMixin, get_next, with_next
from taskForce.tasks.exercises import find_or_create_exercise
from taskForce.tasks.forms import CreateTaskForm, UpdateTaskForm
from taskForce.tasks.items import ITEM_FORMS, ITEM_MODELS, get_item_context
from taskForce.tasks.mixins import CheckableItem, RecurringItem
from taskForce.tasks.models import SINGLETON_TYPES, Task, TaskType, GroceryItem, PantryItem, WorkoutItem, Store
from taskForce.tasks.stores import store_chips
from taskForce.tasks.urgency import with_urgency
from taskForce.units.models import Membership
from taskForce.units.services import active_unit_for


def get_task_and_item_model(user, task_pk):
    task = get_object_or_404(Task.objects.visible_to(user), pk=task_pk)

    item_model = ITEM_MODELS.get(task.type)
    if item_model is None:
        raise Http404

    return task, item_model


def _item_response(request, task):
    if request.headers.get("x-requested-with") == "fetch":
        context = get_item_context(task)
        context["next_url"] = get_next(request)
        response = render(request, context["item_partial"], context)
        if messages.get_messages(request):
            response["X-Has-Messages"] = "1"
        return response
    return redirect(with_next(reverse("details-task", args=[task.pk]), get_next(request)))


def _overlap_note(item):
    if isinstance(item, GroceryItem):
        twin = item.shelf_twin()
        if twin:
            return _(
                "%(name)s is also on the shelves. Buying it every %(days)s days won't restock them, "
                "and the shelves put %(name)s on the list themselves when it runs out. "
                "You may want to keep only one of the two."
            ) % {"name": twin.name, "days": item.frequency_days}
    if isinstance(item, PantryItem):
        twin = item.recurring_twin()
        if twin:
            return _(
                "%(name)s is also bought every %(days)s days on the shopping list. That won't restock "
                "the shelves, and the shelves put %(name)s on the list themselves when it runs out. "
                "You may want to keep only one of the two."
            ) % {"name": twin.name, "days": twin.frequency_days}
    return None


def _back_to_task(request, task):
    return redirect(get_next(request) or reverse("details-task", args=[task.pk]))


def _manageable(user):
    return Task.objects.visible_to(user).exclude(type__in=SINGLETON_TYPES)


class CreateTaskView(LoginRequiredMixin, CreateView):
    model = Task
    form_class = CreateTaskForm
    template_name = "tasks/add-task.html"

    def get_initial(self):
        initial = super().get_initial()
        initial["unit"] = active_unit_for(self.request.user)
        return initial

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs

    def form_valid(self, form):
        form.instance.user = self.request.user
        return super().form_valid(form)

    def get_success_url(self):
        return with_next(reverse("details-task", args=[self.object.pk]), get_next(self.request))


class DetailTaskView(NextMixin, LoginRequiredMixin, DetailView):
    model = Task
    template_name = "tasks/details-task.html"
    context_object_name = "task"

    def get_queryset(self):
        return with_urgency(Task.objects.visible_to(self.request.user)).select_related("unit")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(get_item_context(self.object))
        context.update(self.get_next_context())
        is_singleton = self.object.type in SINGLETON_TYPES
        context["is_singleton"] = is_singleton
        context["show_switch_hint"] = (
                is_singleton
                and Membership.objects.filter(user=self.request.user).count() > 1
        )
        context["funds_panel"] = funds_panel(
            user=self.request.user, unit=self.object.unit, task=self.object,
        )
        return context

class UpdateTaskView(LoginRequiredMixin, UpdateView):
    model = Task
    form_class = UpdateTaskForm
    template_name = "tasks/update-task.html"

    def get_queryset(self):
        return Task.objects.visible_to(self.request.user).filter(is_active=True)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs

    def get_success_url(self):
        return with_next(reverse("details-task", args=[self.object.pk]), get_next(self.request))


class DeleteTaskView(LoginRequiredMixin, DeleteView):
    model = Task
    template_name = "tasks/delete-task.html"

    def get_queryset(self):
        return Task.objects.filter(user=self.request.user).exclude(type__in=SINGLETON_TYPES)

    def get_success_url(self):
        return get_next(self.request) or reverse("all-tasks")


@login_required
@require_POST
def accomplish_task(request, pk):
    task = get_object_or_404(
        Task.objects.visible_to(request.user), pk=pk, type=TaskType.ONEOFF,
    )
    if task.accomplish(request.user):
        messages.success(request, _("Mission accomplished. +1 pt"))
    return _back_to_task(request, task)


@login_required
@require_POST
def unaccomplish_task(request, pk):
    task = get_object_or_404(
        Task.objects.visible_to(request.user), pk=pk, type=TaskType.ONEOFF,
    )
    task.unaccomplish()
    return _back_to_task(request, task)


@login_required
@require_POST
def deactivate_task(request, pk):
    task = get_object_or_404(_manageable(request.user), pk=pk)
    Task.objects.filter(pk=task.pk).update(is_active=False)
    return _back_to_task(request, task)


@login_required
@require_POST
def reactivate_task(request, pk):
    task = get_object_or_404(_manageable(request.user), pk=pk, is_accomplished=False)
    Task.objects.filter(pk=task.pk).update(is_active=True)
    return _back_to_task(request, task)


class CatalogueTaskView(LoginRequiredMixin, ListView):
    SORT_OPTIONS = [
        ("newest", _("Newest")),
        ("due", _("Due date")),
        ("priority", _("Priority")),
        ("name", _("Name")),
    ]

    ORDERINGS = {
        "priority": ["priority"],
        "due": [F("due_date").asc(nulls_last=True), "-created_at"],
        "name": ["name"],
        "newest": ["-created_at"],
    }

    model = Task
    template_name = "tasks/catalogue-tasks.html"
    context_object_name = "tasks"
    paginate_by = 20

    def get_queryset(self):
        queryset = with_urgency(Task.objects.visible_to(self.request.user))

        task_type = self.request.GET.get("type")
        if task_type == "none":
            queryset = queryset.filter(type=TaskType.ONEOFF)
        elif task_type:
            queryset = queryset.filter(type=task_type)

        if self.request.GET.get("show") != "all":
            queryset = queryset.filter(is_active=True)

        search = self.request.GET.get("q", "").strip()
        if search:
            queryset = queryset.filter(
                Q(name__icontains=search)
                | Q(unit__name__icontains=search)
                | Q(assigned_to__username__icontains=search)
            )

        ordering = self.ORDERINGS.get(
            self.request.GET.get("order"), self.ORDERINGS["newest"]
        )
        return queryset.order_by(*ordering)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(self.get_filter_context())
        return context

    def get_filter_context(self):
        return {
            "type_choices": [
                ("none" if value == TaskType.ONEOFF else value, label)
                for value, label in TaskType.choices
            ],
            "sort_options": self.SORT_OPTIONS,
            "active_type": self.request.GET.get("type", ""),
            "show_all": self.request.GET.get("show") == "all",
            "active_order": self.request.GET.get("order", "newest"),
        }


@login_required
@require_POST
def add_item(request, task_pk):
    task, item_model = get_task_and_item_model(request.user, task_pk)
    form = ITEM_FORMS[task.type](request.POST, instance=item_model(task=task))

    if form.is_valid():
        item = form.save(commit=False)
        item.task = task
        if task.type == TaskType.WORKOUT:
            item.exercise = find_or_create_exercise(request.user, item.name)
            item.name = item.exercise.name
        item.save()
        note = _overlap_note(item)
        if note:
            messages.info(request, note)
    else:
        for errors in form.errors.values():
            messages.error(request, errors[0])

    return _item_response(request, task)


@login_required
@require_POST
def toggle_item(request, task_pk, item_pk):
    task, item_model = get_task_and_item_model(request.user, task_pk)
    if not issubclass(item_model, CheckableItem):
        raise Http404

    item = get_object_or_404(item_model, pk=item_pk, task=task)
    if item.is_done:
        item.untick()
    else:
        item.tick(request.user)

    return _item_response(request, task)


@login_required
@require_POST
def set_restock(request, task_pk):
    task, _item_model = get_task_and_item_model(request.user, task_pk)
    if task.type != TaskType.GROCERIES:
        raise Http404

    task.restocks_pantry = "restocks_pantry" in request.POST
    task.save(update_fields=["restocks_pantry"])
    return _item_response(request, task)


@login_required
@require_POST
def need_item_now(request, task_pk, item_pk):
    task, item_model = get_task_and_item_model(request.user, task_pk)
    if not issubclass(item_model, RecurringItem):
        raise Http404

    item = get_object_or_404(item_model, pk=item_pk, task=task)
    item.need_now()
    return _item_response(request, task)


@login_required
@require_POST
def plan_item(request, task_pk, item_pk):
    task, item_model = get_task_and_item_model(request.user, task_pk)
    if item_model is not WorkoutItem:
        raise Http404

    item = get_object_or_404(WorkoutItem, pk=item_pk, task=task)
    try:
        weekday = int(request.POST.get("weekday", ""))
    except ValueError:
        return HttpResponseBadRequest()
    if weekday not in WorkoutItem.Weekday.values:
        return HttpResponseBadRequest()

    WorkoutItem.objects.filter(pk=item.pk).update(weekday=weekday)
    return _item_response(request, task)


@login_required
@require_POST
def delete_item(request, task_pk, item_pk):
    task, item_model = get_task_and_item_model(request.user, task_pk)

    item = get_object_or_404(item_model, pk=item_pk, task=task)
    item.delete()

    return _item_response(request, task)


@login_required
@require_POST
def adjust_stock(request, task_pk, item_pk):
    task, item_model = get_task_and_item_model(request.user, task_pk)
    if item_model is not PantryItem:
        raise Http404

    item = get_object_or_404(PantryItem, pk=item_pk, task=task)
    try:
        delta = int(request.POST.get("delta", ""))
    except ValueError:
        delta = 0
    if delta not in (-1, 1):
        return HttpResponseBadRequest()

    item.adjust(delta)
    return _item_response(request, task)


@login_required
@require_POST
def mark_low(request, task_pk, item_pk):
    task, item_model = get_task_and_item_model(request.user, task_pk)
    if item_model is not PantryItem:
        raise Http404

    item = get_object_or_404(PantryItem, pk=item_pk, task=task)
    item.put_on_list()
    return _item_response(request, task)


@login_required
@require_POST
def set_item_amount(request, task_pk, item_pk):
    task, item_model = get_task_and_item_model(request.user, task_pk)
    if item_model is not GroceryItem:
        raise Http404

    item = get_object_or_404(GroceryItem, pk=item_pk, task=task, pantry_item__isnull=False)
    try:
        amount = int(request.POST.get("amount", ""))
    except ValueError:
        amount = None
    if amount is not None and 1 <= amount <= 999:
        GroceryItem.objects.filter(pk=item.pk).update(amount=amount)

    return _item_response(request, task)


@login_required
@require_POST
def clear_bought(request, task_pk):
    task, item_model = get_task_and_item_model(request.user, task_pk)
    if item_model is not GroceryItem:
        raise Http404

    GroceryItem.objects.filter(task=task, is_checked=True).delete()
    return _item_response(request, task)


class ShoppingRunView(LoginRequiredMixin, ListView):
    template_name = "tasks/shopping-run.html"
    context_object_name = "items"

    def get_queryset(self):
        # Runs after LoginRequiredMixin has checked the login, so the user is real here.
        lists = Task.objects.visible_to(self.request.user).filter(type=TaskType.GROCERIES)
        self.chips = store_chips(Store.objects.filter(task__in=lists))
        wanted = self.request.GET.get("store", "").strip().lower()
        # An unknown store in the address (renamed, deleted, typed by hand) shows everything.
        self.store = next((chip for chip in self.chips if chip["key"] == wanted), None)

        pending = GroceryItem.objects.pending().values("pk")
        items = (
            GroceryItem.objects
            .filter(task__in=lists)
            .filter(Q(pk__in=pending) | Q(is_checked=True))
            .select_related("task__unit", "store")
            .order_by(Lower("name"), "task__unit__name")
        )
        if self.store:
            # Items for anywhere can be bought at this store too.
            items = items.filter(Q(store__isnull=True) | Q(store__name__iexact=self.store["key"]))
        return items

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["next_url"] = self.request.get_full_path()
        context["chips"] = self.chips
        context["current_store"] = self.store
        return context


