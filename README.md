# Scholarship Atlas

Give it a university homepage. It finds master's scholarships across the site (funding pages,
course pages, department pages, PDFs), extracts the details with Claude Haiku 5.5, and publishes
a searchable dashboard where every award links back to its official source.

```
GitHub Actions (scrape on demand + weekly)  ──commit──▶  repo: site/data/scholarships.json  ──▶  Vercel (static site)
```

No server, no database. Cost: Vercel and Actions free tiers; roughly $0.50 of Haiku per
university on the first run, much less on refreshes (unchanged sections are cached).

## Setup (once)

1. **Create a GitHub repo** and push this folder:
   ```bash
   git init && git add . && git commit -m "Scholarship Atlas"
   git branch -M main
   git remote add origin https://github.com/<you>/scholarship-atlas.git
   git push -u origin main
   ```
2. **Add your API key**: repo → Settings → Secrets and variables → Actions → New repository secret
   → name `ANTHROPIC_API_KEY`, value from https://platform.claude.com.
3. **Allow the workflow to push**: Settings → Actions → General → Workflow permissions →
   *Read and write permissions*.
4. **Deploy on Vercel**: vercel.com → Add New → Project → import the repo → Framework preset
   *Other* → Deploy. `vercel.json` already points it at `site/`. Every data commit redeploys it.

## Scrape a university

Actions → **Scrape university** → Run workflow → paste `https://www.imperial.ac.uk/` → Run.

- **Dry run** first if you want: crawls without calling Claude and uploads a report
  (`crawl-reports` artifact) listing every candidate section and the estimated cost.
- **Leave URL empty** to refresh every university already scraped. This also runs every Monday.
- Runs take ~5–15 min. The crawl follows robots.txt (including Crawl-delay; 1 request/sec if none is set), stops once ~150 pages in a row add nothing new, and skips site sections that keep yielding nothing. 800 pages is a safety cap.

Mobile: the GitHub app can trigger workflows too.

## Run locally (optional)

```bash
pip install -r requirements.txt
python -m playwright install chromium          # only needed for --js
export ANTHROPIC_API_KEY=sk-ant-...
python -m scraper.run https://www.imperial.ac.uk/ --js            # full run
python -m scraper.run https://www.imperial.ac.uk/ --dry-run      # no LLM, see data/reports/
python -m scraper.run --rebuild                                   # regenerate site data
cd site && python -m http.server 8000                             # view at localhost:8000
```

Useful flags: `--max-pages 3000`, `--seed <url>` (extra start page, e.g. a department funding
page the crawler missed), `--name "Imperial College London"`, `--no-pdf`, `-v`.

## How it works

| Step | File | What it does |
|---|---|---|
| Discover | `scraper/discover.py` | Reads sitemaps as a URL inventory; keeps funding-looking URLs and master's course pages; tries common funding paths |
| Crawl | `scraper/crawl.py` | Best-first crawl inside the university's domain. Links scored by URL + anchor text; pages with funding content boost their outlinks. Page budget, robots.txt, rate limit |
| Score | `scraper/sections.py` | Splits each page by headings, drops nav/footer/repeated blocks, keyword-scores each section (scholarship, bursary, £ amounts, eligibility, deadline…). Dedicated funding pages are kept whole |
| Extract | `scraper/extract.py` | Batches relevant sections (~10k tokens) into Haiku 5.5 calls with a strict JSON schema. Missing info stays empty; evidence quotes included. Cached per section in `data/cache/` |
| Merge | `scraper/merge.py` | Keeps master's-relevant awards, de-duplicates the same award found on several pages, merges their source URLs |
| Dashboard | `site/` | Static HTML/JS: search, filters, sort, detail panel with sources, CSV export, shareable URLs |

Outputs per university: `data/universities/<slug>.json` (records), `data/reports/<slug>.json`
(pages crawled, LLM calls, cost, errors).

## Tuning

- Missing awards from a section of the site → add `--seed` with that page, or raise `--max-pages`.
- Too much noise → raise the threshold in `section_relevant()` (`sections.py`).
- Change model/effort/batch size → `scraper/config.py` and `extract.py`.
- Changing the prompt? Bump `PROMPT_VERSION` in `extract.py` to invalidate the cache.

## Tests

```bash
python -m pytest -q tests/
```
Runs the crawler against a local mock university site with a fake LLM (no network, no cost).
