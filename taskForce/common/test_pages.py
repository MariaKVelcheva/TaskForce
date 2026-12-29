import re

from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.template.loader import get_template
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from django.views.defaults import server_error

from taskForce.units.services import create_personal_unit


User = get_user_model()


class ErrorPageTests(TestCase):
    def test_a_wrong_address_shows_our_own_page(self):
        response = self.client.get("/no-such-page/")

        self.assertEqual(response.status_code, 404)
        self.assertTemplateUsed(response, "404.html")
        self.assertContains(response, reverse("index"), status_code=404)

    def test_the_500_page_never_touches_the_database(self):
        # The database may be what just failed.
        with self.assertNumQueries(0):
            response = server_error(RequestFactory().get("/"))

        self.assertEqual(response.status_code, 500)
        self.assertIn("Mission interrupted", response.content.decode())


class PasswordToggleTests(TestCase):
    def assert_has_toggle(self, response):
        self.assertContains(response, 'type="password"')
        self.assertContains(response, "password-toggle")
        self.assertTemplateUsed(response, "common/partials/_password_js.html")

    def test_every_page_with_a_password_field_loads_the_eye_button(self):
        user = User.objects.create_user("agent", password="Str0ng-pass!")
        create_personal_unit(user)
        reset_link = reverse("password-reset-confirm", kwargs={
            "uidb64": urlsafe_base64_encode(force_bytes(user.pk)),
            "token": default_token_generator.make_token(user),
        })

        self.assert_has_toggle(self.client.get(reverse("login")))
        self.assert_has_toggle(self.client.get(reverse("register")))
        self.assert_has_toggle(self.client.get(reset_link, follow=True))

        self.client.force_login(user)
        self.assert_has_toggle(self.client.get(reverse("password-change")))


def luminance(colour):
    channels = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    red, green, blue = [
        c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels
    ]
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(first, second):
    darker, lighter = sorted((luminance(first), luminance(second)))
    return (lighter + 0.05) / (darker + 0.05)


class PaletteTests(SimpleTestCase):
    def test_text_colours_are_readable_on_the_page_and_on_panels(self):
        source = get_template("common/base.html").template.source
        palette = dict(re.findall(r"--([a-z-]+): (#[0-9a-f]{6});", source))

        for text in ("cream", "cream-dark", "khaki", "khaki-muted", "muted", "rust-light"):
            for background in ("olive-dark", "olive-mid"):
                with self.subTest(text=text, background=background):
                    self.assertGreaterEqual(contrast(palette[text], palette[background]), 4.5)

