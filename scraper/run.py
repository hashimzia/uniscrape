"""CLI entry point.

  python -m scraper.run https://www.imperial.ac.uk/            # scrape one university
  python -m scraper.run https://www.imperial.ac.uk/ --dry-run  # crawl + score only, no LLM cost
  python -m scraper.run --all                                  # re-scrape every registered university
  python -m scraper.run --rebuild                              # just rebuild site/data from data/
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import sys
import time
from datetime import datetime, timezone

from .config import DATA_DIR, SITE_DATA, Settings
from .crawl import crawl
from .extract import Cache, Extractor
from .merge import merge_records
from .sections import normalize_url, root_host_of

log = logging.getLogger("scraper")
REGISTRY = DATA_DIR / "universities.json"


def slug_of(url: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", root_host_of(url)).strip("-")


def load_json(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1))


def register(url: str, name: str, slug: str, scraped_at: str, count: int):
    reg = load_json(REGISTRY, [])
    reg = [u for u in reg if u["slug"] != slug]
    reg.append({"slug": slug, "url": url, "name": name, "last_scraped": scraped_at,
                "scholarships": count})
    reg.sort(key=lambda u: u["name"].lower())
    write_json(REGISTRY, reg)


def rebuild_site():
    """Regenerate the registry and the dashboard data from the per-university files, which are the
    source of truth. Safe to run after merging results from different runs."""
    reg = []
    for f in sorted((DATA_DIR / "universities").glob("*.json")):
        d = load_json(f, None)
        if d and d.get("slug"):
            reg.append({"slug": d["slug"], "url": d["url"], "name": d["name"],
                        "last_scraped": d["scraped_at"], "scholarships": len(d["scholarships"])})
    reg.sort(key=lambda u: u["name"].lower())
    write_json(REGISTRY, reg)
    unis, all_recs = [], []
    for u in reg:
        d = load_json(DATA_DIR / "universities" / f"{u['slug']}.json", None)
        if not d:
            continue
        st = d.get("stats", {})
        unis.append({k: d[k] for k in ("name", "url", "slug", "scraped_at")}
                    | {"count": len(d["scholarships"])}
                    | {k: st.get(k) for k in ("pages_fetched", "pages_relevant", "pdfs", "llm_calls",
                                              "cost_usd", "seconds", "llm_failures")})
        for r in d["scholarships"]:
            r["university_slug"] = d["slug"]
        all_recs.extend(d["scholarships"])
    write_json(SITE_DATA, {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                           "universities": unis, "scholarships": all_recs})
    log.info("site data: %d universities, %d scholarships -> %s", len(unis), len(all_recs), SITE_DATA)


def log_summary(r: dict):
    """Readable crawl summary in the Actions log (so it can be checked without downloading files)."""
    log.info("SUMMARY pages=%s relevant=%s sections=%s pdfs=%s sitemap_urls=%s",
             r["pages_fetched"], r["pages_relevant"], r["candidate_sections"], r["pdfs"], r["sitemap_urls"])
    log.info("SUMMARY stopped: %s", r["stop_reason"])
    log.info("SUMMARY %s", r["robots"] or "robots.txt: not read")
    log.info("SUMMARY skipped %d queued pages in low-yield sections: %s", r["skipped_low_yield"],
             "; ".join(r["pruned_sections"][:10]) or "none")
    log.info("SUMMARY http_status=%s first_block_after=%s stopped_blocked=%s",
             r["http_status"], r["first_block_after_ok_pages"], r["stopped_because_blocked"])
    for s in r["blocked_samples"][:10]:
        log.info("SUMMARY refused: %s", s)
    for k, v in list(r["fetched_by_path"].items())[:25]:
        log.info("SUMMARY fetched %4d  %s", v, k)
    rel: dict = {}
    for u in r["relevant_urls"]:
        k = "/" + "/".join(u.split("/")[3:6])
        rel[k] = rel.get(k, 0) + 1
    for k, v in sorted(rel.items(), key=lambda x: -x[1])[:25]:
        log.info("SUMMARY relevant %4d  %s", v, k)


async def scrape_one(url: str, s: Settings, name: str | None = None) -> bool:
    """Returns False if the site could not be scraped (nothing is saved in that case)."""
    url = normalize_url(url if "://" in url else "https://" + url)
    slug = slug_of(url)
    t0 = time.time()
    scraped_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    log.info("== %s (%s)", url, slug)

    res = await crawl(url, s, name)
    report = {
        "university": res.university, "url": url, "scraped_at": scraped_at,
        "pages_fetched": res.pages_fetched, "pages_relevant": res.pages_relevant,
        "pdfs": res.pdfs, "sitemap_urls": res.sitemap_urls,
        "candidate_sections": len(res.sections), "errors": dict(res.errors),
        "candidate_chars": sum(len(x.text) for x in res.sections),
    }
    report["est_tokens_in"] = int(report["candidate_chars"] / 3.6) + 900 * max(1, len(res.sections) // 8)
    report |= {"stop_reason": res.stop_reason, "robots": res.robots,
               "skipped_low_yield": res.skipped_low_yield, "pruned_sections": res.pruned_prefixes,
               "http_status": res.status_counts, "first_block_after_ok_pages": res.first_block_at,
               "stopped_because_blocked": res.stopped_blocked, "blocked_samples": res.blocked_samples,
               "fetched_by_path": dict(res.fetched_prefixes.most_common(40)),
               "relevant_urls": sorted({x.url for x in res.sections})}
    log_summary(report)

    if s.dry_run:
        report["sections"] = [{"url": x.url, "heading": x.heading, "score": round(x.score, 1),
                               "preview": x.text[:300]} for x in
                              sorted(res.sections, key=lambda x: -x.score)]
        write_json(DATA_DIR / "reports" / f"{slug}.dryrun.json", report)
        est = report["est_tokens_in"] / 1e6 * s.price_in + report["est_tokens_in"] * 0.35 / 1e6 * s.price_out
        if not any(str(k).startswith("2") for k in res.status_counts):
            log.error("%s refused every request (%s); nothing to extract", url, res.status_counts)
            return False
        log.info("dry run: %d candidate sections from %d pages; est. LLM cost ~$%.2f. Report: %s",
                 len(res.sections), res.pages_fetched, est, f"data/reports/{slug}.dryrun.json")
        return True

    if not any(str(k).startswith("2") for k in res.status_counts):
        log.error("%s refused every request (HTTP %s). The site is blocking this crawler, "
                  "so nothing was saved.", url, res.status_counts)
        write_json(DATA_DIR / "reports" / f"{slug}.failed.json", report)
        return False

    cache = Cache(DATA_DIR / "cache" / f"{slug}.json", s.model)
    ex = Extractor(s)
    records = await ex.run(res.university, res.sections, cache)
    cache.prune({x.hash for x in res.sections})
    cache.save()
    scholarships = merge_records(records, res.university, url, scraped_at)

    out_path = DATA_DIR / "universities" / f"{slug}.json"
    prev = load_json(out_path, None)
    if prev and prev.get("scholarships") and not scholarships:
        log.error("found 0 scholarships but %d were saved before; keeping previous data",
                  len(prev["scholarships"]))
        return False

    report |= {"llm_calls": ex.stats.calls, "llm_failures": ex.stats.failures,
               "llm_errors": ex.stats.errors[:20], "cached_sections": ex.stats.cached_sections,
               "new_sections": ex.stats.new_sections, "input_tokens": ex.stats.input_tokens,
               "output_tokens": ex.stats.output_tokens, "cost_usd": round(ex.stats.cost(s), 4),
               "scholarships": len(scholarships), "seconds": round(time.time() - t0)}
    write_json(DATA_DIR / "reports" / f"{slug}.json", report)
    write_json(out_path, {"name": res.university, "url": url, "slug": slug, "scraped_at": scraped_at,
                          "stats": report, "scholarships": scholarships})
    register(url, res.university, slug, scraped_at, len(scholarships))
    log.info("%s: %d scholarships, %d LLM calls, $%.3f, %ds", res.university, len(scholarships),
             ex.stats.calls, ex.stats.cost(s), report["seconds"])
    return True


def main(argv=None):
    ap = argparse.ArgumentParser(description="Scholarship Atlas scraper")
    ap.add_argument("urls", nargs="*", help="university homepage URL(s)")
    ap.add_argument("--all", action="store_true", help="re-scrape all registered universities")
    ap.add_argument("--rebuild", action="store_true", help="only rebuild site/data/scholarships.json")
    ap.add_argument("--name", help="override university display name")
    ap.add_argument("--max-pages", type=int, default=Settings.max_pages)
    ap.add_argument("--concurrency", type=int, default=Settings.concurrency)
    ap.add_argument("--delay", type=float, default=Settings.delay)
    ap.add_argument("--seed", action="append", default=[], help="extra start URL (repeatable)")
    ap.add_argument("--js", action="store_true", help="render JS-heavy pages with Playwright")
    ap.add_argument("--no-pdf", action="store_true")
    ap.add_argument("--model", default=Settings.model)
    ap.add_argument("--dry-run", action="store_true", help="crawl + score only; no LLM calls")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    for noisy in ("httpx", "httpx2", "httpcore", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    s = Settings(max_pages=a.max_pages, concurrency=a.concurrency, delay=a.delay,
                 use_playwright=a.js, follow_pdfs=not a.no_pdf, model=a.model,
                 dry_run=a.dry_run, extra_seeds=a.seed)

    if a.rebuild:
        rebuild_site()
        return
    urls = list(a.urls)
    if a.all:
        urls += [u["url"] for u in load_json(REGISTRY, [])]
    if not urls:
        ap.error("give a URL, --all or --rebuild")
    results = [asyncio.run(scrape_one(u, s, a.name if len(urls) == 1 else None))
               for u in dict.fromkeys(urls)]
    if not s.dry_run:
        rebuild_site()
    if not any(results):
        return 1          # every requested university failed -> mark the run as failed


if __name__ == "__main__":
    sys.exit(main())
