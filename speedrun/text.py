"""HTML -> compact text lines that keep products as [anchor](link), split into parts, plus link/price normalizers."""
from __future__ import annotations

import html.parser
import re
import urllib.parse
from typing import List, Optional

PRICE_RE = re.compile(r"(?:US\$|\$|USD\s?)\s?\d{1,4}(?:[.,]\d{2})?")
_TRACKING = ("utm_", "ref", "_pos", "_sid", "_ss", "_psq", "_v")


class _LinkTextParser(html.parser.HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "iframe", "template", "select"}
    BLOCK = {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "br", "ul", "ol",
             "table", "header", "footer", "nav", "main", "aside", "dd", "dt", "figure", "figcaption"}

    def __init__(self, base):
        super().__init__(convert_charrefs=True)
        self.base, self.out, self.skip, self.href, self.atext = base, [], 0, None, []

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif not self.skip:
            if tag == "a":
                self.href = dict(attrs).get("href")
                self.atext = []
            elif tag in self.BLOCK:
                self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
        elif not self.skip:
            if tag == "a" and self.href is not None:
                text = " ".join("".join(self.atext).split())
                link = short_link(self.base, self.href)
                if text and link:
                    self.out.append(f"[{text}]({link})")
                elif text:
                    self.out.append(text)
                self.href = None
            elif tag in self.BLOCK:
                self.out.append("\n")

    def handle_data(self, data):
        if self.skip:
            return
        (self.atext if self.href is not None else self.out).append(data)


def short_link(base: str, href: str) -> Optional[str]:
    """Link without tracking parameters; same-site links keep only the path."""
    if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
        return None
    u = urllib.parse.urlparse(urllib.parse.urljoin(base, href))
    q = "&".join(x for x in u.query.split("&") if x and not x.startswith(_TRACKING))
    path = u.path + (("?" + q) if q else "")
    return path if u.netloc == urllib.parse.urlparse(base).netloc else f"{u.netloc}{path}"


def html_to_lines(html: str, base: str) -> List[str]:
    """Visible text of a page, one block per line, links as [anchor](link), consecutive duplicates dropped."""
    p = _LinkTextParser(base)
    p.feed(html)
    lines, prev = [], None
    for line in "".join(p.out).split("\n"):
        line = " ".join(line.split())
        if len(line) < 2 or line == prev:
            continue
        lines.append(line)
        prev = line
    return lines


def split_parts(lines: List[str], part_chars: int, max_parts: int = 999) -> List[str]:
    """Group lines into parts of about `part_chars`; past `max_parts`, keep those most likely to hold products."""
    parts, cur, n = [], [], 0
    for line in lines:
        if n + len(line) > part_chars and cur:
            parts.append("\n".join(cur))
            cur, n = [], 0
        cur.append(line[:part_chars])
        n += len(line) + 1
    if cur:
        parts.append("\n".join(cur))
    if len(parts) > max_parts:
        score = lambda s: len(PRICE_RE.findall(s)) * 3 + s.count("](")
        keep = sorted(sorted(range(len(parts)), key=lambda i: -score(parts[i]))[:max_parts])
        parts = [parts[i] for i in keep]
    return parts


def has_product(part: str) -> bool:
    """A part is worth a model call only if it holds a price and a link."""
    return bool(PRICE_RE.search(part)) and "](" in part


def norm_link(page_url: str, link: str) -> str:
    """Absolute, lower-case product URL without query (the de-duplication key)."""
    link = (link or "").strip()
    if not link:
        return page_url.split("?")[0].rstrip("/")
    if not link.startswith(("http://", "https://", "/")) and "." in link.split("/")[0]:
        link = "https://" + link
    u = urllib.parse.urlparse(urllib.parse.urljoin(page_url, link))
    return f"https://{u.netloc}{u.path}".rstrip("/").lower()


def to_float(v) -> Optional[float]:
    if isinstance(v, (int, float)):
        return float(v)
    m = re.search(r"\d+(?:[.,]\d{1,2})?", str(v or ""))
    return float(m.group(0).replace(",", ".")) if m else None


def price_values(text: str):
    """Every price in `text` as a float."""
    for m in PRICE_RE.findall(text):
        try:
            yield float(re.sub(r"[^0-9.]", "", m.replace(",", ".")))
        except ValueError:
            continue
