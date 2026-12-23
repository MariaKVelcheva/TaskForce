import re

from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.db import IntegrityError, transaction, connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from taskForce.tasks.forms import CreateTaskForm, LocationQuickAddForm, UpdateTaskForm, ChoreItemForm
from taskForce.tasks.items import item_progress, get_item_context
from taskForce.tasks.locations import (
    LOCATIONS, location_previews, location_summary, missions_at, next_objective,
)
from taskForce.tasks.models import (
    ChoreItem, GroceryItem, ListItem, PantryItem, Task, TaskType, WorkoutItem, Exercise, Room, Store,
)
from taskForce.tasks.rooms import room_cards, GENERAL
from taskForce.tasks.stores import store_groups, store_chips
from taskForce.tasks.urgency import bucket_for, group_by_urgency, urgency_key, with_urgency
from taskForce.units.models import Membership
from taskForce.units.services import create_personal_unit, create_unit

User = get_user_model()
PARIS = ZoneInfo("Europe/Paris")
NOW = datetime(2026, 10, 18, 12, 0, tzinfo=PARIS)


class TaskTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user("operative", password="x")
        cls.unit = create_personal_unit(cls.user)

    def make(self, **kwargs):
        kwargs.setdefault("user", self.user)
        kwargs.setdefault("unit", self.unit)
        kwargs.setdefault("name", "mission")
        return Task.objects.create(**kwargs)

    def singleton(self, task_type, unit=None):
        return (unit or self.unit).tasks.get(type=task_type)

    def points(self, user):
        user.avatar.refresh_from_db()
        return user.avatar.points


class LocationTestCase(TaskTestCase):
    def at(self, key):
        with timezone.override(PARIS):
            return set(missions_at(self.unit, key, now=NOW))

    def summary(self, unit=None):
        with timezone.override(PARIS):
            return location_summary(unit or self.unit, now=NOW)

    def previews(self):
        with timezone.override(PARIS):
            return location_previews(self.unit, now=NOW)


class HqLocationTests(LocationTestCase):
    def test_standing_orders_are_at_hq(self):
        a = self.make(type=TaskType.ONEOFF)
        b = self.make(type=TaskType.ONEOFF, due_date=NOW)
        self.assertEqual(self.at("hq"), {a, b})

    def test_lists_and_singletons_never_at_hq(self):
        self.make(type=TaskType.LIST, due_date=NOW)
        self.assertEqual(self.at("hq"), set())

    def test_inactive_missions_not_at_hq(self):
        self.make(type=TaskType.ONEOFF, is_active=False)
        self.assertEqual(self.at("hq"), set())

    def test_other_units_missions_not_at_hq(self):
        stranger = User.objects.create_user("stranger", password="x")
        self.make(user=stranger, unit=create_personal_unit(stranger))
        self.assertEqual(self.at("hq"), set())


class LocationCoverageTests(LocationTestCase):
    def test_every_active_mission_is_in_exactly_one_location(self):
        for mission_type in (TaskType.ONEOFF, TaskType.LIST):
            for due in (None, NOW):
                self.make(type=mission_type, due_date=due)

        missions = list(Task.objects.filter(unit=self.unit, is_active=True))
        self.assertEqual({m.type for m in missions}, set(TaskType.values))

        placements = {key: self.at(key) for key in LOCATIONS}
        for mission in missions:
            found = [key for key, placed in placements.items() if mission in placed]
            with self.subTest(type=mission.type, due=mission.due_date):
                self.assertEqual(len(found), 1, f"found in {found}")

    def test_inactive_missions_are_in_no_location(self):
        mission = self.make(type=TaskType.ONEOFF, is_active=False)
        for key in LOCATIONS:
            with self.subTest(location=key):
                self.assertNotIn(mission, self.at(key))

    def test_only_creatable_types_can_be_created_at_a_location(self):
        for key, location in LOCATIONS.items():
            with self.subTest(location=key):
                self.assertIn(location["creates"], (None, TaskType.ONEOFF, TaskType.LIST))


class LocationSummaryTests(LocationTestCase):
    def test_counts_active_missions_per_location(self):
        self.make()
        self.make()
        self.make(is_active=False)
        s = self.summary()
        self.assertEqual(s["hq"]["count"], 2)
        self.assertEqual(s["supply"]["count"], 2)
        self.assertEqual(s["training"]["count"], 1)

    def test_overdue_mission_flags_only_its_location(self):
        self.make(due_date=NOW - timedelta(days=1))
        s = self.summary()
        self.assertTrue(s["hq"]["overdue"])
        self.assertFalse(s["rec_room"]["overdue"])

    def test_due_chore_flags_barracks(self):
        ChoreItem.objects.create(
            task=self.singleton(TaskType.CHORES), name="sweep",
            frequency_days=1, last_done_at=NOW - timedelta(days=30),
        )
        self.assertTrue(self.summary()["barracks"]["overdue"])

    def test_chore_done_recently_does_not_flag_barracks(self):
        ChoreItem.objects.create(
            task=self.singleton(TaskType.CHORES), name="sweep",
            frequency_days=7, last_done_at=NOW - timedelta(days=1),
        )
        self.assertFalse(self.summary()["barracks"]["overdue"])

    def test_low_stock_flags_supply(self):
        PantryItem.objects.create(
            task=self.singleton(TaskType.PANTRY), name="milk", quantity=1, threshold=2,
        )
        self.assertTrue(self.summary()["supply"]["overdue"])

    def test_critical_flags_only_its_location(self):
        self.make(priority=1)
        s = self.summary()
        self.assertTrue(s["hq"]["critical"])
        self.assertFalse(s["rec_room"]["critical"])

    def test_due_later_today_is_today_not_overdue(self):
        self.make(due_date=NOW + timedelta(hours=3))
        s = self.summary()["hq"]
        self.assertTrue(s["due_today"])
        self.assertFalse(s["overdue"])

    def test_just_after_midnight_paris_is_not_today(self):
        self.make(due_date=datetime(2026, 10, 19, 0, 30, tzinfo=PARIS))
        self.assertFalse(self.summary()["hq"]["due_today"])

    def test_counts_not_inflated_by_unit_members(self):
        mate = User.objects.create_user("mate", password="x")
        family = create_unit(name="Family", commander=self.user)
        Membership.objects.create(unit=family, user=mate, role=Membership.Role.OPERATIVE)
        self.make(unit=family)
        self.assertEqual(self.summary(family)["hq"]["count"], 1)


class PreviewAndObjectiveTests(LocationTestCase):
    def test_previews_keep_three_most_urgent(self):
        late = self.make(name="late", due_date=NOW - timedelta(days=1))
        for i in range(4):
            self.make(name=f"later-{i}", due_date=NOW + timedelta(days=5 + i))
        preview = self.previews()["hq"]
        self.assertEqual(len(preview), 3)
        self.assertEqual(preview[0], late)

    def test_critical_without_deadline_comes_first(self):
        self.make(name="dated", due_date=NOW + timedelta(days=5))
        critical = self.make(name="critical", priority=1)
        self.assertEqual(self.previews()["hq"][0], critical)

    def test_objective_prefers_action_required_over_today(self):
        self.make(due_date=NOW + timedelta(hours=2))
        ChoreItem.objects.create(
            task=self.singleton(TaskType.CHORES), name="sweep",
            frequency_days=1, last_done_at=NOW - timedelta(days=3),
        )
        self.assertEqual(next_objective(self.previews(), NOW), "barracks")

    def test_critical_mission_can_be_the_objective(self):
        self.make(name="critical", priority=1)
        self.assertEqual(next_objective(self.previews(), NOW), "hq")

    def test_no_objective_without_actionable_missions(self):
        self.make(due_date=NOW + timedelta(days=9))
        self.make(type=TaskType.LIST)
        self.assertIsNone(next_objective(self.previews(), NOW))


class UrgencyTests(SimpleTestCase):
    def bucket(self, task):
        with timezone.override(PARIS):
            return bucket_for(task, NOW)

    def test_buckets_by_due_date(self):
        cases = [
            (None, "unscheduled"),
            (NOW - timedelta(minutes=1), "overdue"),
            (NOW + timedelta(hours=3), "today"),
            (NOW + timedelta(days=1), "soon"),
            (NOW + timedelta(days=5), "later"),
            (datetime(2026, 10, 19, 0, 30, tzinfo=PARIS), "soon"),
        ]
        for due, expected in cases:
            with self.subTest(due=due):
                self.assertEqual(self.bucket(Task(name="m", due_date=due)), expected)

    def test_due_chores_require_action_without_a_date(self):
        task = Task(name="m", type=TaskType.CHORES)
        task.has_due_chores = True
        self.assertEqual(self.bucket(task), "overdue")

    def test_low_stock_requires_action(self):
        task = Task(name="m", type=TaskType.PANTRY)
        task.has_low_stock = True
        self.assertEqual(self.bucket(task), "overdue")

    def test_actionable_missions_sort_first(self):
        dated = Task(name="dated", due_date=NOW + timedelta(days=5))
        critical = Task(name="critical", priority=1)
        for task in (dated, critical):
            task.bucket = self.bucket(task)
        ranked = sorted([dated, critical], key=lambda t: urgency_key(t, NOW))
        self.assertEqual(ranked[0], critical)

    def test_empty_groups_are_dropped_and_order_is_kept(self):
        tasks = [Task(name="later", due_date=NOW + timedelta(days=5)),
                 Task(name="late", due_date=NOW - timedelta(days=1))]
        keys = [key for key, _label, _tasks in group_by_urgency(tasks, NOW)]
        self.assertEqual(keys, ["overdue", "later"])


