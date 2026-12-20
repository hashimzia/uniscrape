"""LLM extraction: turn candidate sections into structured scholarship records (Claude Haiku 5.5,
JSON structured outputs). Results are cached per section, so re-runs only pay for new/changed text."""
from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

from .config import Settings
from .sections import Section

log = logging.getLogger(__name__)
PROMPT_VERSION = "v1"

S = {"type": "string"}
ARR = {"type": "array", "items": S}


def enum(*vals):
    return {"type": "string", "enum": list(vals)}


def obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


RECORD = obj({
    "section_ids": ARR,
    "name": S,
    "provider": S,
    "funding_source": enum("university", "department", "course", "external", "government", "unknown"),
    "degree_levels": {"type": "array", "items": enum(
        "masters_taught", "masters_research", "postgraduate_unspecified", "phd", "undergraduate", "unspecified")},
    "academic_year": S,
    "summary": S,
    "amount_text": S,
    "amount_value": S,
    "currency": S,
    "benefits": {"type": "array", "items": enum(
        "full_tuition", "partial_tuition", "stipend", "living_costs", "accommodation", "travel",
        "research_costs", "other")},
    "number_of_awards": S,
    "duration": S,
    "eligibility": S,
    "programme_scope": enum("all_postgraduate", "all_masters", "department", "specific_courses",
                            "subject_area", "unspecified"),
    "programmes_text": S,
    "courses": ARR,
    "department": S,
    "application_type": enum("separate_application", "automatic_consideration", "nomination", "unknown"),
    "application_process": S,
    "documents": ARR,
    "application_url": S,
    "deadline_text": S,
    "deadline_date": S,
    "opening_date": S,
    "selection_criteria": S,
    "renewal": S,
    "restrictions": S,
    "evidence": ARR,
})
SCHEMA = obj({"scholarships": {"type": "array", "items": RECORD}})

SYSTEM = """You extract scholarship and funding records from text scraped from a university website.

Rules:
- Only use information explicitly present in the given sections. Never guess or use outside knowledge.
- Any field not stated in the text is "" (empty string) or [] (empty array). Never write "N/A", "unknown" or invent defaults.
- Create one record per distinct award (a named scholarship, bursary, studentship, fee waiver/discount, fellowship or external funding scheme the page describes). If one award has different values per academic year that are listed separately, make one record per year.
- Skip generic statements with no concrete award (e.g. "funding may be available", "see our funding page"), loans unless described as a specific scheme, and pure tuition fee tables.
- Include awards for any degree level, but set degree_levels accurately; use "unspecified" only when the text gives no hint. A master's course page offering an award implies masters_taught (or masters_research for MRes).
- External schemes (Chevening, Commonwealth, government loans/scholarships, company sponsors) mentioned with concrete details count: funding_source "external"/"government".
- section_ids: ids of the sections the record comes from.
- amount_value: the main monetary amount as plain digits only (e.g. "10000"), "" if none or if the amount is only a percentage. amount_text: the amount as written, short.
- deadline_date: ISO YYYY-MM-DD only when day, month and year are all determinable from the text (an academic year like 2027/28 with "January" deadline is NOT enough unless the year is stated). Otherwise "". deadline_text: the deadline as written.
- application_url: a URL only if it literally appears in the text.
- eligibility: every stated criterion in one string, each as a short faithful clause, separated by "; " (e.g. "Overseas fee status; first-class degree or equivalent; offer for a full-time MSc in the Department of Computing"). Cover fee status, nationality/residency, academic record, subject or course, experience, English, financial need and anything else stated. "" if none.
- programme_scope: what programmes the award covers, per the text. courses: named courses if listed.
- summary: one plain sentence describing the award.
- evidence: 1-3 short verbatim quotes (max 25 words each) supporting the amount and eligibility.
- If no section describes a concrete award, return {"scholarships": []}."""


@dataclass
class ExtractStats:
    calls: int = 0
    cached_sections: int = 0
    new_sections: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    failures: int = 0
    errors: list[str] = field(default_factory=list)

    def cost(self, s: Settings) -> float:
        return self.input_tokens / 1e6 * s.price_in + self.output_tokens / 1e6 * s.price_out


class Cache:
    def __init__(self, path: Path, model: str):
        self.path = path
        self.key = f"{model}:{PROMPT_VERSION}"
        self.data: dict = {"key": self.key, "sections": {}}
        if path.exists():
            d = json.loads(path.read_text())
            if d.get("key") == self.key:
                self.data = d

    def get(self, h: str):
        return self.data["sections"].get(h)

    def put(self, h: str, url: str, records: list[dict]):
        self.data["sections"][h] = {"url": url, "records": records}

    def prune(self, keep: set[str]):
        self.data["sections"] = {h: v for h, v in self.data["sections"].items() if h in keep}

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=0))


