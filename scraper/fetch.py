"""HTTP fetching: robots.txt, polite rate limiting, HTML/PDF handling, optional JS rendering."""
from __future__ import annotations

import asyncio
import gzip
import logging
import time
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
                    rp.parse(r.text.splitlines())
                    d = rp.crawl_delay(USER_AGENT) or rp.crawl_delay("*")
                    if d:
                        self.crawl_delay = max(self.crawl_delay, min(float(d), 10.0))
                else:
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
            gap = self.crawl_delay / max(1, self.s.concurrency)
            now = time.monotonic()
            sleep = self._last + gap - now
            if sleep > 0:
                await asyncio.sleep(sleep)
            self._last = time.monotonic()

    # ---------- fetch ----------
    async def get_raw(self, url: str) -> httpx.Response | None:
        if not await self.allowed(url):
            return None
        await self._wait()
        for attempt in range(3):
            try:
                r = await self.client.get(url)
                if r.status_code in (429, 503):
                    await asyncio.sleep(5 * (attempt + 1))
                    continue
                return r
            except httpx.HTTPError as e:
                if attempt == 2:
                    log.debug("fetch failed %s: %s", url, e)
                    return None
                await asyncio.sleep(2 * (attempt + 1))
        return None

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
            if self.s.use_playwright and (render_hint or looks_js_rendered(html)):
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
