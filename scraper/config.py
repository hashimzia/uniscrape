"""Central settings. Override most of these from the CLI (python -m scraper.run --help)."""
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
SITE_DATA = ROOT / "site" / "data" / "scholarships.json"

USER_AGENT = (
    "ScholarshipAtlasBot/0.1 (+personal research tool; respects robots.txt; "
    "collects publicly listed scholarship information)"
)


@dataclass
class Settings:
    # Crawl
    max_pages: int = 800             # safety cap per university
    min_pages: int = 150             # always crawl at least this many before early stopping
    stop_after_dry: int = 150        # stop after this many pages in a row with no new funding content
    prune_after: int = 30            # once a site section (/a/b) has had this many pages fetched...
    prune_min_yield: float = 0.05    # ...skip the rest of it if under 5% of them had funding content
    max_depth: int = 6
    concurrency: int = 3             # parallel workers (still limited by `delay`)
    delay: float = 1.0               # min seconds between ANY two requests to the site (global)
    timeout: float = 25.0
    max_sitemap_urls: int = 200_000
    follow_pdfs: bool = True
    use_playwright: bool = False     # render JS-heavy pages with Chromium as fallback
    min_link_score: float = 1.0      # links scoring below this are not followed (after depth 1)

    # LLM
    provider: str = "anthropic"
    model: str = "claude-haiku-5-5"
    llm_concurrency: int = 8
    batch_chars: int = 40_000        # ~10k tokens of section text per LLM call
    max_section_chars: int = 12_000
    max_output_tokens: int = 8_000
    # USD per 1M tokens (Haiku 5.5, prompts < 100k tokens)
    price_in: float = 0.10
    price_out: float = 0.50

    # Behaviour
    dry_run: bool = False            # crawl + score only, no LLM calls
    extra_seeds: list[str] = field(default_factory=list)