def make_batches(sections: list[Section], max_chars: int) -> list[list[Section]]:
    batches, cur, size = [], [], 0
    for sec in sorted(sections, key=lambda x: x.url):   # keep a page's sections together
        n = len(sec.text) + 300
        if cur and size + n > max_chars:
            batches.append(cur)
            cur, size = [], 0
        cur.append(sec)
        size += n
    if cur:
        batches.append(cur)
    return batches


def render_batch(university: str, batch: list[Section]) -> str:
    parts = [f"University: {university}\n"]
    for i, sec in enumerate(batch, 1):
        parts.append(
            f'<section id="S{i}" url="{sec.url}" page_title="{sec.page_title}" heading="{sec.heading}">\n'
            f"{sec.text}\n</section>")
    return "\n\n".join(parts)


class Extractor:
    def __init__(self, s: Settings, client=None):
        self.s = s
        self.stats = ExtractStats()
        if client is None:
            import anthropic
            if not os.environ.get("ANTHROPIC_API_KEY"):
                raise SystemExit("ANTHROPIC_API_KEY is not set (or use --dry-run).")
            client = anthropic.AsyncAnthropic(max_retries=6)
        self.client = client
        self.sem = asyncio.Semaphore(s.llm_concurrency)

    async def _call(self, university: str, batch: list[Section]) -> list[dict]:
        async with self.sem:
            resp = await self.client.messages.create(
                model=self.s.model,
                max_tokens=self.s.max_output_tokens,
                system=SYSTEM,
                thinking={"type": "disabled"},
                output_config={"effort": "medium",
                               "format": {"type": "json_schema", "schema": SCHEMA}},
                messages=[{"role": "user", "content": render_batch(university, batch)}],
            )
        self.stats.calls += 1
        self.stats.input_tokens += resp.usage.input_tokens
        self.stats.output_tokens += resp.usage.output_tokens
        if resp.stop_reason == "max_tokens" and len(batch) > 1:
            mid = len(batch) // 2
            a, b = await asyncio.gather(self._call(university, batch[:mid]),
                                        self._call(university, batch[mid:]))
            return a + b
        if resp.stop_reason != "end_turn":
            raise RuntimeError(f"stop_reason={resp.stop_reason}")
        text = "".join(b.text for b in resp.content if b.type == "text")
        recs = json.loads(text)["scholarships"]
        # map S-ids back to real sections
        for r in recs:
            ids = [int(x[1:]) - 1 for x in r.get("section_ids", []) if x[1:].isdigit()]
            ids = [i for i in ids if 0 <= i < len(batch)] or [0]
            r["_sections"] = sorted({batch[i].hash for i in ids})
            r["source_urls"] = list(dict.fromkeys(batch[i].url for i in ids))
            r.pop("section_ids", None)
        return recs

    async def run(self, university: str, sections: list[Section], cache: Cache) -> list[dict]:
        todo, records = [], []
        for sec in sections:
            hit = cache.get(sec.hash)
            if hit is not None:
                self.stats.cached_sections += 1
                records.extend(hit["records"])
            else:
                todo.append(sec)
        self.stats.new_sections = len(todo)
        batches = make_batches(todo, self.s.batch_chars)
        log.info("LLM: %d new sections in %d batches (%d cached)", len(todo), len(batches),
                 self.stats.cached_sections)

        async def one(batch):
            try:
                recs = await self._call(university, batch)
            except Exception as e:
                self.stats.failures += 1
                self.stats.errors.append(f"{type(e).__name__}: {str(e)[:200]}")
                log.warning("batch failed (%d sections): %s", len(batch), e)
                return []
            by_sec: dict[str, list] = {sec.hash: [] for sec in batch}
            for r in recs:
                by_sec[r["_sections"][0]].append(r)
            for sec in batch:
                cache.put(sec.hash, sec.url, by_sec[sec.hash])
            return recs

        done = 0
        for coro in asyncio.as_completed([one(b) for b in batches]):
            records.extend(await coro)
            done += 1
            if done % 10 == 0:
                cache.save()
                log.info("LLM progress %d/%d batches, $%.3f so far", done, len(batches),
                         self.stats.cost(self.s))
        cache.save()
        return records
