from django.urls import path
from django.views.generic import TemplateView

from taskForce.common import views

urlpatterns = [
    path("", views.IndexView.as_view(), name='index'),
    path("debrief/", views.DebriefHomeView.as_view(), name='debrief'),
    path("deploy/", views.DeployIndexView.as_view(), name="deploy"),
    path("deploy/<slug:location>/", views.DeployLocationView.as_view(), name="deploy-location"),
    path("recruit/", TemplateView.as_view(template_name="common/recruit.html"), name="recruit"),

    # The installable app (PWA)
    path("manifest.webmanifest", TemplateView.as_view(
        template_name="pwa/manifest.webmanifest",
        content_type="application/manifest+json",
    ), name="manifest"),
    # At the root of the site on purpose: a service worker only controls
    # the pages below its own address.
    path("service-worker.js", TemplateView.as_view(
        template_name="pwa/service-worker.js",
        content_type="text/javascript",
    ), name="service-worker"),
    path("offline/", TemplateView.as_view(template_name="pwa/offline.html"), name="offline"),
]

