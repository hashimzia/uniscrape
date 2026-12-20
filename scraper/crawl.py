"""Focused best-first crawler. Collects relevant sections from a single university domain."""
from __future__ import annotations

import asyncio
import heapq
import logging
from collections import Counter
from dataclasses import dataclass, field

from .config import Settings
from .discover import COMMON_PATHS, is_masters_course_url, seed_scores, sitemap_urls
from .fetch import Fetcher
from .sections import (Section, in_scope, normalize_url, page_sections, root_host_of,
                       section_relevant, site_name, url_score)

log = logging.getLogger(__name__)


@dataclass
class CrawlResult:
    university: str
    start_url: str
    sections: list[Section] = field(default_factory=list)
    pages_fetched: int = 0
    pages_relevant: int = 0
    pdfs: int = 0
    errors: Counter = field(default_factory=Counter)
    sitemap_urls: int = 0
    fetched_prefixes: Counter = field(default_factory=Counter)
    status_counts: dict = field(default_factory=dict)
    blocked_samples: list = field(default_factory=list)
    first_block_at: int | None = None
    stopped_blocked: bool = False
    stop_reason: str = ""
    robots: str = ""
    skipped_low_yield: int = 0
    pruned_prefixes: list = field(default_factory=list)


async def crawl(start_url: str, s: Settings, name: str | None = None) -> CrawlResult:
    start = normalize_url(start_url)
    root_host = root_host_of(start)
    fetcher = Fetcher(s)
    res = CrawlResult(university=name or root_host, start_url=start)

    frontier: list[tuple[float, int, str, int]] = []   # (-priority, seq, url, depth)
    queued: set[str] = set()
    query_variants: Counter = Counter()   # cap ?filter=... explosions per path
    seq = 0

    def push(url: str, prio: float, depth: int):
        nonlocal seq
        url = normalize_url(url)
        if url in queued or not in_scope(url, root_host) or depth > s.max_depth:
            return
        if "?" in url:
            path = url.split("?", 1)[0]
            query_variants[path] += 1
            if query_variants[path] > 40:
                return
        queued.add(url)
        seq += 1
        heapq.heappush(frontier, (-prio, seq, url, depth))

    try:
        # ---- seeds
        home = await fetcher.fetch(start)
        if home.kind == "html" and home.text:
            if not name:
                res.university = site_name(home.text, root_host)
        push(start, 100, 0)
        for p in COMMON_PATHS:
            push(start.rstrip("/") + p, 8, 1)
        for u in s.extra_seeds:
            push(u, 50, 0)
        sm = await sitemap_urls(fetcher, start, root_host, s.max_sitemap_urls)
        res.sitemap_urls = len(sm)
        for score, u in seed_scores(sm):
            bonus = 2 if is_masters_course_url(u) else 0
            push(u, score + bonus, 1)

        seen_text: Counter = Counter()   # boilerplate detection across pages
        # adaptive pruning: sections of the site that keep yielding nothing get dropped
        pfx_fetched: Counter = Counter()
        pfx_relevant: Counter = Counter()
        since_relevant = 0               # pages since the last page with new funding content

        def prefix(u: str) -> str:
            return "/" + "/".join(u.split("/")[3:5])

        def low_yield(u: str) -> bool:
            k = prefix(u)
            n = pfx_fetched[k]
            return n >= s.prune_after and pfx_relevant[k] / n < s.prune_min_yield
        lock = asyncio.Lock()
        active = 0

        async def worker():
            nonlocal active
            while True:
                async with lock:
                    if res.pages_fetched >= s.max_pages:
                        res.stop_reason = res.stop_reason or f"page budget ({s.max_pages}) reached"
                        return
                    if fetcher.blocked:
                        res.stop_reason = "site kept refusing requests"
                        return
                    if res.pages_fetched >= s.min_pages and since_relevant >= s.stop_after_dry:
                        res.stop_reason = res.stop_reason or f"no new funding content in the last {since_relevant} pages"
                        return
                    item = None
                    while frontier:
                        cand = heapq.heappop(frontier)
                        if cand[2] != start and low_yield(cand[2]):
                            res.skipped_low_yield += 1
                            continue
                        item = cand
                        break
                    if item is None:
                        if active == 0:
                            res.stop_reason = res.stop_reason or "nothing left to crawl"
                            return
                    else:
                        res.pages_fetched += 1
                        active += 1
                if item is None:
                    await asyncio.sleep(0.2)
                    continue
                negprio, _, url, depth = item
                try:
                    await handle(url, -negprio, depth)
                except Exception as e:  # never let one page kill the crawl
                    res.errors[type(e).__name__] += 1
                    log.debug("error on %s: %s", url, e)
                finally:
                    async with lock:
                        active -= 1

        async def handle(url: str, prio: float, depth: int):
            nonlocal since_relevant
            if url.lower().endswith(".pdf") and not s.follow_pdfs:
                return
            res.fetched_prefixes[prefix(url)] += 1
            pfx_fetched[prefix(url)] += 1
            page = home if url == start else await fetcher.fetch(url, render_hint=prio >= 8)
            if page.error:
                res.errors[page.error.split(":")[0]] += 1
                return
            if page.kind not in ("html", "pdf") or not page.text:
                return
            if page.kind == "pdf":
                res.pdfs += 1
            _, secs, links = page_sections(page.url, page.kind, page.text, s.max_section_chars)
            relevant = []
            for sec in secs:
                seen_text[sec.hash] += 1
                if seen_text[sec.hash] > 1:      # same block on another page (promo/boilerplate)
                    continue
                if section_relevant(sec):
                    relevant.append(sec)
            if relevant:
                res.pages_relevant += 1
                res.sections.extend(relevant)
                pfx_relevant[prefix(url)] += 1
                since_relevant = 0
            else:
                since_relevant += 1
            page_bonus = 3 if relevant else 0
            for ln in links:
                sc = url_score(ln.url, ln.anchor) + page_bonus - depth * 0.5
                if depth == 0 or sc >= s.min_link_score:
                    push(ln.url, sc, depth + 1)

        await asyncio.gather(*(worker() for _ in range(s.concurrency)))
        res.status_counts = {str(k): v for k, v in sorted(fetcher.status_counts.items())}
        res.blocked_samples = fetcher.blocked_samples
        res.first_block_at = fetcher.first_block_at
        res.stopped_blocked = fetcher.blocked
        res.pruned_prefixes = sorted(
            (f"{k} ({pfx_relevant[k]}/{n} useful)" for k, n in pfx_fetched.items()
             if n >= s.prune_after and pfx_relevant[k] / n < s.prune_min_yield))
        res.robots = fetcher.robots_note
    finally:
        await fetcher.close()

    log.info("crawl done: %d pages, %d relevant, %d sections", res.pages_fetched,
             res.pages_relevant, len(res.sections))
    return res
