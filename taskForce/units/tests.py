from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from taskForce.accounts.tests import PASSWORD
from taskForce.budget.models import Spending
from taskForce.tasks.models import TaskType, ChoreItem, GroceryItem, PantryItem, Room, Store
from taskForce.tasks.transfer import transfer_options, CHORES, SUPPLIES
from taskForce.units.forms import CreateUnitForm
from taskForce.units.services import create_personal_unit, create_unit
from taskForce.units.models import Unit, Membership

User = get_user_model()


class UnitCommandTests(TestCase):
    def setUp(self):
        self.commander = User.objects.create_user(username="cmd", password="x")
        self.operative = User.objects.create_user(username="op", password="x")
        create_personal_unit(self.commander)
        create_personal_unit(self.operative)

        self.unit = Unit.objects.create(name="Alpha")
        self.cmd_membership = Membership.objects.create(
            user=self.commander, unit=self.unit, role=Membership.Role.COMMANDER
        )
        self.op_membership = Membership.objects.create(
            user=self.operative, unit=self.unit, role=Membership.Role.OPERATIVE
        )

    def test_unit_cannot_have_two_commanders(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Membership.objects.filter(pk=self.op_membership.pk).update(
                    role=Membership.Role.COMMANDER,
                )

    def test_transfer_command_swaps_roles(self):
        self.client.force_login(self.commander)
        self.client.post(
            reverse("transfer-command", kwargs={
                "pk": self.unit.pk, "membership_pk": self.op_membership.pk
            })
        )

        self.cmd_membership.refresh_from_db()
        self.op_membership.refresh_from_db()
        self.assertEqual(self.cmd_membership.role, "operative")
        self.assertEqual(self.op_membership.role, "commander")

    def test_operative_cannot_transfer_command(self):
        self.client.force_login(self.operative)
        response = self.client.post(
            reverse("transfer-command", kwargs={
                "pk": self.unit.pk, "membership_pk": self.op_membership.pk
            })
        )

        self.assertEqual(response.status_code, 404)
        self.op_membership.refresh_from_db()
        self.assertEqual(self.op_membership.role, "operative")

    def test_operative_can_leave(self):
        self.client.force_login(self.operative)
        self.client.post(reverse("leave-unit", kwargs={"pk": self.unit.pk}))

        self.assertFalse(
            Membership.objects.filter(pk=self.op_membership.pk).exists()
        )


class LeaveUnitTests(TestCase):
    def setUp(self):
        self.cmd = User.objects.create_user(username="cmd", password=PASSWORD)
        self.op = User.objects.create_user(username="op", password=PASSWORD)
        create_personal_unit(self.cmd)
        create_personal_unit(self.op)
        self.family = create_unit(name="Family", commander=self.cmd)
        Membership.objects.create(user=self.op, unit=self.family, role=Membership.Role.OPERATIVE)

    def leave(self, user, unit):
        self.client.force_login(user)
        return self.client.post(reverse("leave-unit", kwargs={"pk": unit.pk}))

    def test_operative_can_leave(self):
        response = self.leave(self.op, self.family)

        self.assertRedirects(response, reverse("all-units"))
        self.assertFalse(self.family.memberships.filter(user=self.op).exists())

    def test_commander_is_redirected_with_a_message(self):
        response = self.leave(self.cmd, self.family)

        self.assertRedirects(response, reverse("details-unit", kwargs={"pk": self.family.pk}))
        self.assertTrue(self.family.memberships.filter(user=self.cmd).exists())

    def test_last_member_is_told_to_delete(self):
        solo = create_unit(name="Solo", commander=self.cmd)

        response = self.leave(self.cmd, solo)

        messages = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertIn("You are the last member. Delete the unit instead.", messages)

    def test_cannot_leave_personal_unit(self):
        response = self.leave(self.op, self.op.personal_unit)

        self.assertEqual(response.status_code, 404)


class PersonalUnitTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="owner", password="x")
        self.unit = create_personal_unit(self.owner)
        self.stranger = User.objects.create_user(username="stranger", password="x")
        create_personal_unit(self.stranger)

    def test_personal_unit_cannot_be_deleted(self):
        self.client.force_login(self.owner)
        response = self.client.post(reverse("delete-unit", kwargs={"pk": self.unit.pk}))

        self.assertEqual(response.status_code, 404)
        self.assertTrue(Unit.objects.filter(pk=self.unit.pk).exists())

    def test_personal_unit_cannot_be_joined(self):
        self.client.force_login(self.stranger)
        self.client.post(reverse("join-unit"), {"invite_code": self.unit.invite_code})

        self.assertFalse(
            Membership.objects.filter(user=self.stranger, unit=self.unit).exists()
        )