class VisibilityTests(TaskTestCase):
    def test_unit_missions_visible_to_members_only(self):
        mate = User.objects.create_user("mate", password="x")
        outsider = User.objects.create_user("outsider", password="x")
        family = create_unit(name="Family", commander=self.user)
        Membership.objects.create(unit=family, user=mate, role=Membership.Role.OPERATIVE)
        task = self.make(unit=family)

        self.assertIn(task, Task.objects.visible_to(mate))
        self.assertNotIn(task, Task.objects.visible_to(outsider))

    def test_visible_missions_are_not_duplicated(self):
        task = self.make()
        self.assertEqual(list(Task.objects.visible_to(self.user)).count(task), 1)


class ConstraintTests(TaskTestCase):
    def assertRefused(self, action):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                action()

    def test_second_grocery_list_is_refused(self):
        self.assertRefused(lambda: self.make(type=TaskType.GROCERIES))

    def test_singleton_cannot_be_deactivated(self):
        grocery = self.singleton(TaskType.GROCERIES)
        self.assertRefused(lambda: Task.objects.filter(pk=grocery.pk).update(is_active=False))

    def test_due_date_refused_on_singletons(self):
        chores = self.singleton(TaskType.CHORES)
        self.assertRefused(lambda: Task.objects.filter(pk=chores.pk).update(due_date=NOW))

    def test_only_one_off_missions_can_be_accomplished(self):
        task = self.make(type=TaskType.LIST)
        self.assertRefused(lambda: Task.objects.filter(pk=task.pk).update(is_accomplished=True))


class ItemCheckTests(TaskTestCase):
    def setUp(self):
        self.mate = User.objects.create_user("mate", password="x")
        self.family = create_unit(name="Family", commander=self.user)
        Membership.objects.create(unit=self.family, user=self.mate, role=Membership.Role.OPERATIVE)
        self.item = ListItem.objects.create(
            task=self.make(type=TaskType.LIST, unit=self.family), name="entry",
        )

    def test_tick_awards_one_point_to_the_checker(self):
        self.assertTrue(self.item.tick(self.mate))
        self.item.refresh_from_db()
        self.assertTrue(self.item.is_checked)
        self.assertEqual(self.item.checked_by, self.mate)
        self.assertEqual(self.points(self.mate), 1)

    def test_second_tick_awards_nothing(self):
        self.item.tick(self.mate)
        self.assertFalse(self.item.tick(self.user))
        self.assertEqual(self.points(self.mate), 1)
        self.assertEqual(self.points(self.user), 0)

    def test_untick_takes_the_point_from_the_earner(self):
        self.item.tick(self.mate)
        self.assertTrue(self.item.untick())
        self.assertEqual(self.points(self.mate), 0)
        self.assertEqual(self.points(self.user), 0)


class RecurringItemTests(TaskTestCase):
    def setUp(self):
        self.item = GroceryItem.objects.create(
            task=self.singleton(TaskType.GROCERIES), name="milk", frequency_days=7,
        )

    def test_never_bought_recurring_item_is_due(self):
        self.assertTrue(self.item.is_due_now)
        self.assertFalse(self.item.is_done)

    def test_tick_hides_it_and_awards_a_point(self):
        self.assertTrue(self.item.tick(self.user))
        self.item.refresh_from_db()
        self.assertTrue(self.item.is_done)
        self.assertFalse(self.item.is_checked)
        self.assertEqual(self.points(self.user), 1)

    def test_cannot_tick_before_it_is_due_again(self):
        self.item.tick(self.user)
        self.item.refresh_from_db()
        self.assertFalse(self.item.tick(self.user))
        self.assertEqual(self.points(self.user), 1)

    def test_untick_restores_previous_state_once(self):
        self.item.tick(self.user)
        self.item.refresh_from_db()
        self.assertTrue(self.item.untick())
        self.item.refresh_from_db()
        self.assertIsNone(self.item.last_done_at)
        self.assertEqual(self.points(self.user), 0)
        self.assertFalse(self.item.untick())

    def test_need_now_makes_it_due_and_keeps_the_point(self):
        self.item.tick(self.user)
        self.item.need_now()
        self.item.refresh_from_db()
        self.assertTrue(self.item.is_due_now)
        self.assertEqual(self.points(self.user), 1)


class AccomplishTests(TaskTestCase):
    def test_accomplish_deactivates_and_awards_a_point(self):
        task = self.make()
        self.assertTrue(task.accomplish(self.user))
        task.refresh_from_db()
        self.assertTrue(task.is_accomplished)
        self.assertFalse(task.is_active)
        self.assertEqual(task.accomplished_by, self.user)
        self.assertEqual(self.points(self.user), 1)

    def test_cannot_accomplish_twice(self):
        task = self.make()
        task.accomplish(self.user)
        self.assertFalse(task.accomplish(self.user))
        self.assertEqual(self.points(self.user), 1)

    def test_lists_cannot_be_accomplished(self):
        self.assertFalse(self.make(type=TaskType.LIST).accomplish(self.user))
        self.assertEqual(self.points(self.user), 0)

    def test_unaccomplish_reactivates_and_takes_the_point(self):
        task = self.make()
        task.accomplish(self.user)
        self.assertTrue(task.unaccomplish())
        task.refresh_from_db()
        self.assertFalse(task.is_accomplished)
        self.assertTrue(task.is_active)
        self.assertEqual(self.points(self.user), 0)


class ItemProgressTests(TaskTestCase):
    def annotated(self, task):
        return Task.objects.annotate(**item_progress(now=NOW)).get(pk=task.pk)

    def test_recurring_item_done_until_due_again(self):
        task = self.singleton(TaskType.GROCERIES)
        GroceryItem.objects.create(
            task=task, name="milk", frequency_days=7, last_done_at=NOW - timedelta(days=1),
        )
        GroceryItem.objects.create(task=task, name="eggs", frequency_days=7)
        result = self.annotated(task)
        self.assertEqual((result.items_done, result.items_total), (1, 2))

    def test_mission_without_items_counts_zero(self):
        result = self.annotated(self.singleton(TaskType.WORKOUT))
        self.assertEqual((result.items_done, result.items_total), (0, 0))

    def test_low_stock_is_counted(self):
        pantry = self.singleton(TaskType.PANTRY)
        PantryItem.objects.create(task=pantry, name="milk", quantity=0, threshold=1)
        PantryItem.objects.create(task=pantry, name="rice", quantity=5, threshold=1)
        self.assertEqual(self.annotated(pantry).stock_low, 1)


class TaskFormTests(TaskTestCase):
    def test_create_form_offers_only_creatable_types(self):
        form = CreateTaskForm(user=self.user)
        offered = {value for value, _label in form.fields["type"].choices}
        self.assertEqual(offered, {TaskType.ONEOFF, TaskType.LIST})

    def test_update_form_hides_due_date_on_singletons(self):
        form = UpdateTaskForm(instance=self.singleton(TaskType.GROCERIES), user=self.user)
        self.assertNotIn("due_date", form.fields)

    def test_update_form_keeps_due_date_on_one_offs(self):
        form = UpdateTaskForm(instance=self.make(), user=self.user)
        self.assertIn("due_date", form.fields)

    def test_update_form_cannot_change_type(self):
        form = UpdateTaskForm(instance=self.make(), user=self.user)
        self.assertNotIn("type", form.fields)


class QuickAddFormTests(SimpleTestCase):
    def test_today_chip_sets_end_of_day(self):
        with timezone.override(PARIS):
            form = LocationQuickAddForm({"name": "m", "priority": 3, "when": "today"}, now=NOW)
            self.assertTrue(form.is_valid(), form.errors)
            due = timezone.localtime(form.cleaned_data["due_date"])
        self.assertEqual((due.date(), due.hour, due.minute), (NOW.date(), 23, 59))

    def test_pick_without_date_is_an_error(self):
        form = LocationQuickAddForm({"name": "m", "priority": 3, "when": "pick"})
        self.assertFalse(form.is_valid())
        self.assertIn("due_date", form.errors)

    def test_no_date_ignores_a_submitted_date(self):
        form = LocationQuickAddForm({"name": "m", "priority": 3, "when": "",
                                     "due_date": "2026-11-01T10:00"})
        self.assertTrue(form.is_valid())
        self.assertIsNone(form.cleaned_data["due_date"])


