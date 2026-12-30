import json

from django.contrib.staticfiles import finders
from django.test import TestCase
from django.urls import reverse


class InstallableAppTests(TestCase):
    def test_every_page_links_the_manifest(self):
        response = self.client.get(reverse("index"))

        self.assertContains(response, '<link rel="manifest" href="/manifest.webmanifest">')

    def test_the_manifest_has_what_browsers_need_to_install(self):
        response = self.client.get(reverse("manifest"))
        manifest = json.loads(response.content)

        self.assertEqual(response["Content-Type"], "application/manifest+json")
        self.assertEqual(manifest["start_url"], "/")
        self.assertEqual(manifest["display"], "standalone")
        self.assertLessEqual({"192x192", "512x512"}, {icon["sizes"] for icon in manifest["icons"]})

    def test_the_icon_files_exist(self):
        for name in ("icon.svg", "icon-192.png", "icon-512.png",
                     "icon-maskable-512.png", "apple-touch-icon.png"):
            with self.subTest(icon=name):
                self.assertIsNotNone(finders.find(f"common/icons/{name}"))

    def test_the_service_worker_controls_the_whole_site(self):
        response = self.client.get("/service-worker.js")

        self.assertEqual(response["Content-Type"], "text/javascript")
        self.assertContains(response, f'const OFFLINE_URL = "{reverse("offline")}";')

    def test_the_offline_page_needs_no_other_file(self):
        response = self.client.get(reverse("offline"))

        self.assertContains(response, "No signal")
        self.assertNotContains(response, "src=")
        self.assertNotContains(response, "href=")

