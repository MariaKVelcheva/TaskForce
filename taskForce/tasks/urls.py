from django.urls import path, include

from taskForce.tasks import views, room_views, store_views

urlpatterns = [
    path("add/", views.CreateTaskView.as_view(), name="add-task"),
    path("all-tasks/", views.CatalogueTaskView.as_view(), name="all-tasks"),
    path("shopping-run/", views.ShoppingRunView.as_view(), name="shopping-run"),

    path("<int:pk>/", include([
        path("details/", views.DetailTaskView.as_view(), name="details-task"),
        path("update/", views.UpdateTaskView.as_view(), name="update-task"),
        path("delete/", views.DeleteTaskView.as_view(), name="delete-task"),
        path("accomplish/", views.accomplish_task, name="accomplish-task"),
        path("unaccomplish/", views.unaccomplish_task, name="unaccomplish-task"),
        path("deactivate/", views.deactivate_task, name="deactivate-task"),
        path("reactivate/", views.reactivate_task, name="reactivate-task"),
    ])),

    path("<int:task_pk>/items/", include([
        path("add/", views.add_item, name="add-item"),
        path("clear-bought/", views.clear_bought, name="clear-bought"),
        path("<int:item_pk>/toggle/", views.toggle_item, name="toggle-item"),
        path("<int:item_pk>/need-now/", views.need_item_now, name="need-item-now"),
        path("<int:item_pk>/plan/", views.plan_item, name="plan-item"),
        path("<int:item_pk>/stock/", views.adjust_stock, name="adjust-stock"),
        path("<int:item_pk>/amount/", views.set_item_amount, name="set-item-amount"),
        path("<int:item_pk>/delete/", views.delete_item, name="delete-item"),
        path("<int:item_pk>/low/", views.mark_low, name="mark-low"),
        path("restock/", views.set_restock, name="set-restock"),
    ])),

    path("<int:task_pk>/rooms/add/", room_views.add_room, name="add-room"),
    path("<int:task_pk>/rooms/<int:room_pk>/rename/", room_views.rename_room, name="rename-room"),
    path("<int:task_pk>/rooms/<int:room_pk>/delete/", room_views.delete_room, name="delete-room"),
    path("<int:task_pk>/stores/add/", store_views.add_store, name="add-store"),
    path("<int:task_pk>/stores/<int:store_pk>/edit/", store_views.edit_store, name="edit-store"),
    path("<int:task_pk>/stores/<int:store_pk>/delete/", store_views.delete_store, name="delete-store"),
    path("<int:task_pk>/stores/sort/", store_views.sort_stores, name="sort-stores"),
]