class TaskViewTests(TaskTestCase):
    def setUp(self):
        self.client.force_login(self.user)

    def test_back_link_follows_next(self):
        url = reverse("details-task", args=[self.make().pk])
        response = self.client.get(url, {"next": "/deploy/barracks/"})
        self.assertEqual(response.context["back_url"], "/deploy/barracks/")

    def test_unsafe_next_is_ignored(self):
        url = reverse("details-task", args=[self.make().pk])
        response = self.client.get(url, {"next": "https://evil.example/"})
        self.assertEqual(response.context["back_url"], reverse("all-tasks"))

    def test_standing_order_shows_accomplish_button(self):
        task = self.make()
        response = self.client.get(reverse("details-task", args=[task.pk]))
        self.assertContains(response, reverse("accomplish-task", args=[task.pk]))

    def test_delete_returns_to_next(self):
        url = reverse("delete-task", args=[self.make().pk])
        response = self.client.post(url, {"next": "/deploy/barracks/"})
        self.assertRedirects(response, "/deploy/barracks/", fetch_redirect_response=False)

    def test_singletons_cannot_be_deleted(self):
        grocery = self.singleton(TaskType.GROCERIES)
        response = self.client.post(reverse("delete-task", args=[grocery.pk]))
        self.assertEqual(response.status_code, 404)
        self.assertTrue(Task.objects.filter(pk=grocery.pk).exists())

    def test_singletons_cannot_be_deactivated(self):
        grocery = self.singleton(TaskType.GROCERIES)
        response = self.client.post(reverse("deactivate-task", args=[grocery.pk]))
        self.assertEqual(response.status_code, 404)

    def test_toggle_without_javascript_redirects_and_awards_a_point(self):
        task = self.make(type=TaskType.LIST)
        item = ListItem.objects.create(task=task, name="entry")
        response = self.client.post(reverse("toggle-item", args=[task.pk, item.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.points(self.user), 1)

    def test_pantry_items_cannot_be_toggled(self):
        pantry = self.singleton(TaskType.PANTRY)
        item = PantryItem.objects.create(task=pantry, name="milk")
        response = self.client.post(reverse("toggle-item", args=[pantry.pk, item.pk]))
        self.assertEqual(response.status_code, 404)

    def test_accomplished_mission_cannot_be_reactivated_by_hand(self):
        task = self.make()
        task.accomplish(self.user)
        response = self.client.post(reverse("reactivate-task", args=[task.pk]))
        self.assertEqual(response.status_code, 404)


    def test_stock_buttons_adjust_by_one(self):
        pantry = self.singleton(TaskType.PANTRY)
        rice = PantryItem.objects.create(task=pantry, name="rice", quantity=3)
        url = reverse("adjust-stock", args=[pantry.pk, rice.pk])
        self.client.post(url, {"delta": "-1"})
        rice.refresh_from_db()
        self.assertEqual(rice.quantity, 2)

    def test_stock_rejects_other_amounts(self):
        pantry = self.singleton(TaskType.PANTRY)
        rice = PantryItem.objects.create(task=pantry, name="rice", quantity=3)
        response = self.client.post(reverse("adjust-stock", args=[pantry.pk, rice.pk]), {"delta": "-50"})
        self.assertEqual(response.status_code, 400)
        rice.refresh_from_db()
        self.assertEqual(rice.quantity, 3)

    def test_amount_can_be_edited_on_linked_items(self):
        pantry = self.singleton(TaskType.PANTRY)
        milk = PantryItem.objects.create(task=pantry, name="milk", quantity=0, threshold=1)
        item = GroceryItem.objects.get(pantry_item=milk)
        groceries = self.singleton(TaskType.GROCERIES)
        self.client.post(reverse("set-item-amount", args=[groceries.pk, item.pk]), {"amount": "6"})
        item.refresh_from_db()
        self.assertEqual(item.amount, 6)

    def test_clear_bought_removes_only_checked_items_and_keeps_points(self):
        groceries = self.singleton(TaskType.GROCERIES)
        bought = GroceryItem.objects.create(task=groceries, name="bread")
        bought.tick(self.user)
        pending = GroceryItem.objects.create(task=groceries, name="eggs")
        self.client.post(reverse("clear-bought", args=[groceries.pk]))
        self.assertFalse(GroceryItem.objects.filter(pk=bought.pk).exists())
        self.assertTrue(GroceryItem.objects.filter(pk=pending.pk).exists())
        self.assertEqual(self.points(self.user), 1)


class PantryLinkTests(TaskTestCase):
    def setUp(self):
        self.pantry = self.singleton(TaskType.PANTRY)
        self.groceries = self.singleton(TaskType.GROCERIES)

    def product(self, **kwargs):
        kwargs.setdefault("name", "milk")
        kwargs.setdefault("quantity", 3)
        kwargs.setdefault("threshold", 1)
        return PantryItem.objects.create(task=self.pantry, **kwargs)

    def on_list(self, product):
        return GroceryItem.objects.filter(pantry_item=product, is_checked=False).first()

    def test_crossing_into_low_puts_it_on_the_list(self):
        milk = self.product(quantity=2)
        self.assertIsNone(self.on_list(milk))
        milk.adjust(-1)
        item = self.on_list(milk)
        self.assertEqual((item.task, item.amount), (self.groceries, 1))

    def test_creating_a_low_product_puts_it_on_the_list(self):
        milk = self.product(quantity=0)
        self.assertEqual(self.on_list(milk).amount, 2)

    def test_deleted_list_item_stays_deleted_while_still_low(self):
        milk = self.product(quantity=1)
        GroceryItem.objects.filter(pantry_item=milk).delete()
        milk.adjust(-1)
        self.assertIsNone(self.on_list(milk))

    def test_buying_restocks_the_shelf_and_earns_a_point(self):
        milk = self.product(quantity=0)
        item = self.on_list(milk)
        item.tick(self.user)
        milk.refresh_from_db()
        self.assertEqual(milk.quantity, 2)
        self.assertEqual(self.points(self.user), 1)

    def test_running_low_again_reuses_the_bought_item_and_keeps_the_point(self):
        milk = self.product(quantity=0)
        self.on_list(milk).tick(self.user)
        milk.refresh_from_db()
        milk.adjust(-2)
        self.assertEqual(GroceryItem.objects.filter(pantry_item=milk).count(), 1)
        self.assertIsNotNone(self.on_list(milk))
        self.assertEqual(self.points(self.user), 1)

    def test_untick_takes_stock_back_but_not_below_zero(self):
        milk = self.product(quantity=0)
        item = self.on_list(milk)
        item.tick(self.user)
        milk.refresh_from_db()
        milk.adjust(-2)
        item.refresh_from_db()
        item.untick()
        milk.refresh_from_db()
        self.assertEqual(milk.quantity, 0)

    def test_stock_never_goes_below_zero(self):
        milk = self.product(quantity=0, threshold=None)
        self.assertEqual(milk.adjust(-1).quantity, 0)

    def test_linked_item_cannot_be_recurring(self):
        milk = self.product(quantity=0)
        item = self.on_list(milk)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                GroceryItem.objects.filter(pk=item.pk).update(frequency_days=7)


class ShoppingRunTests(TaskTestCase):
    def setUp(self):
        self.client.force_login(self.user)
        self.mine = self.singleton(TaskType.GROCERIES)
        self.family = create_unit(name="Family", commander=self.user)
        self.theirs = self.singleton(TaskType.GROCERIES, unit=self.family)

    def run_items(self):
        return list(self.client.get(reverse("shopping-run")).context["items"])

    def test_lists_items_from_every_base_sorted_by_name(self):
        GroceryItem.objects.create(task=self.mine, name="milk")
        GroceryItem.objects.create(task=self.theirs, name="Bread")
        GroceryItem.objects.create(task=self.theirs, name="Milk")
        names = [item.name for item in self.run_items()]
        self.assertEqual([n.lower() for n in names], ["bread", "milk", "milk"])

    def test_resting_recurring_items_are_not_listed(self):
        GroceryItem.objects.create(
            task=self.mine, name="coffee", frequency_days=7, last_done_at=timezone.now(),
        )
        self.assertEqual(self.run_items(), [])

    def test_ticking_from_the_run_earns_the_point(self):
        item = GroceryItem.objects.create(task=self.theirs, name="eggs")
        self.client.post(reverse("toggle-item", args=[self.theirs.pk, item.pk]))
        self.assertEqual(self.points(self.user), 1)

    def test_other_users_lists_are_hidden(self):
        stranger = User.objects.create_user("stranger", password="x")
        theirs = create_personal_unit(stranger).tasks.get(type=TaskType.GROCERIES)
        GroceryItem.objects.create(task=theirs, name="secret")
        self.assertEqual(self.run_items(), [])


class MarkLowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user("quartermaster", password="x")
        cls.pantry = create_personal_unit(cls.user).tasks.get(type=TaskType.PANTRY)

    def setUp(self):
        self.client.force_login(self.user)
        self.cereal = PantryItem.objects.create(task=self.pantry, name="cereal", quantity=2, threshold=0)

    def mark(self):
        return self.client.post(reverse("mark-low", args=[self.pantry.pk, self.cereal.pk]))

    def test_puts_a_stocked_item_on_the_list(self):
        self.mark()
        self.assertTrue(GroceryItem.objects.filter(pantry_item=self.cereal).exists())

    def test_marking_twice_keeps_one_list_item(self):
        self.mark()
        self.mark()
        self.assertEqual(GroceryItem.objects.filter(pantry_item=self.cereal).count(), 1)

    def test_stock_is_unchanged(self):
        self.mark()
        self.cereal.refresh_from_db()
        self.assertEqual(self.cereal.quantity, 2)


MONDAY = 0
WEDNESDAY = 2


def at(day, hour=10):
    return timezone.make_aware(datetime(2026, 11, day, hour))


class WeeklyItemTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user("athlete", password="x")
        unit = create_personal_unit(cls.user)
        cls.workout = unit.tasks.get(type=TaskType.WORKOUT)
        cls.squats = Exercise.objects.create(name="Test squats", owner=cls.user)

    def item(self, weekday=MONDAY):
        return WorkoutItem.objects.create(
            task=self.workout, exercise=self.squats, name="Test squats", weekday=weekday,
        )

    def on(self, when):
        return patch("django.utils.timezone.now", return_value=when)

    def points(self):
        self.user.avatar.refresh_from_db()
        return self.user.avatar.points

    def fresh(self, item):
        return WorkoutItem.objects.get(pk=item.pk)

    def test_tick_on_its_day_marks_done_and_scores(self):
        item = self.item()
        with self.on(at(16)):
            self.assertTrue(item.tick(self.user))
            self.assertTrue(self.fresh(item).is_done)
        self.assertEqual(self.points(), 1)

    def test_cannot_tick_twice_in_one_week(self):
        item = self.item()
        with self.on(at(16)):
            item.tick(self.user)
            self.assertFalse(self.fresh(item).tick(self.user))
        self.assertEqual(self.points(), 1)

    def test_stays_done_for_the_rest_of_the_week(self):
        item = self.item()
        with self.on(at(16)):
            item.tick(self.user)
        with self.on(at(22, hour=23)):  # Sunday night
            self.assertTrue(self.fresh(item).is_done)

    def test_resets_the_next_week(self):
        item = self.item()
        with self.on(at(16)):
            item.tick(self.user)
        with self.on(at(23)):  # next Monday
            self.assertFalse(self.fresh(item).is_done)
            self.assertTrue(self.fresh(item).is_open)

    def test_late_tick_still_counts(self):
        item = self.item(MONDAY)
        with self.on(at(17)):  # Tuesday
            self.assertTrue(item.tick(self.user))
            self.assertTrue(self.fresh(item).is_done)

    def test_future_day_is_locked(self):
        item = self.item(WEDNESDAY)
        with self.on(at(16)):
            self.assertTrue(item.is_upcoming)
            self.assertFalse(item.tick(self.user))
        self.assertEqual(self.points(), 0)

    def test_past_unticked_day_is_missed(self):
        item = self.item(MONDAY)
        with self.on(at(18)):  # Wednesday
            self.assertTrue(item.is_missed)

    def test_untick_restores_last_week_and_takes_the_point_back(self):
        item = self.item()
        with self.on(at(9)):  # the Monday before
            item.tick(self.user)
        with self.on(at(16)):
            self.fresh(item).tick(self.user)
            self.assertTrue(self.fresh(item).untick())
            item = self.fresh(item)
            self.assertFalse(item.is_done)
            self.assertEqual(item.last_done_at, at(9))
        self.assertEqual(self.points(), 1)  # last week's point stays

    def test_unplanned_item_cannot_be_ticked(self):
        item = self.item(weekday=None)
        with self.on(at(16)):
            self.assertFalse(item.tick(self.user))

    def test_manager_done_matches_is_done(self):
        monday = self.item(MONDAY)
        wednesday = self.item(WEDNESDAY)
        unplanned = self.item(weekday=None)
        with self.on(at(16)):
            monday.tick(self.user)
        with self.on(at(18)):
            done = set(WorkoutItem.objects.done().filter(task=self.workout).values_list("pk", flat=True))
            self.assertEqual(done, {monday.pk})
            for item in (monday, wednesday, unplanned):
                self.assertEqual(self.fresh(item).is_done, item.pk in done)


class WorkoutUrgencyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        user = get_user_model().objects.create_user("recruit", password="x")
        cls.workout = create_personal_unit(user).tasks.get(type=TaskType.WORKOUT)
        cls.exercise = Exercise.objects.create(name="Test plank", owner=user)

    def plan(self, weekday, **fields):
        return WorkoutItem.objects.create(
            task=self.workout, exercise=self.exercise, name="Test plank",
            weekday=weekday, **fields,
        )

    def is_open(self):
        return with_urgency(Task.objects.filter(pk=self.workout.pk)).get().has_open_workout

    def today(self):
        return timezone.localdate().weekday()

    def test_unticked_exercise_today_needs_action(self):
        self.plan(self.today())
        self.assertTrue(self.is_open())

    def test_ticked_today_is_calm(self):
        self.plan(self.today(), last_done_at=timezone.now())
        self.assertFalse(self.is_open())

    def test_other_days_are_calm(self):
        self.plan((self.today() + 1) % 7)
        self.plan((self.today() - 1) % 7)
        self.assertFalse(self.is_open())

    def test_ticked_last_week_needs_action_again(self):
        self.plan(self.today(), last_done_at=timezone.now() - timedelta(days=7))
        self.assertTrue(self.is_open())


class ShelvesTestCase(TaskTestCase):
    def setUp(self):
        self.groceries = self.singleton(TaskType.GROCERIES)
        self.pantry = self.singleton(TaskType.PANTRY)

    def other_unit(self):
        stranger = User.objects.create_user("stranger", password="x")
        return create_personal_unit(stranger)

    def buy(self, name, quantity=""):
        return GroceryItem.objects.create(task=self.groceries, name=name, quantity=quantity)

    def product(self, name, quantity):
        return PantryItem.objects.create(task=self.pantry, name=name, quantity=quantity, threshold=0)

    def stock(self, name):
        return PantryItem.objects.get(task=self.pantry, name__iexact=name).quantity


class GroceryShelvingTests(ShelvesTestCase):
    def test_tick_creates_product_already_stocked(self):
        item = self.buy("Milk", "2")

        self.assertTrue(item.tick(self.user))

        product = PantryItem.objects.get(task=self.pantry)
        self.assertEqual((product.name, product.quantity, product.threshold), ("Milk", 2, 0))
        item.refresh_from_db()
        self.assertEqual(item.pantry_item, product)
        self.assertEqual(item.amount, 2)

    def test_new_product_does_not_add_a_second_grocery_item(self):
        self.buy("Milk").tick(self.user)

        self.assertEqual(GroceryItem.objects.filter(task=self.groceries).count(), 1)

    def test_tick_restocks_existing_product_case_insensitively(self):
        self.product("Milk", 1)

        self.buy("  mILK ", "2").tick(self.user)

        self.assertEqual(PantryItem.objects.filter(task=self.pantry).count(), 1)
        self.assertEqual(self.stock("milk"), 3)

    def test_amount_from_quantity(self):
        cases = {"6": 6, "2 kg": 1, "": 1, "a few": 1, "0": 1, "²": 1, "5000": 999}
        for quantity, expected in cases.items():
            with self.subTest(quantity=quantity):
                self.assertEqual(GroceryItem(quantity=quantity).amount_from_quantity, expected)

    def test_untick_takes_the_stock_back(self):
        self.product("Milk", 1)
        item = self.buy("milk", "2")
        item.tick(self.user)
        item.refresh_from_db()

        self.assertTrue(item.untick())

        self.assertEqual(self.stock("milk"), 1)

    def test_untick_new_product_leaves_it_empty_and_on_the_list(self):
        item = self.buy("Milk", "2")
        item.tick(self.user)
        item.refresh_from_db()

        item.untick()

        item.refresh_from_db()
        self.assertEqual(self.stock("milk"), 0)
        self.assertFalse(item.is_checked)
        self.assertTrue(item.is_linked)
        self.assertEqual(GroceryItem.objects.filter(task=self.groceries).count(), 1)

    def test_setting_off_leaves_the_pantry_alone(self):
        self.groceries.restocks_pantry = False
        self.groceries.save(update_fields=["restocks_pantry"])
        item = self.buy("Milk")

        self.assertTrue(item.tick(self.user))

        self.assertFalse(PantryItem.objects.filter(task=self.pantry).exists())
        item.refresh_from_db()
        self.assertFalse(item.is_linked)

    def test_linked_item_restocks_even_with_setting_off(self):
        self.groceries.restocks_pantry = False
        self.groceries.save(update_fields=["restocks_pantry"])
        product = self.product("Milk", 0)
        linked = GroceryItem.objects.get(pantry_item=product)

        linked.tick(self.user)

        self.assertEqual(self.stock("milk"), 1)

    def test_recurring_item_leaves_the_pantry_alone(self):
        item = GroceryItem.objects.create(task=self.groceries, name="Bread", frequency_days=2)

        self.assertTrue(item.tick(self.user))

        self.assertFalse(PantryItem.objects.filter(task=self.pantry).exists())

    def test_product_already_on_the_list_is_not_restocked_twice(self):
        product = self.product("Milk", 0)
        self.assertTrue(GroceryItem.objects.filter(pantry_item=product).exists())
        manual = self.buy("milk", "2")

        self.assertTrue(manual.tick(self.user))

        manual.refresh_from_db()
        self.assertFalse(manual.is_linked)
        self.assertEqual(self.stock("milk"), 0)


class PantryUniqueNameTests(ShelvesTestCase):
    def test_same_name_different_case_is_rejected_by_the_database(self):
        self.product("Milk", 1)

        with self.assertRaises(IntegrityError), transaction.atomic():
            self.product("MILK", 1)

    def test_same_name_in_another_pantry_is_allowed(self):
        other_pantry = self.other_unit().tasks.get(type=TaskType.PANTRY)

        self.product("Milk", 1)
        PantryItem.objects.create(task=other_pantry, name="Milk", quantity=1, threshold=0)

        self.assertEqual(PantryItem.objects.filter(name="Milk").count(), 2)


class ShelvesViewTests(ShelvesTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def test_adding_a_duplicate_product_shows_a_message(self):
        self.product("Milk", 1)

        response = self.client.post(
            reverse("add-item", args=[self.pantry.pk]),
            {"name": "milk", "quantity": "0", "threshold": ""},
        )

        self.assertEqual(PantryItem.objects.filter(task=self.pantry).count(), 1)
        messages = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertIn("Milk is already on the shelves (1 in stock).", messages)

    def test_adding_a_new_product_still_works(self):
        self.client.post(
            reverse("add-item", args=[self.pantry.pk]),
            {"name": "Eggs", "quantity": "6", "threshold": ""},
        )

        self.assertEqual(self.stock("eggs"), 6)

    def test_toggle_view_shelves_the_purchase(self):
        item = self.buy("Milk", "2")

        self.client.post(reverse("toggle-item", args=[self.groceries.pk, item.pk]))

        self.assertEqual(self.stock("milk"), 2)

    def test_set_restock_turns_the_setting_off_and_on(self):
        url = reverse("set-restock", args=[self.groceries.pk])

        self.client.post(url)
        self.groceries.refresh_from_db()
        self.assertFalse(self.groceries.restocks_pantry)

        self.client.post(url, {"restocks_pantry": "on"})
        self.groceries.refresh_from_db()
        self.assertTrue(self.groceries.restocks_pantry)

    def test_set_restock_on_the_pantry_is_404(self):
        response = self.client.post(reverse("set-restock", args=[self.pantry.pk]))

        self.assertEqual(response.status_code, 404)

    def test_set_restock_on_someone_elses_list_is_404(self):
        other_groceries = self.other_unit().tasks.get(type=TaskType.GROCERIES)

        response = self.client.post(reverse("set-restock", args=[other_groceries.pk]))

        self.assertEqual(response.status_code, 404)
        other_groceries.refresh_from_db()
        self.assertTrue(other_groceries.restocks_pantry)


class GroceryDuplicateTests(ShelvesTestCase):
    def waiting(self, name="milk"):
        return GroceryItem.objects.filter(task=self.groceries, name__iexact=name, is_checked=False)

    def test_running_low_links_the_hand_added_item_instead_of_adding_another(self):
        milk = self.product("Milk", 1)
        manual = self.buy("Milk")

        milk.adjust(-1)

        self.assertEqual(self.waiting().count(), 1)
        manual.refresh_from_db()
        self.assertEqual(manual.pantry_item, milk)

    def test_buying_the_adopted_item_restocks_the_shelf(self):
        milk = self.product("Milk", 1)
        manual = self.buy("milk")
        milk.adjust(-1)
        manual.refresh_from_db()

        manual.tick(self.user)

        self.assertEqual(self.stock("milk"), 1)
        self.assertEqual(self.waiting().count(), 0)

    def test_adopted_item_keeps_the_amount_typed_by_hand(self):
        milk = self.product("Milk", 1)
        manual = self.buy("Milk", "4")

        milk.adjust(-1)

        manual.refresh_from_db()
        self.assertEqual(manual.amount, 4)

    def test_adopted_item_without_a_number_gets_the_restock_amount(self):
        milk = PantryItem.objects.create(task=self.pantry, name="Milk", quantity=3, threshold=2)
        manual = self.buy("Milk")

        milk.adjust(-1)

        manual.refresh_from_db()
        self.assertEqual(manual.amount, milk.restock_amount)

    def test_old_bought_line_hands_its_link_to_the_waiting_one(self):
        milk = self.product("Milk", 0)
        old = GroceryItem.objects.get(pantry_item=milk)
        old.tick(self.user)
        manual = self.buy("Milk")

        milk.refresh_from_db()
        milk.adjust(-1)

        old.refresh_from_db()
        manual.refresh_from_db()
        self.assertTrue(old.is_checked)
        self.assertIsNone(old.pantry_item)
        self.assertEqual(manual.pantry_item, milk)
        self.assertEqual(self.waiting().count(), 1)
        self.assertEqual(self.points(self.user), 1)

    def test_bought_hand_added_item_is_not_adopted(self):
        self.groceries.restocks_pantry = False
        self.groceries.save(update_fields=["restocks_pantry"])
        milk = self.product("Milk", 1)
        manual = self.buy("Milk")
        manual.tick(self.user)

        milk.adjust(-1)

        manual.refresh_from_db()
        self.assertIsNone(manual.pantry_item)
        self.assertEqual(self.waiting().count(), 1)

    def test_other_names_are_not_adopted(self):
        milk = self.product("Milk", 1)
        self.buy("Oat milk")

        milk.adjust(-1)

        self.assertEqual(GroceryItem.objects.filter(pantry_item=milk, name="Milk").count(), 1)


class GroceryDuplicateFormTests(ShelvesTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def add(self, name):
        return self.client.post(
            reverse("add-item", args=[self.groceries.pk]),
            {"name": name, "quantity": "", "frequency_days": ""},
        )

    def test_adding_a_name_already_waiting_shows_a_message(self):
        self.buy("Milk")

        response = self.add("mILK")

        self.assertEqual(GroceryItem.objects.filter(task=self.groceries).count(), 1)
        messages = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertIn("Milk is already on the list.", messages)

    def test_a_product_put_on_the_list_by_the_pantry_counts(self):
        self.product("Milk", 0)

        self.add("Milk")

        self.assertEqual(GroceryItem.objects.filter(task=self.groceries).count(), 1)

    def test_a_bought_item_does_not_block_buying_again(self):
        self.buy("Milk").tick(self.user)

        self.add("Milk")

        self.assertEqual(GroceryItem.objects.filter(task=self.groceries, is_checked=False).count(), 1)

    def test_a_resting_recurring_item_does_not_block(self):
        GroceryItem.objects.create(
            task=self.groceries, name="Coffee", frequency_days=7, last_done_at=timezone.now(),
        )

        self.add("Coffee")

        self.assertEqual(GroceryItem.objects.filter(task=self.groceries, name="Coffee").count(), 2)

    def test_fetch_response_flags_a_refusal(self):
        self.buy("Milk")

        response = self.client.post(
            reverse("add-item", args=[self.groceries.pk]),
            {"name": "Milk", "quantity": "", "frequency_days": ""},
            headers={"x-requested-with": "fetch"},
        )

        self.assertEqual(response["X-Has-Messages"], "1")

    def test_fetch_response_without_a_message_is_not_flagged(self):
        response = self.client.post(
            reverse("add-item", args=[self.groceries.pk]),
            {"name": "Milk", "quantity": "", "frequency_days": ""},
            headers={"x-requested-with": "fetch"},
        )

        self.assertNotIn("X-Has-Messages", response)

    def test_the_same_name_on_another_units_list_does_not_block(self):
        other_list = self.other_unit().tasks.get(type=TaskType.GROCERIES)
        GroceryItem.objects.create(task=other_list, name="Milk")

        self.add("Milk")

        self.assertTrue(GroceryItem.objects.filter(task=self.groceries, name="Milk").exists())


class RecurringShelfOverlapTests(ShelvesTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def add_grocery(self, name, every=""):
        return self.client.post(
            reverse("add-item", args=[self.groceries.pk]),
            {"name": name, "quantity": "", "frequency_days": every},
        )

    def add_product(self, name):
        return self.client.post(
            reverse("add-item", args=[self.pantry.pk]),
            {"name": name, "quantity": "3", "threshold": ""},
        )

    def notes(self, response):
        return [str(m) for m in get_messages(response.wsgi_request) if m.level_tag == "info"]

    def test_recurring_item_named_like_a_shelf_product_gets_a_note(self):
        self.product("Milk", 3)

        response = self.add_grocery("milk", every="7")

        self.assertTrue(GroceryItem.objects.filter(task=self.groceries, name="milk").exists())
        notes = self.notes(response)
        self.assertEqual(len(notes), 1)
        self.assertIn("Milk is also on the shelves. Buying it every 7 days won't restock", notes[0])

    def test_shelf_product_named_like_a_recurring_item_gets_a_note(self):
        GroceryItem.objects.create(task=self.groceries, name="Milk", frequency_days=7)

        response = self.add_product("MILK")

        self.assertEqual(self.stock("milk"), 3)
        notes = self.notes(response)
        self.assertEqual(len(notes), 1)
        self.assertIn("Milk is also bought every 7 days", notes[0])

    def test_one_off_item_gets_no_note(self):
        self.product("Milk", 3)

        self.assertEqual(self.notes(self.add_grocery("Milk")), [])

    def test_different_names_get_no_note(self):
        self.product("Milk", 3)

        self.assertEqual(self.notes(self.add_grocery("Oat milk", every="7")), [])

    def test_another_units_shelves_get_no_note(self):
        other_pantry = self.other_unit().tasks.get(type=TaskType.PANTRY)
        PantryItem.objects.create(task=other_pantry, name="Milk", quantity=3, threshold=0)

        self.assertEqual(self.notes(self.add_grocery("Milk", every="7")), [])


class PantryOutOfStockTests(ShelvesTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def supply(self):
        return self.client.get(reverse("deploy-location", args=["supply"]))

    def test_products_at_zero_are_split_from_the_shelves(self):
        self.product("Milk", 2)
        self.product("Eggs", 0)

        context = get_item_context(self.pantry)

        self.assertEqual([item.name for item in context["in_stock"]], ["Milk"])
        self.assertEqual([item.name for item in context["out_of_stock"]], ["Eggs"])
        self.assertEqual(context["items_total"], 2)

    def test_out_of_stock_section_is_folded_with_its_count(self):
        self.product("Milk", 2)
        self.product("Eggs", 0)
        self.product("Rice", 0)

        response = self.supply()

        self.assertContains(response, '<details class="items-out">', html=False)
        self.assertContains(response, "Out of stock (2)")

    def test_mission_page_shows_the_section_too(self):
        self.product("Eggs", 0)

        response = self.client.get(reverse("details-task", args=[self.pantry.pk]))

        self.assertContains(response, "Out of stock (1)")

    def test_no_section_when_everything_is_in_stock(self):
        self.product("Milk", 2)

        self.assertNotContains(self.supply(), "Out of stock")

    def test_empty_shelf_says_so_when_everything_ran_out(self):
        self.product("Milk", 0)

        response = self.supply()

        self.assertContains(response, "Nothing in stock")
        self.assertContains(response, "Out of stock (1)")

    def test_more_products_do_not_mean_more_queries(self):
        self.product("Milk", 0)
        with CaptureQueriesContext(connection) as one:
            self.supply()

        for index in range(10):
            self.product(f"Product {index}", index % 2)
        with CaptureQueriesContext(connection) as eleven:
            self.supply()

        self.assertEqual(len(one), len(eleven), "each product row should not query its grocery line")


class StoreModelTests(ShelvesTestCase):
    def test_new_stores_go_to_the_end(self):
        first = Store.objects.create(task=self.groceries, name="Carrefour")
        second = Store.objects.create(task=self.groceries, name="Lidl")

        self.assertEqual((first.position, second.position), (0, 1))
        self.assertEqual(list(self.groceries.stores.all()), [first, second])

    def test_names_are_unique_per_list_ignoring_case(self):
        Store.objects.create(task=self.groceries, name="Lidl")

        with self.assertRaises(IntegrityError), transaction.atomic():
            Store.objects.create(task=self.groceries, name="LIDL")

    def test_next_colour_skips_the_colours_in_use(self):
        Store.objects.create(task=self.groceries, name="Carrefour", colour=Store.Colour.BLUE)

        self.assertEqual(Store.next_colour(self.groceries.stores.all()), Store.Colour.TEAL)

    def test_deleting_a_store_keeps_its_items(self):
        lidl = Store.objects.create(task=self.groceries, name="Lidl")
        cheese = GroceryItem.objects.create(task=self.groceries, name="Cheese", store=lidl)

        lidl.delete()

        cheese.refresh_from_db()
        self.assertIsNone(cheese.store)


class StoreGroupsTests(ShelvesTestCase):
    def names(self, groups):
        return [(group["store"].name if group["store"] else None, [item.name for item in group["items"]])
                for group in groups]

    def test_without_stores_there_is_one_unnamed_group(self):
        self.buy("Milk")

        groups = store_groups(list(GroceryItem.objects.filter(task=self.groceries)), [])

        self.assertEqual(self.names(groups), [(None, ["Milk"])])

    def test_groups_follow_the_stores_order_then_anywhere(self):
        carrefour = Store.objects.create(task=self.groceries, name="Carrefour")
        lidl = Store.objects.create(task=self.groceries, name="Lidl")
        GroceryItem.objects.create(task=self.groceries, name="Cheese", store=lidl)
        GroceryItem.objects.create(task=self.groceries, name="Coffee", store=carrefour)
        self.buy("Milk")

        groups = store_groups(list(GroceryItem.objects.filter(task=self.groceries)), [carrefour, lidl])

        self.assertEqual(self.names(groups), [("Carrefour", ["Coffee"]), ("Lidl", ["Cheese"]), (None, ["Milk"])])

    def test_stores_with_nothing_to_buy_get_no_group(self):
        carrefour = Store.objects.create(task=self.groceries, name="Carrefour")
        self.buy("Milk")

        groups = store_groups(list(GroceryItem.objects.filter(task=self.groceries)), [carrefour])

        self.assertEqual(self.names(groups), [(None, ["Milk"])])

    def test_resting_recurring_items_stay_in_their_own_section(self):
        lidl = Store.objects.create(task=self.groceries, name="Lidl")
        GroceryItem.objects.create(
            task=self.groceries, name="Coffee", store=lidl, frequency_days=7, last_done_at=timezone.now(),
        )

        groups = store_groups(list(GroceryItem.objects.filter(task=self.groceries)), [lidl])

        self.assertEqual(groups, [])


class StoreFormTests(ShelvesTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.lidl = Store.objects.create(task=self.groceries, name="Lidl")

    def add(self, name, store=""):
        return self.client.post(
            reverse("add-item", args=[self.groceries.pk]),
            {"name": name, "quantity": "", "frequency_days": "", "store": store},
        )

    def test_an_item_can_be_added_to_a_store(self):
        self.add("Cheese", store=self.lidl.pk)

        self.assertEqual(GroceryItem.objects.get(name="Cheese").store, self.lidl)

    def test_no_store_means_anywhere(self):
        self.add("Milk")

        self.assertIsNone(GroceryItem.objects.get(name="Milk").store)

    def test_another_lists_store_is_refused(self):
        other_list = self.other_unit().tasks.get(type=TaskType.GROCERIES)
        foreign = Store.objects.create(task=other_list, name="Their shop")

        self.add("Milk", store=foreign.pk)

        self.assertFalse(GroceryItem.objects.filter(name="Milk").exists())


class StoreViewTests(ShelvesTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def messages_of(self, response):
        return [str(m) for m in get_messages(response.wsgi_request)]

    def add(self, name, colour="blue", groceries=None):
        return self.client.post(
            reverse("add-store", args=[(groceries or self.groceries).pk]), {"name": name, "colour": colour},
        )

    def test_add_a_store(self):
        response = self.add("Carrefour", colour="green")

        self.assertRedirects(response, reverse("deploy-location", args=["supply"]))
        store = self.groceries.stores.get()
        self.assertEqual((store.name, store.colour), ("Carrefour", "green"))

    def test_a_duplicate_store_shows_a_message(self):
        self.add("Lidl")

        response = self.add("LIDL")

        self.assertEqual(self.groceries.stores.count(), 1)
        self.assertIn("There is already a store called LIDL.", self.messages_of(response))

    def test_edit_name_and_colour(self):
        store = Store.objects.create(task=self.groceries, name="Lidl")

        self.client.post(
            reverse("edit-store", args=[self.groceries.pk, store.pk]), {"name": "Lidl Asnières", "colour": "red"},
        )

        store.refresh_from_db()
        self.assertEqual((store.name, store.colour), ("Lidl Asnières", "red"))

    def test_keeping_the_same_name_is_not_a_duplicate(self):
        store = Store.objects.create(task=self.groceries, name="Lidl")

        response = self.client.post(
            reverse("edit-store", args=[self.groceries.pk, store.pk]), {"name": "Lidl", "colour": "pink"},
        )

        store.refresh_from_db()
        self.assertEqual(store.colour, "pink")
        self.assertEqual(self.messages_of(response), [])

    def test_delete_keeps_the_items_and_says_so(self):
        store = Store.objects.create(task=self.groceries, name="Lidl")
        cheese = GroceryItem.objects.create(task=self.groceries, name="Cheese", store=store)

        response = self.client.post(reverse("delete-store", args=[self.groceries.pk, store.pk]))

        self.assertFalse(Store.objects.filter(pk=store.pk).exists())
        cheese.refresh_from_db()
        self.assertIsNone(cheese.store)
        self.assertIn("Lidl removed. Its items can now be bought anywhere.", self.messages_of(response))

    def test_returns_to_the_page_it_came_from(self):
        details = reverse("details-task", args=[self.groceries.pk])

        response = self.client.post(
            reverse("add-store", args=[self.groceries.pk]), {"name": "Lidl", "colour": "blue", "next": details},
        )

        self.assertRedirects(response, details)

    def test_another_units_list_is_not_found(self):
        other_list = self.other_unit().tasks.get(type=TaskType.GROCERIES)

        self.assertEqual(self.add("Lidl", groceries=other_list).status_code, 404)
        self.assertFalse(other_list.stores.exists())

    def test_a_store_is_looked_up_through_its_list(self):
        other_list = self.other_unit().tasks.get(type=TaskType.GROCERIES)
        foreign = Store.objects.create(task=other_list, name="Their shop")

        response = self.client.post(reverse("delete-store", args=[self.groceries.pk, foreign.pk]))

        self.assertEqual(response.status_code, 404)
        self.assertTrue(Store.objects.filter(pk=foreign.pk).exists())

    def test_only_shopping_lists_have_stores(self):
        response = self.client.post(reverse("add-store", args=[self.pantry.pk]), {"name": "Lidl", "colour": "blue"})

        self.assertEqual(response.status_code, 404)


class SupplyStoresPageTests(ShelvesTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def supply(self):
        return self.client.get(reverse("deploy-location", args=["supply"]))

    def test_without_stores_the_list_has_no_headers(self):
        self.buy("Milk")

        self.assertNotContains(self.supply(), 'class="item-group"')

    def test_the_list_is_grouped_under_store_headers(self):
        lidl = Store.objects.create(task=self.groceries, name="Lidl")
        GroceryItem.objects.create(task=self.groceries, name="Cheese", store=lidl)
        self.buy("Milk")

        response = self.supply()

        self.assertContains(response, f'<li class="item-group" style="--store: {lidl.hex}">', html=False)
        self.assertContains(response, '<span class="item-group-name">Anywhere</span>', html=False)

    def test_mission_page_is_grouped_too(self):
        lidl = Store.objects.create(task=self.groceries, name="Lidl")
        GroceryItem.objects.create(task=self.groceries, name="Cheese", store=lidl)

        response = self.client.get(reverse("details-task", args=[self.groceries.pk]))

        self.assertContains(response, '<span class="item-group-name">Lidl</span>', html=False)

    def test_restock_checkbox_shows_the_setting(self):
        checkbox = re.compile(r'<input type="checkbox" name="restocks_pantry"[^>]*>')

        def is_ticked():
            tag = checkbox.search(self.supply().content.decode()).group()
            return re.search(r"\bchecked\b", tag) is not None

        self.assertTrue(is_ticked())
        self.groceries.restocks_pantry = False
        self.groceries.save(update_fields=["restocks_pantry"])
        self.assertFalse(is_ticked())

    def test_more_stores_and_items_do_not_mean_more_queries(self):
        lidl = Store.objects.create(task=self.groceries, name="Lidl")
        GroceryItem.objects.create(task=self.groceries, name="Cheese", store=lidl)
        with CaptureQueriesContext(connection) as few:
            self.supply()

        for index in range(5):
            store = Store.objects.create(task=self.groceries, name=f"Store {index}")
            GroceryItem.objects.create(task=self.groceries, name=f"Item {index}", store=store)
        with CaptureQueriesContext(connection) as many:
            self.supply()

        self.assertEqual(len(few), len(many), "each store or item should not add a query")


class StoreChipsTests(ShelvesTestCase):
    def test_same_name_on_two_bases_is_one_chip(self):
        other_list = self.other_unit().tasks.get(type=TaskType.GROCERIES)
        mine = Store.objects.create(task=self.groceries, name="Lidl", colour=Store.Colour.TEAL)
        Store.objects.create(task=other_list, name="LIDL", colour=Store.Colour.RED)
        Store.objects.create(task=self.groceries, name="Carrefour")

        chips = store_chips(Store.objects.order_by("pk"))

        self.assertEqual([chip["key"] for chip in chips], ["carrefour", "lidl"])
        lidl = chips[1]
        self.assertEqual((lidl["name"], lidl["hex"]), ("Lidl", mine.hex))


class ShoppingRunStoreTests(TaskTestCase):
    def setUp(self):
        self.client.force_login(self.user)
        self.mine = self.singleton(TaskType.GROCERIES)
        self.family = create_unit(name="Family", commander=self.user)
        self.theirs = self.singleton(TaskType.GROCERIES, unit=self.family)
        self.lidl = Store.objects.create(task=self.mine, name="Lidl")
        self.family_lidl = Store.objects.create(task=self.theirs, name="LIDL")
        self.monoprix = Store.objects.create(task=self.theirs, name="Monoprix")
        GroceryItem.objects.create(task=self.mine, name="Cheese", store=self.lidl)
        GroceryItem.objects.create(task=self.theirs, name="Butter", store=self.family_lidl)
        GroceryItem.objects.create(task=self.theirs, name="Wine", store=self.monoprix)
        GroceryItem.objects.create(task=self.mine, name="Milk")

    def shopping_run(self, store=None):
        url = reverse("shopping-run") + (f"?store={store}" if store else "")
        return self.client.get(url)

    def names(self, response):
        return sorted(item.name for item in response.context["items"])

    def test_logged_out_visitors_are_sent_to_log_in(self):
        self.client.logout()

        response = self.shopping_run("lidl")

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response.url)

    def test_chips_cover_every_base_once_per_name(self):
        chips = self.shopping_run().context["chips"]

        self.assertEqual([chip["key"] for chip in chips], ["lidl", "monoprix"])

    def test_a_store_shows_its_items_from_every_base_and_anywhere(self):
        response = self.shopping_run("lidl")

        self.assertEqual(self.names(response), ["Butter", "Cheese", "Milk"])
        self.assertEqual(response.context["current_store"]["key"], "lidl")

    def test_without_a_store_everything_shows(self):
        self.assertEqual(self.names(self.shopping_run()), ["Butter", "Cheese", "Milk", "Wine"])

    def test_an_unknown_store_shows_everything(self):
        response = self.shopping_run("nowhere")

        self.assertIsNone(response.context["current_store"])
        self.assertEqual(len(self.names(response)), 4)

    def test_other_peoples_stores_are_not_chips(self):
        stranger = User.objects.create_user("stranger", password="x")
        their_list = create_personal_unit(stranger).tasks.get(type=TaskType.GROCERIES)
        Store.objects.create(task=their_list, name="Secret shop")

        keys = [chip["key"] for chip in self.shopping_run().context["chips"]]

        self.assertNotIn("secret shop", keys)

    def test_ticking_returns_to_the_filtered_run(self):
        response = self.shopping_run("lidl")

        self.assertEqual(response.context["next_url"], reverse("shopping-run") + "?store=lidl")

    def test_more_stores_and_items_do_not_mean_more_queries(self):
        with CaptureQueriesContext(connection) as few:
            self.shopping_run("lidl")

        for index in range(5):
            store = Store.objects.create(task=self.theirs, name=f"Shop {index}")
            GroceryItem.objects.create(task=self.theirs, name=f"Thing {index}", store=store)
        with CaptureQueriesContext(connection) as many:
            self.shopping_run("lidl")

        self.assertEqual(len(few), len(many), "each store or item should not add a query")


class SortStoresTests(ShelvesTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse("sort-stores", args=[self.groceries.pk])
        self.lidl = Store.objects.create(task=self.groceries, name="Lidl")
        self.carrefour = Store.objects.create(task=self.groceries, name="Carrefour")

    def post(self, rows, **extra):
        data = {
            "form-TOTAL_FORMS": str(len(rows)),
            "form-INITIAL_FORMS": str(len(rows)),
        }
        for index, (item, store) in enumerate(rows):
            data[f"form-{index}-item"] = str(item.pk)
            data[f"form-{index}-store"] = "" if store is None else str(store.pk)
        data.update(extra)
        return self.client.post(self.url, data)

    def listed(self, response):
        return [form.grocery.name for form in response.context["formset"]]

    def test_lists_what_is_still_to_buy_including_resting_items(self):
        self.buy("Milk")
        self.buy("Bread").tick(self.user)
        GroceryItem.objects.create(
            task=self.groceries, name="Coffee", frequency_days=7, last_done_at=timezone.now(),
        )

        self.assertEqual(self.listed(self.client.get(self.url)), ["Coffee", "Milk"])

    def test_saving_moves_items_and_says_how_many(self):
        milk = self.buy("Milk")
        cheese = GroceryItem.objects.create(task=self.groceries, name="Cheese", store=self.lidl)

        response = self.post([(milk, self.carrefour), (cheese, None)])

        milk.refresh_from_db()
        cheese.refresh_from_db()
        self.assertEqual((milk.store, cheese.store), (self.carrefour, None))
        self.assertIn("2 items sorted.", [str(m) for m in get_messages(response.wsgi_request)])
        self.assertRedirects(response, reverse("deploy-location", args=["supply"]))

    def test_saving_without_changes_says_so(self):
        milk = self.buy("Milk")

        response = self.post([(milk, None)])

        self.assertIn("Nothing changed.", [str(m) for m in get_messages(response.wsgi_request)])

    def test_another_lists_store_is_refused(self):
        milk = self.buy("Milk")
        other_list = self.other_unit().tasks.get(type=TaskType.GROCERIES)
        foreign = Store.objects.create(task=other_list, name="Their shop")

        response = self.post([(milk, foreign)])

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["formset"].errors[0])
        milk.refresh_from_db()
        self.assertIsNone(milk.store)

    def test_another_lists_item_is_left_alone(self):
        milk = self.buy("Milk")
        other_list = self.other_unit().tasks.get(type=TaskType.GROCERIES)
        theirs = GroceryItem.objects.create(task=other_list, name="Their milk")

        self.post([(milk, self.lidl), (theirs, self.lidl)])

        theirs.refresh_from_db()
        self.assertIsNone(theirs.store_id)
        milk.refresh_from_db()
        self.assertEqual(milk.store, self.lidl)

    def test_returns_to_a_safe_next_only(self):
        milk = self.buy("Milk")
        details = reverse("details-task", args=[self.groceries.pk])

        self.assertRedirects(self.post([(milk, None)], next=details), details)
        response = self.post([(milk, None)], next="https://evil.example/")
        self.assertRedirects(response, reverse("deploy-location", args=["supply"]))

    def test_another_units_list_is_not_found(self):
        other_list = self.other_unit().tasks.get(type=TaskType.GROCERIES)

        response = self.client.get(reverse("sort-stores", args=[other_list.pk]))

        self.assertEqual(response.status_code, 404)

    def test_more_rows_do_not_mean_more_queries(self):
        self.buy("Milk")
        with CaptureQueriesContext(connection) as few:
            self.client.get(self.url)

        for index in range(10):
            self.buy(f"Item {index}")
        with CaptureQueriesContext(connection) as many:
            self.client.get(self.url)

        self.assertEqual(len(few), len(many), "each row's dropdown should not query the stores")

    def test_supply_links_here_once_there_are_stores(self):
        response = self.client.get(reverse("deploy-location", args=["supply"]))

        self.assertContains(response, self.url)


class DialogOpenerTests(TaskTestCase):
    """Every button that opens a dialog must name a dialog that is on the page."""

    def assert_openers_match(self, url):
        html = self.client.get(url).content.decode()
        openers = set(re.findall(r'data-dialog="([^"]+)"', html))
        dialogs = set(re.findall(r'<dialog id="([^"]+)"', html))
        self.assertTrue(openers, f"no dialog buttons on {url}")
        self.assertEqual(openers - dialogs, set(), f"buttons on {url} open dialogs that don't exist")

    def test_supply(self):
        Store.objects.create(task=self.singleton(TaskType.GROCERIES), name="Lidl")
        self.client.force_login(self.user)

        self.assert_openers_match(reverse("deploy-location", args=["supply"]))

    def test_barracks(self):
        self.client.force_login(self.user)

        self.assert_openers_match(reverse("deploy-location", args=["barracks"]))


class WorkoutFormTests(TaskTestCase):
    def setUp(self):
        self.client.force_login(self.user)
        self.workout = self.singleton(TaskType.WORKOUT)

    def add(self, **data):
        data.setdefault("name", "Test plank")
        return self.client.post(reverse("add-item", args=[self.workout.pk]), data)

    def test_minutes_become_a_duration(self):
        self.add(minutes="20")
        item = WorkoutItem.objects.get(task=self.workout)
        self.assertEqual(item.duration, timedelta(minutes=20))
        self.assertEqual(item.minutes, 20)

    def test_minutes_are_optional(self):
        self.add(reps="3 × 10")
        self.assertIsNone(WorkoutItem.objects.get(task=self.workout).duration)


class RoomTestCase(TaskTestCase):
    """The operative's personal chore rota and its default rooms."""

    DEFAULTS = ["Kitchen", "Bathroom", "Bedroom", "Living room", "Outdoor"]

    def setUp(self):
        self.chores = self.singleton(TaskType.CHORES)
        self.kitchen = self.chores.rooms.get(name="Kitchen")

    def duty(self, name="sweep", room=None, **fields):
        return ChoreItem.objects.create(task=self.chores, name=name, room=room, **fields)

    def other_rota(self):
        stranger = User.objects.create_user("stranger", password="x")
        return create_personal_unit(stranger).tasks.get(type=TaskType.CHORES)


class RoomModelTests(RoomTestCase):
    def test_new_unit_gets_the_default_rooms_in_order(self):
        rooms = list(self.chores.rooms.values_list("name", "position"))
        self.assertEqual(rooms, [(name, i) for i, name in enumerate(self.DEFAULTS)])

    def test_group_unit_gets_the_default_rooms_too(self):
        family = create_unit(name="Family", commander=self.user)
        rota = self.singleton(TaskType.CHORES, unit=family)
        self.assertEqual(list(rota.rooms.values_list("name", flat=True)), self.DEFAULTS)

    def test_new_room_goes_to_the_end(self):
        office = Room.objects.create(task=self.chores, name="Dad's office")
        self.assertEqual(office.position, len(self.DEFAULTS))

    def test_same_name_different_case_is_rejected_by_the_database(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Room.objects.create(task=self.chores, name="KITCHEN")

    def test_same_name_in_another_rota_is_allowed(self):
        self.assertTrue(self.other_rota().rooms.filter(name="Kitchen").exists())

    def test_deleting_a_room_moves_its_duties_to_general(self):
        dishes = self.duty("dishes", room=self.kitchen)
        self.kitchen.delete()
        dishes.refresh_from_db()
        self.assertIsNone(dishes.room)


class RoomCardsTests(RoomTestCase):
    def cards(self):
        return room_cards(self.chores, timezone.now())

    def card(self, label):
        return next(card for card in self.cards() if card["label"] == label)

    def test_rooms_in_order_then_general_last(self):
        cards = self.cards()
        self.assertEqual([str(c["label"]) for c in cards], self.DEFAULTS + ["General"])
        self.assertEqual([c["code"] for c in cards], ["RM-01", "RM-02", "RM-03", "RM-04", "RM-05", "GEN"])
        self.assertEqual(cards[-1]["key"], GENERAL)
        self.assertIsNone(cards[-1]["room"])

    def test_duties_without_a_room_are_in_general(self):
        sweep = self.duty("sweep")
        self.assertEqual(self.cards()[-1]["duties"], [sweep])

    def test_counts_and_due_duties_first(self):
        done = self.duty("fix shelf", room=self.kitchen, is_checked=True)
        due = self.duty("dishes", room=self.kitchen, frequency_days=1)
        kitchen = self.card("Kitchen")
        self.assertEqual((kitchen["due"], kitchen["total"]), (1, 2))
        self.assertEqual(kitchen["duties"], [due, done])

    def test_resting_duty_knows_when_it_is_due_again(self):
        now = timezone.now()
        self.duty("fridge", room=self.kitchen, frequency_days=7, last_done_at=now - timedelta(days=2))
        [fridge] = room_cards(self.chores, now)[0]["duties"]
        self.assertEqual(fridge.due_in_days, 5)

    def test_due_duty_has_no_countdown(self):
        self.duty("dishes", room=self.kitchen, frequency_days=1)
        [dishes] = self.card("Kitchen")["duties"]
        self.assertIsNone(dishes.due_in_days)

    def test_two_queries_whatever_the_number_of_rooms(self):
        for i in range(3):
            room = Room.objects.create(task=self.chores, name=f"Bedroom {i + 2}")
            self.duty(f"duty {i}", room=room)
        with self.assertNumQueries(2):
            self.cards()


class ChoreFormRoomTests(RoomTestCase):
    def form(self, room):
        return ChoreItemForm({"name": "sweep", "room": room}, instance=ChoreItem(task=self.chores))

    def test_accepts_its_own_room(self):
        form = self.form(self.kitchen.pk)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["room"], self.kitchen)

    def test_empty_room_means_general(self):
        form = self.form("")
        self.assertTrue(form.is_valid(), form.errors)
        self.assertIsNone(form.cleaned_data["room"])

    def test_rejects_another_units_room(self):
        their_kitchen = self.other_rota().rooms.get(name="Kitchen")
        form = self.form(their_kitchen.pk)
        self.assertFalse(form.is_valid())
        self.assertIn("room", form.errors)


class RoomViewTests(RoomTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def messages_of(self, response):
        return [str(m) for m in get_messages(response.wsgi_request)]

    def add(self, name, rota=None):
        return self.client.post(reverse("add-room", args=[(rota or self.chores).pk]), {"name": name})

    def rename(self, room, name, rota=None):
        return self.client.post(
            reverse("rename-room", args=[(rota or self.chores).pk, room.pk]), {"name": name},
        )

    def delete(self, room, rota=None):
        return self.client.post(reverse("delete-room", args=[(rota or self.chores).pk, room.pk]))

    def test_add_a_room(self):
        response = self.add("Dad's office")
        self.assertRedirects(response, reverse("deploy-location", args=["barracks"]))
        self.assertEqual(self.chores.rooms.last().name, "Dad's office")

    def test_adding_a_duplicate_room_shows_a_message(self):
        response = self.add("KITCHEN")
        self.assertEqual(self.chores.rooms.count(), len(self.DEFAULTS))
        self.assertIn("There is already a room called KITCHEN.", self.messages_of(response))

    def test_rename_a_room(self):
        self.rename(self.kitchen, "Mess hall")
        self.kitchen.refresh_from_db()
        self.assertEqual(self.kitchen.name, "Mess hall")

    def test_changing_only_the_case_of_its_own_name_is_allowed(self):
        self.rename(self.kitchen, "KITCHEN")
        self.kitchen.refresh_from_db()
        self.assertEqual(self.kitchen.name, "KITCHEN")

    def test_renaming_to_another_rooms_name_is_refused(self):
        response = self.rename(self.kitchen, "bathroom")
        self.kitchen.refresh_from_db()
        self.assertEqual(self.kitchen.name, "Kitchen")
        self.assertIn("There is already a room called bathroom.", self.messages_of(response))

    def test_delete_a_room_keeps_its_duties(self):
        dishes = self.duty("dishes", room=self.kitchen)
        response = self.delete(self.kitchen)
        self.assertFalse(Room.objects.filter(pk=self.kitchen.pk).exists())
        dishes.refresh_from_db()
        self.assertIsNone(dishes.room)
        self.assertIn("Kitchen removed. Its duties moved to General.", self.messages_of(response))

    def test_someone_elses_rota_is_404(self):
        rota = self.other_rota()
        their_kitchen = rota.rooms.get(name="Kitchen")
        for response in (self.add("Mine now", rota), self.rename(their_kitchen, "Mine", rota),
                         self.delete(their_kitchen, rota)):
            with self.subTest(url=response.wsgi_request.path):
                self.assertEqual(response.status_code, 404)
        their_kitchen.refresh_from_db()
        self.assertEqual(their_kitchen.name, "Kitchen")
        self.assertEqual(rota.rooms.count(), len(self.DEFAULTS))

    def test_another_rotas_room_through_my_rota_is_404(self):
        their_kitchen = self.other_rota().rooms.get(name="Kitchen")
        self.assertEqual(self.delete(their_kitchen).status_code, 404)
        self.assertTrue(Room.objects.filter(pk=their_kitchen.pk).exists())

    def test_get_is_not_allowed(self):
        response = self.client.get(reverse("add-room", args=[self.chores.pk]))
        self.assertEqual(response.status_code, 405)

    def test_unsafe_next_is_ignored(self):
        response = self.client.post(
            reverse("add-room", args=[self.chores.pk]),
            {"name": "Attic", "next": "https://evil.example/"},
        )
        self.assertRedirects(response, reverse("deploy-location", args=["barracks"]))

    def test_add_duty_into_a_room(self):
        self.client.post(reverse("add-item", args=[self.chores.pk]),
                         {"name": "dishes", "room": self.kitchen.pk})
        self.assertEqual(ChoreItem.objects.get(task=self.chores).room, self.kitchen)

    def test_barracks_shows_one_card_per_room_plus_general(self):
        Room.objects.create(task=self.chores, name="Stacey's bedroom")
        response = self.client.get(reverse("deploy-location", args=["barracks"]))
        self.assertEqual(len(response.context["cards"]), len(self.DEFAULTS) + 2)
        self.assertContains(response, "Stacey&#x27;s bedroom")


