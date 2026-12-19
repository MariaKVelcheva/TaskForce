from django.db import models, transaction
from django.db.models import F
from django.db.models.functions import Lower
from django.utils.translation import gettext_lazy as _

from taskForce.tasks.managers import PantryItemManager
from taskForce.tasks.models import TaskItem


class PantryItem(TaskItem):
    quantity = models.PositiveSmallIntegerField(
        default=0,
        verbose_name=_("in stock"),
    )

    threshold = models.PositiveSmallIntegerField(
        default=0,
        verbose_name=_("low at"),
        null=True,
        blank=True,
    )

    objects = PantryItemManager()

    @property
    def is_low(self):
        return self.threshold is not None and self.quantity <= self.threshold

    @property
    def restock_amount(self):
        return max(self.threshold + 1 - self.quantity, 1)

    def save(self, *args, **kwargs):
        created = self._state.adding
        super().save(*args, **kwargs)
        if created and self.is_low:
            self.put_on_list()

    def adjust(self, delta):
        with transaction.atomic():
            item = PantryItem.objects.select_for_update().get(pk=self.pk)
            was_low = item.is_low
            item.quantity = max(item.quantity + delta, 0)
            PantryItem.objects.filter(pk=item.pk).update(quantity=item.quantity)
            if item.is_low and not was_low:
                item.put_on_list()
        return item

    def recurring_twin(self):
        """A recurring grocery item with this product's name: buying it doesn't restock the shelf."""
        from taskForce.tasks.models import GroceryItem, TaskType

        return GroceryItem.objects.filter(
            task__unit_id=self.task.unit_id,
            task__type=TaskType.GROCERIES,
            name__iexact=self.name.strip(),
            frequency_days__isnull=False,
        ).first()

    def put_on_list(self):
        from taskForce.tasks.models import GroceryItem, TaskType

        with transaction.atomic():
            linked = GroceryItem.objects.filter(pantry_item=self).first()
            if linked is not None and not linked.is_checked:
                return

            grocery_list = self.task.unit.tasks.get(type=TaskType.GROCERIES)
            waiting = (
                GroceryItem.objects
                .filter(
                    task=grocery_list,
                    name__iexact=self.name.strip(),
                    pantry_item__isnull=True,
                    is_checked=False,
                    frequency_days__isnull=True,
                )
                .order_by("pk")
                .first()
            )
            if waiting is not None:
                if linked is not None:
                    GroceryItem.objects.filter(pk=linked.pk).update(pantry_item=None)
                amount = waiting.amount_from_quantity if waiting.quantity.strip() else self.restock_amount
                GroceryItem.objects.filter(pk=waiting.pk).update(pantry_item=self, amount=amount)
            elif linked is not None:
                GroceryItem.objects.filter(pk=linked.pk).update(
                    is_checked=False,
                    checked_by=None,
                    amount=self.restock_amount,
                )
            else:
                GroceryItem.objects.create(
                    task=grocery_list,
                    name=self.name,
                    pantry_item=self,
                    amount=self.restock_amount,
                )

    class Meta(TaskItem.Meta):
        constraints = [
            models.UniqueConstraint(
                F("task"),
                Lower("name"),
                name="pantryitem_unique_name_per_task",
            ),
        ]