class CreateUnitViewTests(TestCase):
    def test_creates_group_unit_with_commander_singletons_and_switches_to_it(self):
        user = User.objects.create_user(username="cmd", password="x")
        create_personal_unit(user)
        self.client.force_login(user)

        self.client.post(reverse("create-unit"), {"name": "Family"})

        unit = Unit.objects.get(name="Family")
        self.assertIsNone(unit.personal_for)
        self.assertTrue(unit.memberships.filter(user=user, role=Membership.Role.COMMANDER).exists())
        self.assertEqual(
            set(unit.tasks.values_list("type", flat=True)),
            {TaskType.GROCERIES, TaskType.PANTRY, TaskType.CHORES},
        )
        user.avatar.refresh_from_db()
        self.assertEqual(user.avatar.active_unit, unit)


class SwitchUnitTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="op", password="x")
        self.stranger = User.objects.create_user(username="stranger", password="x")
        create_personal_unit(self.user)
        create_personal_unit(self.stranger)
        self.family = create_unit(name="Family", commander=self.user)
        self.client.force_login(self.user)

    def test_switch_to_own_unit(self):
        self.client.post(reverse("switch-unit", args=[self.family.pk]))
        self.user.avatar.refresh_from_db()
        self.assertEqual(self.user.avatar.active_unit, self.family)

    def test_cannot_switch_to_a_unit_you_are_not_in(self):
        other = create_unit(name="Elsewhere", commander=self.stranger)
        response = self.client.post(reverse("switch-unit", args=[other.pk]))
        self.assertEqual(response.status_code, 404)
        self.user.avatar.refresh_from_db()
        self.assertNotEqual(self.user.avatar.active_unit, other)


class InviteCodeTests(TestCase):
    def setUp(self):
        self.cmd = User.objects.create_user(username="cmd", password=PASSWORD)
        self.op = User.objects.create_user(username="op", password=PASSWORD)
        create_personal_unit(self.cmd)
        create_personal_unit(self.op)
        self.family = create_unit(name="Family", commander=self.cmd)
        self.op_membership = Membership.objects.create(
            user=self.op, unit=self.family, role=Membership.Role.OPERATIVE,
        )
        self.old_code = self.family.invite_code

    def post_as(self, user, name, data=None, **kwargs):
        self.client.force_login(user)
        return self.client.post(reverse(name, kwargs=kwargs), data or {})

    def test_commander_can_reset_code(self):
        self.post_as(self.cmd, "reset-invite-code", pk=self.family.pk)

        self.family.refresh_from_db()
        self.assertNotEqual(self.family.invite_code, self.old_code)

    def test_operative_cannot_reset_code(self):
        response = self.post_as(self.op, "reset-invite-code", pk=self.family.pk)

        self.assertEqual(response.status_code, 404)
        self.family.refresh_from_db()
        self.assertEqual(self.family.invite_code, self.old_code)

    def test_cannot_reset_personal_unit_code(self):
        response = self.post_as(self.cmd, "reset-invite-code", pk=self.cmd.personal_unit.pk)

        self.assertEqual(response.status_code, 404)

    def test_remove_with_reset_changes_code(self):
        self.post_as(
            self.cmd, "remove-member", {"reset_code": "on"},
            pk=self.family.pk, membership_pk=self.op_membership.pk,
        )

        self.family.refresh_from_db()
        self.assertFalse(self.family.memberships.filter(user=self.op).exists())
        self.assertNotEqual(self.family.invite_code, self.old_code)

    def test_remove_without_reset_keeps_code(self):
        self.post_as(
            self.cmd, "remove-member",
            pk=self.family.pk, membership_pk=self.op_membership.pk,
        )

        self.family.refresh_from_db()
        self.assertFalse(self.family.memberships.filter(user=self.op).exists())
        self.assertEqual(self.family.invite_code, self.old_code)


