"""Seed discovery: sitemaps (as an URL inventory), common funding paths, the homepage."""
from __future__ import annotations

import logging
import re
from urllib.parse import urljoin

from lxml import etree

from .fetch import Fetcher
from .sections import in_scope, normalize_url, url_score

log = logging.getLogger(__name__)

COMMON_PATHS = [
    "/scholarships", "/funding", "/study/fees-and-funding", "/study/scholarships",
    "/fees-and-funding", "/postgraduate/funding", "/study/postgraduate/fees-and-funding",
    "/study/funding", "/admissions/funding", "/graduate/funding", "/study/postgraduate-taught",
    "/postgraduate", "/study/postgraduate", "/international/scholarships",
]


async def sitemap_urls(fetcher: Fetcher, start: str, root_host: str, limit: int) -> list[str]:
    candidates = await fetcher.sitemaps_from_robots(start)
    candidates += [urljoin(start, "/sitemap.xml"), urljoin(start, "/sitemap_index.xml")]
    seen_maps: set[str] = set()
    urls: list[str] = []
    queue = list(dict.fromkeys(candidates))
    while queue and len(seen_maps) < 300 and len(urls) < limit:
        sm = queue.pop(0)
        if sm in seen_maps:
            continue
        seen_maps.add(sm)
        data = await fetcher.fetch_bytes(sm)
        if not data:
            continue
        try:
            root = etree.fromstring(data, parser=etree.XMLParser(recover=True, huge_tree=True))
        except etree.XMLSyntaxError:
            continue
        if root is None:
            continue
        locs = [el.text.strip() for el in root.iter() if isinstance(el.tag, str)
                and el.tag.endswith("loc") and el.text]
        if root.tag.endswith("sitemapindex"):
            # prioritise sub-sitemaps that look relevant
            locs.sort(key=lambda u: -url_score(u))
            queue.extend(locs)
        else:
            urls.extend(u for u in locs if in_scope(u, root_host))
    log.info("sitemaps: %d maps read, %d urls", len(seen_maps), len(urls))
    return [normalize_url(u) for u in urls[:limit]]


def seed_scores(urls: list[str]) -> list[tuple[float, str]]:
    """Keep sitemap URLs that look like funding pages or master's course pages."""
    out = []
    for u in urls:
        s = url_score(u)
        if s >= 3:
            out.append((s, u))
    return out


COURSE_PAT = re.compile(r"(postgraduate|masters|/pg/|/pgt/|taught|/msc|/mres|/mba|/ma-|-msc|-ma\b|-mres|-mba|-llm)", re.I)


def is_masters_course_url(u: str) -> bool:
    return bool(COURSE_PAT.search(u)) and "undergraduate" not in u.lower()
