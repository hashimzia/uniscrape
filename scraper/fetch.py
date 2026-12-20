"""HTTP fetching: robots.txt, polite rate limiting, HTML/PDF handling, optional JS rendering."""
from __future__ import annotations

import asyncio
import gzip
import logging
import time
from collections import Counter, deque
from dataclasses import dataclass
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx

from .config import USER_AGENT, Settings

log = logging.getLogger(__name__)


@dataclass
class Page:
    url: str              # final URL after redirects
    status: int
    kind: str             # "html" | "pdf" | "other"
    text: str = ""        # html source, or extracted PDF text
    error: str | None = None


class Fetcher:
    def __init__(self, settings: Settings):
        self.s = settings
        self.client = httpx.AsyncClient(
            headers={"User-Agent": USER_AGENT, "Accept-Language": "en"},
            follow_redirects=True,
            timeout=settings.timeout,
            limits=httpx.Limits(max_connections=settings.concurrency * 2),
        )
        self._robots: dict[str, RobotFileParser | None] = {}
        self._robots_lock = asyncio.Lock()
        self._last = 0.0
        self._rate_lock = asyncio.Lock()
        self._browser = None
        self._pw = None
        self._browser_lock = asyncio.Lock()
        self.crawl_delay = settings.delay
        # block detection
        self.recent: deque = deque(maxlen=20)
        self.status_counts: Counter = Counter()
        self.blocked_samples: list[str] = []
        self.first_block_at: int | None = None   # successful pages before the first 403/429
        self.backoffs = 0
        self.blocked = False                       # site keeps refusing us -> stop crawling
        self._ok = 0
        self.robots_note = ""

    async def close(self):
        await self.client.aclose()
        if self._browser:
            await self._browser.close()
        if self._pw:
            await self._pw.stop()

    # ---------- robots ----------
    async def robots(self, url: str) -> RobotFileParser | None:
        p = urlparse(url)
        origin = f"{p.scheme}://{p.netloc}"
        async with self._robots_lock:
            if origin in self._robots:
                return self._robots[origin]
            rp: RobotFileParser | None = RobotFileParser()
            try:
                r = await self.client.get(origin + "/robots.txt")
                if r.status_code == 200:
                    lines = r.text.splitlines()
                    rp.parse(lines)
                    d = robots_crawl_delay(lines)   # stdlib parser ignores decimals like 0.5
                    rr = rp.request_rate(USER_AGENT) or rp.request_rate("*")
                    # the site's own rate rules win over our default (never faster than 4 req/s)
                    if d:
                        self.crawl_delay = min(max(float(d), 0.25), 10.0)
                    if rr and rr.requests:
                        self.crawl_delay = max(self.crawl_delay if d else 0.25, min(rr.seconds / rr.requests, 10.0))
                    n_dis = sum(1 for ln in lines if ln.strip().lower().startswith("disallow:") and ln.split(":", 1)[1].strip())
                    note = (f"{origin}/robots.txt: Crawl-delay={d or 'not set'}, "
                                        f"Request-rate={f'{rr.requests}/{rr.seconds}s' if rr else 'not set'}, "
                                        f"{n_dis} Disallow rules, {len(rp.site_maps() or [])} sitemaps; "
                                        f"using {self.crawl_delay:.2f}s between requests")
                    self.robots_note = self.robots_note or note    # keep the main site's, not a subdomain's
                else:
                    self.robots_note = self.robots_note or f"{origin}/robots.txt: HTTP {r.status_code} (no rules)"
                    rp = None  # no robots.txt -> everything allowed
            except httpx.HTTPError:
                rp = None
            self._robots[origin] = rp
            return rp

    async def allowed(self, url: str) -> bool:
        rp = await self.robots(url)
        return True if rp is None else rp.can_fetch(USER_AGENT, url)

    async def sitemaps_from_robots(self, url: str) -> list[str]:
        rp = await self.robots(url)
        return list(rp.site_maps() or []) if rp else []

    # ---------- rate limit ----------
    async def _wait(self):
        async with self._rate_lock:
            gap = self.crawl_delay
            now = time.monotonic()
            sleep = self._last + gap - now
            if sleep > 0:
                await asyncio.sleep(sleep)
            self._last = time.monotonic()

    # ---------- fetch ----------
    async def get_raw(self, url: str) -> httpx.Response | None:
        if not await self.allowed(url):
            return None
        if self.blocked:
            return None
        await self._wait()
        for attempt in range(3):
            try:
                r = await self.client.get(url)
                await self._track(url, r)
                if r.status_code in (429, 503) and attempt < 2:
                    ra = r.headers.get("retry-after", "")
                    await asyncio.sleep(min(float(ra), 120) if ra.isdigit() else 10 * (attempt + 1))
                    continue
                return r
            except httpx.HTTPError as e:
                if attempt == 2:
                    log.debug("fetch failed %s: %s", url, e)
                    return None
                await asyncio.sleep(2 * (attempt + 1))
        return None

    async def _track(self, url: str, r: httpx.Response):
        """Detect the site refusing us. Back off politely; give up after repeated blocks."""
        code = r.status_code
        self.status_counts[code] += 1
        refused = code in (403, 429)
        if not refused:
            self._ok += 1
        else:
            if self.first_block_at is None:
                self.first_block_at = self._ok
            if len(self.blocked_samples) < 15:
                self.blocked_samples.append(f"{code} {url}")
        self.recent.append(refused)
        if len(self.recent) >= 10 and sum(self.recent) >= 8:
            self.backoffs += 1
            if self.backoffs > 3:
                self.blocked = True
                log.error("site keeps refusing requests (HTTP %s); stopping crawl", code)
                return
            pause = 60 * self.backoffs
            self.crawl_delay = min(self.crawl_delay * 2, 10.0)
            log.warning("many refused requests; pausing %ds, delay now %.1fs", pause, self.crawl_delay)
            self.recent.clear()
            async with self._rate_lock:          # stops every worker during the pause
                await asyncio.sleep(pause)

    async def fetch(self, url: str, render_hint: bool = False) -> Page:
        """render_hint: page is important (e.g. a funding listing), so render it with Chromium
        when JS rendering is enabled, even if the static HTML has some text."""
        r = await self.get_raw(url)
        if r is None:
            return Page(url, 0, "other", error="blocked by robots.txt or network error")
        final = str(r.url)
        ctype = r.headers.get("content-type", "").lower()
        if r.status_code >= 400:
            return Page(final, r.status_code, "other", error=f"HTTP {r.status_code}")
        if "pdf" in ctype or final.lower().endswith(".pdf"):
            return Page(final, r.status_code, "pdf", text=pdf_text(r.content))
        if "html" in ctype or not ctype:
            html = r.text
            if self.s.use_playwright and looks_js_rendered(html):
                html = await self.render(final) or html
            return Page(final, r.status_code, "html", text=html)
        return Page(final, r.status_code, "other")

    async def fetch_bytes(self, url: str) -> bytes | None:
        r = await self.get_raw(url)
        if r is None or r.status_code >= 400:
            return None
        data = r.content
        if url.endswith(".gz") or data[:2] == b"\x1f\x8b":
            try:
                data = gzip.decompress(data)
            except OSError:
                pass
        return data

    async def render(self, url: str) -> str | None:
        try:
            async with self._browser_lock:
                if self._browser is None:
                    from playwright.async_api import async_playwright
                    self._pw = await async_playwright().start()
                    try:
                        self._browser = await self._pw.chromium.launch()
                    except Exception:  # bundled Chromium missing -> use installed Chrome
                        self._browser = await self._pw.chromium.launch(channel="chrome")
            page = await self._browser.new_page(user_agent=USER_AGENT)
            try:
                await page.goto(url, wait_until="networkidle", timeout=self.s.timeout * 1000)
                return await page.content()
            finally:
                await page.close()
        except Exception as e:  # playwright missing or page failed
            log.debug("render failed %s: %s", url, e)
            return None


