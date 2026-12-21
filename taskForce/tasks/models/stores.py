from django.db import models
from django.db.models import F
from django.db.models.functions import Lower
from django.utils.translation import gettext_lazy as _


class Store(models.Model):
    """A shop where a unit buys groceries. Items with no store can be bought anywhere."""

    class Colour(models.TextChoices):
        BLUE = "blue", _("Blue")
        TEAL = "teal", _("Teal")
        GREEN = "green", _("Green")
        YELLOW = "yellow", _("Yellow")
        ORANGE = "orange", _("Orange")
        RED = "red", _("Red")
        PURPLE = "purple", _("Purple")
        PINK = "pink", _("Pink")

    # Picked to stay readable as a stripe on the dark olive panels.
    HEX = {
        Colour.BLUE: "#5b8fd6",
        Colour.TEAL: "#3fa7a0",
        Colour.GREEN: "#7fb36a",
        Colour.YELLOW: "#d9c25a",
        Colour.ORANGE: "#d98b4a",
        Colour.RED: "#d0605a",
        Colour.PURPLE: "#9b7fd1",
        Colour.PINK: "#d27fae",
    }

    task = models.ForeignKey(
        to="tasks.Task",
        on_delete=models.CASCADE,
        related_name="stores",
        verbose_name=_("shopping list"),
    )
    name = models.CharField(
        max_length=40,
        verbose_name=_("name"),
    )
    colour = models.CharField(
        max_length=10,
        choices=Colour.choices,
        default=Colour.BLUE,
        verbose_name=_("colour"),
    )
    position = models.PositiveSmallIntegerField(
        default=0,
        verbose_name=_("position"),
    )

    class Meta:
        ordering = ["position", "pk"]
        constraints = [
            models.UniqueConstraint(
                F("task"),
                Lower("name"),
                name="store_unique_name_per_task",
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def hex(self):
        return self.HEX[self.colour]

    @classmethod
    def next_colour(cls, stores):
        """The first colour these stores don't use yet, so a new store looks different by default."""
        used = {store.colour for store in stores}
        for colour in cls.Colour.values:
            if colour not in used:
                return colour
        return cls.Colour.values[0]

    def save(self, *args, **kwargs):
        if not self.pk:
            last = Store.objects.filter(task_id=self.task_id).order_by("-position").first()
            self.position = (last.position + 1) if last else 0
        super().save(*args, **kwargs)

