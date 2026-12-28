import re

from django.test import RequestFactory, SimpleTestCase, TestCase
from django.template.loader import get_template
from django.urls import reverse
from django.views.defaults import server_error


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


def luminance(colour):
    """How bright a #rrggbb colour looks, from 0 (black) to 1 (white). WCAG formula."""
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