def robots_crawl_delay(lines: list[str]) -> float | None:
    """Crawl-delay for our bot's group, else the '*' group. Accepts decimals (e.g. 0.5)."""
    groups: dict[str, float] = {}
    agents: list[str] = []
    last_was_agent = False
    for raw in lines:
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, val = (x.strip() for x in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            agents = agents + [val.lower()] if last_was_agent else [val.lower()]
            last_was_agent = True
            continue
        last_was_agent = False
        if key == "crawl-delay":
            try:
                for a in agents:
                    groups[a] = float(val)
            except ValueError:
                pass
    ours = USER_AGENT.split("/")[0].lower()
    for a, v in groups.items():
        if a != "*" and a in ours:
            return v
    return groups.get("*")


def pdf_text(data: bytes, max_pages: int = 40) -> str:
    try:
        import pymupdf
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            return "\n".join(doc[i].get_text() for i in range(min(len(doc), max_pages)))
    except Exception as e:
        log.debug("pdf parse failed: %s", e)
        return ""


def looks_js_rendered(html: str) -> bool:
    """Heuristic: almost no visible text but scripts present => client-rendered page."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "lxml")
    if not soup.find("script"):
        return False
    for t in soup(["script", "style", "noscript", "template"]):
        t.decompose()
    return len(soup.get_text(" ", strip=True)) < 400
