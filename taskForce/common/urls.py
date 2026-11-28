from django.urls import path
from django.views.generic import TemplateView

from taskForce.common import views

urlpatterns = [
    path("", views.IndexView.as_view(), name='index'),
    path("debrief/", views.DebriefHomeView.as_view(), name='debrief'),
    path("deploy/", views.DeployIndexView.as_view(), name="deploy"),
    path("deploy/<slug:location>/", views.DeployLocationView.as_view(), name="deploy-location"),
    path("recruit/", TemplateView.as_view(template_name="common/recruit.html"), name="recruit"),
]
