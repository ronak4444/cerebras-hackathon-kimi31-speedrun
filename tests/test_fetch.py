import os
import tempfile
import unittest

from speedrun.catalog import BY_ID
from speedrun.pages import PageReader, PageSelector, load_manifest, save_manifest
from speedrun.web import PageFetcher


class StubSearch:
    def search(self, objective, queries):
        return [{"url": "https://a.com/1"}, {"url": "https://a.com/2"}, {"url": "https://b.com/1"},
                {"url": "https://www.reddit.com/r/x"}, {"url": "https://c.com/no-prices"}]


class StubFetcher(PageFetcher):
    def download(self, url):
        prices = "" if "no-prices" in url else " ".join(f'<a href="/p{k}">sweater {k}</a> ${k}.99' for k in range(5))
        return url, f"<html><body>{prices}</body></html>"


class FetchTest(unittest.TestCase):
    def test_fetch_filters_and_prefers_new_domains(self):
        with tempfile.TemporaryDirectory() as tmp:
            pages = StubFetcher(os.path.join(tmp, "pages"), pages_per_item=2, search=StubSearch()).fetch_item(BY_ID["sweater"])
            self.assertEqual([p.url for p in pages], ["https://a.com/1", "https://b.com/1"])   # reddit + priceless skipped
            manifest = os.path.join(tmp, "pages.json")
            save_manifest(manifest, pages)
            loaded = load_manifest(manifest)
            self.assertEqual([p.file for p in loaded], [os.path.abspath(p.file) for p in pages])
            chosen = PageSelector(PageReader()).choose(loaded, per_item=1, rank="budget")
            self.assertEqual(len(chosen), 1)


if __name__ == "__main__":
    unittest.main()
