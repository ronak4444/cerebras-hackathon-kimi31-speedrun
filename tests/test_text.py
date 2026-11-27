import unittest

from speedrun.text import has_product, html_to_lines, norm_link, short_link, split_parts, to_float


class TextTest(unittest.TestCase):
    def test_links_kept_scripts_dropped(self):
        html = '<div><script>evil()</script><a href="/p/x?utm_source=a&id=2">Red Sweater</a> $19.99</div>'
        lines = html_to_lines(html, "https://shop.com/c")
        self.assertEqual(lines, ["[Red Sweater](/p/x?id=2) $19.99"])

    def test_short_link_other_site(self):
        self.assertEqual(short_link("https://a.com/", "https://b.com/p?ref=x"), "b.com/p")
        self.assertIsNone(short_link("https://a.com/", "javascript:void(0)"))

    def test_split_parts_and_filter(self):
        parts = split_parts(["x" * 60] * 10, part_chars=150)
        self.assertEqual(len(parts), 5)
        self.assertTrue(has_product("[A](/a) $5.00"))
        self.assertFalse(has_product("no price [A](/a)"))

    def test_norm_link_and_price(self):
        self.assertEqual(norm_link("https://Shop.com/c?x=1", "/P/Item/"), "https://shop.com/p/item")
        self.assertEqual(norm_link("https://shop.com/c", "other.com/p"), "https://other.com/p")
        self.assertEqual(to_float("$12,99"), 12.99)
        self.assertIsNone(to_float("n/a"))


if __name__ == "__main__":
    unittest.main()