class UnitSettingsTests(TestCase):
    def setUp(self):
        self.cmd = User.objects.create_user(username="cmd", password=PASSWORD)
        self.op = User.objects.create_user(username="op", password=PASSWORD)
        self.outsider = User.objects.create_user(username="out", password=PASSWORD)
        for user in (self.cmd, self.op, self.outsider):
            create_personal_unit(user)
        self.family = create_unit(name="Family", commander=self.cmd)
        Membership.objects.create(user=self.op, unit=self.family, role=Membership.Role.OPERATIVE)
        self.url = reverse("unit-settings", kwargs={"pk": self.family.pk})

    def test_operative_sees_read_only_page(self):
        self.client.force_login(self.op)
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["is_commander"])

    def test_outsider_gets_404(self):
        self.client.force_login(self.outsider)

        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_commander_can_rename(self):
        self.client.force_login(self.cmd)
        response = self.client.post(self.url, {"name": "Clan"})

        self.assertRedirects(response, self.url)
        self.family.refresh_from_db()
        self.assertEqual(self.family.name, "Clan")

    def test_operative_cannot_rename(self):
        self.client.force_login(self.op)
        response = self.client.post(self.url, {"name": "Mutiny"})

        self.assertEqual(response.status_code, 404)
        self.family.refresh_from_db()
        self.assertEqual(self.family.name, "Family")

    def test_invalid_name_stays_on_settings_page(self):
        self.client.force_login(self.cmd)
        response = self.client.post(self.url, {"name": ""})

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "units/settings-unit.html")

    def test_personal_unit_can_be_renamed_and_has_no_invite(self):
        url = reverse("unit-settings", kwargs={"pk": self.cmd.personal_unit.pk})
        self.client.force_login(self.cmd)

        self.assertIsNone(self.client.get(url).context["invite_url"])
        self.client.post(url, {"name": "HQ"})
        self.cmd.personal_unit.refresh_from_db()
        self.assertEqual(self.cmd.personal_unit.name, "HQ")


class SettingsDialogTests(TestCase):
    def setUp(self):
        self.cmd = User.objects.create_user(username="cmd", password=PASSWORD)
        self.op = User.objects.create_user(username="op", password=PASSWORD)
        create_personal_unit(self.cmd)
        create_personal_unit(self.op)
        self.family = create_unit(name="Family", commander=self.cmd)
        self.op_membership = Membership.objects.create(
            user=self.op, unit=self.family, role=Membership.Role.OPERATIVE,
        )
        self.url = reverse("unit-settings", kwargs={"pk": self.family.pk})

    def test_commander_page_has_member_dialogs(self):
        self.client.force_login(self.cmd)
        response = self.client.get(self.url)

        self.assertContains(response, f'id="remove-{self.op_membership.pk}"')
        self.assertContains(response, f'id="transfer-{self.op_membership.pk}"')
        self.assertContains(response, 'id="delete-unit"')
        self.assertNotContains(response, 'id="leave-unit"')

    def test_operative_page_has_only_leave_dialog(self):
        self.client.force_login(self.op)
        response = self.client.get(self.url)

        self.assertContains(response, 'id="leave-unit"')
        self.assertNotContains(response, 'id="delete-unit"')
        self.assertNotContains(response, "<dialog id=\"remove-")

    def test_delete_unit_refuses_get(self):
        self.client.force_login(self.cmd)
        response = self.client.get(reverse("delete-unit", kwargs={"pk": self.family.pk}))

        self.assertEqual(response.status_code, 405)

    def test_delete_unit_by_post(self):
        self.client.force_login(self.cmd)
        self.client.post(reverse("delete-unit", kwargs={"pk": self.family.pk}))

        self.assertFalse(Unit.objects.filter(pk=self.family.pk).exists())


class BringMissionsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("operative", password="x")
        self.base = create_personal_unit(self.user)
        self.pantry = self.base.tasks.get(type=TaskType.PANTRY)
        self.groceries = self.base.tasks.get(type=TaskType.GROCERIES)
        self.chores = self.base.tasks.get(type=TaskType.CHORES)

    def form_unit(self, bring=(), name="Family"):
        return create_unit(name=name, commander=self.user, bring=bring)

    def mission(self, unit, task_type):
        return unit.tasks.get(type=task_type)

    def test_supplies_move_with_their_links(self):
        milk = PantryItem.objects.create(task=self.pantry, name="Milk", quantity=0, threshold=0)
        linked = GroceryItem.objects.get(pantry_item=milk)  # created because milk is low
        self.groceries.restocks_pantry = False
        self.groceries.save(update_fields=["restocks_pantry"])

        family = self.form_unit(bring=[SUPPLIES])

        milk.refresh_from_db()
        linked.refresh_from_db()
        self.assertEqual(milk.task, self.mission(family, TaskType.PANTRY))
        self.assertEqual(linked.task, self.mission(family, TaskType.GROCERIES))
        self.assertEqual(linked.pantry_item, milk)
        self.assertFalse(self.mission(family, TaskType.GROCERIES).restocks_pantry)
        self.assertFalse(PantryItem.objects.filter(task=self.pantry).exists())
        self.assertFalse(GroceryItem.objects.filter(task=self.groceries).exists())

    def test_stores_move_with_the_supplies(self):
        lidl = Store.objects.create(task=self.groceries, name="Lidl", colour=Store.Colour.RED)
        cheese = GroceryItem.objects.create(task=self.groceries, name="Cheese", store=lidl)

        family = self.form_unit(bring=[SUPPLIES])

        lidl.refresh_from_db()
        cheese.refresh_from_db()
        family_list = self.mission(family, TaskType.GROCERIES)
        self.assertEqual(lidl.task, family_list)
        self.assertEqual(cheese.store, lidl)
        self.assertFalse(Store.objects.filter(task=self.groceries).exists())

    def test_chores_move_with_their_rooms(self):
        office = Room.objects.create(task=self.chores, name="Dad's office")
        filing = ChoreItem.objects.create(task=self.chores, name="filing", room=office)

        family = self.form_unit(bring=[CHORES])

        rota = self.mission(family, TaskType.CHORES)
        filing.refresh_from_db()
        self.assertEqual((filing.task, filing.room), (rota, office))
        self.assertIn("Dad's office", rota.rooms.values_list("name", flat=True))
        self.assertEqual(rota.rooms.filter(name="Kitchen").count(), 1)
        self.assertEqual(
            list(self.chores.rooms.values_list("name", flat=True)),
            ["Kitchen", "Bathroom", "Bedroom", "Living room", "Outdoor"],
        )

    def test_bringing_nothing_leaves_the_base_alone(self):
        PantryItem.objects.create(task=self.pantry, name="Rice", quantity=3, threshold=0)
        ChoreItem.objects.create(task=self.chores, name="sweep")

        self.form_unit()

        self.assertEqual(PantryItem.objects.filter(task=self.pantry).count(), 1)
        self.assertEqual(ChoreItem.objects.filter(task=self.chores).count(), 1)

    def test_only_the_chosen_missions_move(self):
        PantryItem.objects.create(task=self.pantry, name="Rice", quantity=3, threshold=0)
        ChoreItem.objects.create(task=self.chores, name="sweep")

        self.form_unit(bring=[CHORES])

        self.assertEqual(PantryItem.objects.filter(task=self.pantry).count(), 1)
        self.assertFalse(ChoreItem.objects.filter(task=self.chores).exists())

    def test_spending_history_stays_on_the_lone_wolf_base(self):
        GroceryItem.objects.create(task=self.groceries, name="bread")
        spent = Spending.objects.create(unit=self.base, task=self.groceries, amount=Decimal("4.20"), added_by=self.user)

        self.form_unit(bring=[SUPPLIES])

        spent.refresh_from_db()
        self.assertEqual((spent.unit, spent.task), (self.base, self.groceries))

    def test_a_failed_move_creates_no_unit(self):
        ChoreItem.objects.create(task=self.chores, name="sweep")
        with patch("taskForce.tasks.transfer.move_chores", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.form_unit(bring=[CHORES])
        self.assertFalse(Unit.objects.filter(name="Family").exists())
        self.assertEqual(ChoreItem.objects.filter(task=self.chores).count(), 1)

    def test_a_personal_base_cannot_bring_missions(self):
        with self.assertRaises(ValueError):
            create_unit(name="x", commander=self.user, personal=True, bring=[CHORES])


class BringMissionsFormTests(BringMissionsTests):
    def form(self, data=None):
        return CreateUnitForm(data, user=self.user)

    def test_empty_missions_are_not_offered(self):
        self.assertNotIn("bring", self.form().fields)

    def test_missions_with_something_in_them_are_offered(self):
        ChoreItem.objects.create(task=self.chores, name="sweep")
        self.assertEqual([key for key, _label in transfer_options(self.base)], [CHORES])

    def test_workouts_are_refused(self):
        ChoreItem.objects.create(task=self.chores, name="sweep")
        form = self.form({"name": "Gym crew", "bring": ["workouts"]})
        self.assertFalse(form.is_valid())
        self.assertIn("bring", form.errors)

    def test_third_unit_has_nothing_left_to_bring(self):
        ChoreItem.objects.create(task=self.chores, name="sweep")
        self.form_unit(bring=[CHORES])
        self.assertNotIn("bring", self.form().fields)

