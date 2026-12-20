"""Page parsing: link extraction + scoring, splitting pages into sections, cheap relevance scoring."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from urllib.parse import urldefrag, urljoin, urlparse

from bs4 import BeautifulSoup

# ---------------------------------------------------------------- keywords
STRONG = [
    "scholarship", "bursar", "studentship", "fee waiver", "fee-waiver", "tuition waiver",
    "stipend", "fellowship", "award", "funding", "financial support", "financial aid",
    "grant", "fee reduction", "discount", "sponsorship", "loan",
]
URL_STRONG = ["scholarship", "bursar", "studentship", "funding", "fees-and-funding",
              "financial-support", "financial-aid", "awards", "fees", "grant", "waiver"]
URL_MEDIUM = ["postgraduate", "masters", "master", "msc", "mres", "mba", "llm", "meng",
              "pgt", "taught", "graduate", "study", "courses", "programmes", "programs",
              "admissions", "international", "department", "faculty", "apply"]
URL_NEGATIVE = ["news", "event", "blog", "staff", "people", "profile", "login", "signin",
                "calendar", "search?", "jobs", "vacanc", "press", "media", "alumni",
                "shop", "library", "research-group", "publications", "seminar", "podcast",
                "video", "gallery", "cookie", "privacy", "accessibility", "sitemap",
                "undergraduate", "/ug/", "phd-projects", "conference", "give", "donate"]
SKIP_EXT = re.compile(r"\.(jpg|jpeg|png|gif|svg|webp|mp4|mp3|zip|docx?|xlsx?|pptx?|ics|css|js|xml|rss)(\?|$)", re.I)

MONEY = re.compile(r"(£|\$|€|¥|AED|GBP|USD|EUR|CAD|AUD)\s?\d[\d,.]*|\d[\d,.]*\s?(k\b|pounds|dollars|euros)", re.I)
PERCENT = re.compile(r"\b\d{1,3}\s?%")


@dataclass
class Link:
    url: str
    anchor: str


@dataclass
class Section:
    url: str
    page_title: str
    heading: str
    text: str
    score: float
    kind: str = "html"

    @property
    def hash(self) -> str:
        return hashlib.sha1(self.text.encode()).hexdigest()[:16]


# ---------------------------------------------------------------- URLs
def normalize_url(url: str) -> str:
    url, _ = urldefrag(url)
    p = urlparse(url)
    path = p.path or "/"
    if path != "/" and path.endswith("/"):
        path = path[:-1]
    # drop common tracking params
    q = "&".join(kv for kv in p.query.split("&") if kv and not kv.lower().startswith(("utm_", "fbclid", "gclid")))
    return f"{p.scheme}://{p.netloc.lower()}{path}" + (f"?{q}" if q else "")


def in_scope(url: str, root_host: str) -> bool:
    p = urlparse(url)
    if p.scheme not in ("http", "https"):
        return False
    host = (p.hostname or "").lower()
    return host == root_host or host.endswith("." + root_host)


def root_host_of(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def url_score(url: str, anchor: str = "") -> float:
    u = url.lower()
    a = anchor.lower()
    if SKIP_EXT.search(u):
        return -10
    s = 0.0
    s += sum(4 for k in URL_STRONG if k in u)
    s += sum(3 for k in STRONG if k in a)
    s += sum(1 for k in URL_MEDIUM if k in u)
    s += sum(0.5 for k in URL_MEDIUM if k in a)
    s -= sum(3 for k in URL_NEGATIVE if k in u)
    # not master's: PhD studentships and undergraduate funding still get read if linked, but last
    s -= sum(6 for k in ("phd", "doctoral", "doctorate", "undergraduate", "/ug-", "foundation-year") if k in u)
    if u.endswith(".pdf"):
        s += 1 if s > 3 else -4  # only funding-looking PDFs are worth it
    return min(s, 20)


# ---------------------------------------------------------------- HTML
BOILERPLATE_TAGS = ["script", "style", "noscript", "template", "svg", "iframe", "form",
                    "nav", "header", "footer"]


def soup_of(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "lxml")


def page_title(soup: BeautifulSoup) -> str:
    h1 = soup.find("h1")
    if h1 and h1.get_text(strip=True):
        return h1.get_text(" ", strip=True)[:200]
    return (soup.title.get_text(" ", strip=True) if soup.title else "")[:200]


def site_name(html: str, fallback: str) -> str:
    soup = soup_of(html)
    og = soup.find("meta", attrs={"property": "og:site_name"})
    if og and og.get("content"):
        return og["content"].strip()
    if soup.title:
        parts = re.split(r"\s[|\-–—]\s", soup.title.get_text(strip=True))
        if parts:
            return max(parts, key=len) if len(parts) == 1 else parts[-1]
    return fallback


def extract_links(soup: BeautifulSoup, base: str) -> list[Link]:
    out, seen = [], set()
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        url = normalize_url(urljoin(base, href))
        if url in seen:
            continue
        seen.add(url)
        anchor = a.get_text(" ", strip=True) or a.get("title", "") or a.get("aria-label", "")
        out.append(Link(url, anchor[:200]))
    return out


def main_content(soup: BeautifulSoup) -> BeautifulSoup:
    for t in soup(BOILERPLATE_TAGS):
        t.decompose()
    for sel in ["[role=navigation]", "[aria-hidden=true]", ".cookie", "#cookie", ".breadcrumb",
                ".breadcrumbs", ".site-header", ".site-footer", ".skip-link"]:
        for t in soup.select(sel):
            t.decompose()
    return soup.find("main") or soup.find(attrs={"role": "main"}) or soup.find("article") or soup.body or soup


HEADING = re.compile(r"^h[1-4]$")


def split_html_sections(html: str, url: str) -> tuple[str, list[tuple[str, str]], list[Link]]:
    """Returns (page_title, [(heading, text)], links). Links are taken before boilerplate removal
    so navigation menus still contribute to discovery."""
    soup = soup_of(html)
    links = extract_links(soup, url)
    title = page_title(soup)
    root = main_content(soup)

    sections: list[tuple[str, list[str]]] = [("", [])]
    for el in root.find_all(True):
        if HEADING.match(el.name):
            sections.append((el.get_text(" ", strip=True), []))
        elif el.name in ("p", "li", "td", "th", "dt", "dd", "blockquote", "summary") or (
            el.name in ("div", "span") and not el.find(True) and el.get_text(strip=True)
        ):
            txt = el.get_text(" ", strip=True)
            if txt:
                sections[-1][1].append(txt)
    out = []
    for heading, parts in sections:
        # de-duplicate nested repeats (li inside td etc.)
        seen, lines = set(), []
        for p in parts:
            if p not in seen:
                seen.add(p)
                lines.append(p)
        text = "\n".join(lines).strip()
        if len(text) > 40:
            out.append((heading, text))
    return title, out, links


def split_pdf_sections(text: str, chunk: int = 6000) -> list[tuple[str, str]]:
    text = re.sub(r"[ \t]+", " ", text)
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    out, buf = [], ""
    for p in paras:
        if len(buf) + len(p) > chunk and buf:
            out.append(("", buf))
            buf = ""
        buf += p + "\n"
    if buf.strip():
        out.append(("", buf))
    return out


# ---------------------------------------------------------------- relevance
def text_score(text: str) -> float:
    t = text.lower()
    s = 0.0
    strong_hits = sum(t.count(k) for k in STRONG)
    s += min(strong_hits, 6) * 2
    s += min(len(MONEY.findall(text)), 4) * 1.5
    s += min(len(PERCENT.findall(text)), 2) * 0.5
    for k, w in [("eligib", 2), ("deadline", 1.5), ("apply", 0.5), ("application", 0.5),
                 ("criteria", 1), ("nationals", 1), ("fee status", 1.5), ("overseas", 0.5),
                 ("master", 0.5), ("msc", 0.5), ("postgraduate", 0.5)]:
        if k in t:
            s += w
    return s


def is_funding_page(url: str, title: str) -> bool:
    blob = (url + " " + title).lower()
    return any(k in blob for k in ["scholarship", "bursar", "studentship", "funding", "award",
                                   "fee waiver", "financial support"])


def page_sections(url: str, kind: str, raw: str, max_chars: int) -> tuple[str, list[Section], list[Link]]:
    """Parse a page into scored sections. On dedicated funding pages the whole page is kept as
    one unit (eligibility headings often contain no funding keywords)."""
    if kind == "pdf":
        title = url.rsplit("/", 1)[-1]
        parts, links = split_pdf_sections(raw), []
    else:
        title, parts, links = split_html_sections(raw, url)

    sections: list[Section] = []
    if kind == "html" and is_funding_page(url, title) and parts:
        full = "\n\n".join((f"## {h}\n" if h else "") + t for h, t in parts)
        for i in range(0, len(full), max_chars):
            chunk = full[i:i + max_chars]
            sections.append(Section(url, title, "(whole page)" if i == 0 else "(continued)",
                                    chunk, text_score(chunk) + 3, kind))
    else:
        for h, t in parts:
            t = t[:max_chars]
            sections.append(Section(url, title, h, t, text_score(h + "\n" + t), kind))
    return title, sections, links


def section_relevant(sec: Section) -> bool:
    t = (sec.heading + " " + sec.text).lower()
    has_strong = any(k in t for k in ["scholarship", "bursar", "studentship", "fee waiver",
                                      "tuition waiver", "stipend", "award", "fellowship",
                                      "fee reduction", "discount", "funding", "grant"])
    return has_strong and sec.score >= 6
