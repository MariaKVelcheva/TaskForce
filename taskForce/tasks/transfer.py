"""Bring missions from a Lone Wolf base into a unit being formed.

Only at creation: the new unit's grocery list, pantry and rota are empty then,
so items change owner without any merging. The source is always the commander's
personal base, never another unit. Workouts stay personal (group units have no
Training ground).

update(task=...) moves rows without calling save(), so nothing is re-triggered
(no "low stock" grocery items, no new positions) and every item keeps its state.
"""

from django.utils.translation import gettext_lazy as _

from taskForce.tasks.models import ChoreItem, GroceryItem, PantryItem, Room, TaskType, Store
from taskForce.tasks.rooms import create_default_rooms

SUPPLIES = "supplies"
CHORES = "chores"


def _singletons(unit, *types):
    return {task.type: task for task in unit.tasks.filter(type__in=types)}


def transfer_options(personal_unit):
    tasks = _singletons(personal_unit, TaskType.GROCERIES, TaskType.PANTRY, TaskType.CHORES)
    options = []

    products = PantryItem.objects.filter(task=tasks[TaskType.PANTRY]).count()
    to_buy = GroceryItem.objects.filter(task=tasks[TaskType.GROCERIES]).count()
    if products or to_buy:
        options.append((SUPPLIES, _("Supplies — shelves: %(products)s, shopping list: %(to_buy)s")
                        % {"products": products, "to_buy": to_buy}))

    duties = ChoreItem.objects.filter(task=tasks[TaskType.CHORES]).count()
    if duties:
        rooms = Room.objects.filter(task=tasks[TaskType.CHORES]).count()
        options.append((CHORES, _("Chores — duties: %(duties)s, rooms: %(rooms)s")
                        % {"duties": duties, "rooms": rooms}))

    return options


def move_supplies(source, target):
    src = _singletons(source, TaskType.GROCERIES, TaskType.PANTRY)
    dst = _singletons(target, TaskType.GROCERIES, TaskType.PANTRY)

    PantryItem.objects.filter(task=src[TaskType.PANTRY]).update(task=dst[TaskType.PANTRY])
    GroceryItem.objects.filter(task=src[TaskType.GROCERIES]).update(task=dst[TaskType.GROCERIES])
    Store.objects.filter(task=src[TaskType.GROCERIES]).update(task=dst[TaskType.GROCERIES])

    dst_groceries = dst[TaskType.GROCERIES]
    dst_groceries.restocks_pantry = src[TaskType.GROCERIES].restocks_pantry
    dst_groceries.save(update_fields=["restocks_pantry"])


def move_chores(source, target):
    src_rota = _singletons(source, TaskType.CHORES)[TaskType.CHORES]
    dst_rota = _singletons(target, TaskType.CHORES)[TaskType.CHORES]

    Room.objects.filter(task=dst_rota).delete()
    Room.objects.filter(task=src_rota).update(task=dst_rota)
    ChoreItem.objects.filter(task=src_rota).update(task=dst_rota)

    create_default_rooms(src_rota)


def bring_from_personal(user, target, bring):
    source = user.personal_unit
    if SUPPLIES in bring:
        move_supplies(source, target)
    if CHORES in bring:
        move_chores(source, target)