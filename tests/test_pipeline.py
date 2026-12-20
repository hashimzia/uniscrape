"""End-to-end test against the local fixture site with a fake LLM client.

Run:  python -m pytest -q tests/
"""
import asyncio
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost")
os.environ.setdefault("no_proxy", "127.0.0.1,localhost")

from scraper import config, extract, run  # noqa: E402
from scraper.config import Settings  # noqa: E402
from scraper.crawl import crawl  # noqa: E402

URL = "http://127.0.0.1:8766/"


@pytest.fixture(scope="module", autouse=True)
def server():
    p = subprocess.Popen([sys.executable, str(ROOT / "tests" / "serve_fixture.py"), "8766"])
    time.sleep(0.8)
    yield
    p.terminate()


class FakeMessages:
    """Pretends to be Claude: emits one record per section that names an award."""

    def __init__(self):
        self.calls = []

    async def create(self, **kw):
        self.calls.append(kw)
        assert kw["output_config"]["format"]["type"] == "json_schema"
        user = kw["messages"][0]["content"]
        recs = []
        for sid, body in re.findall(r'<section id="(S\d+)"[^>]*>\n(.*?)\n</section>', user, re.S):
            m = re.search(r"([A-Z][\w]+(?: [A-Z][\w]+)* (?:Scholarship|awards))", body)
            if not m or "Explore" in body:
                continue
            money = re.search(r"£([\d,]+)", body)
            rec = {k: "" for k in extract.RECORD["properties"]}
            rec.update(section_ids=[sid], name=m.group(1), degree_levels=["masters_taught"],
                       benefits=[], courses=[], documents=[], evidence=[body[:60]],
                       funding_source="university", programme_scope="all_masters",
                       application_type="unknown",
                       eligibility={k: "" for k in extract.RECORD["properties"]["eligibility"]["properties"]},
                       amount_value=money.group(1) if money else "", academic_year="2027/28")
            recs.append(rec)
        return SimpleNamespace(
            stop_reason="end_turn",
            usage=SimpleNamespace(input_tokens=len(user) // 4, output_tokens=200),
            content=[SimpleNamespace(type="text", text=json.dumps({"scholarships": recs}))])


def test_schema_within_structured_output_limits():
    s = json.dumps(extract.SCHEMA)
    assert '"null"' not in s and "anyOf" not in s          # no union types
    def check(o):
        if isinstance(o, dict):
            if o.get("type") == "object":
                assert o["additionalProperties"] is False
                assert set(o["required"]) == set(o["properties"])   # no optional params
            for v in o.values():
                check(v)
        elif isinstance(o, list):
            for v in o:
                check(v)
    check(extract.SCHEMA)


def test_crawl_finds_funding_and_respects_robots():
    res = asyncio.run(crawl(URL, Settings(delay=0)))
    urls = {s.url for s in res.sections}
    assert any("global-excellence" in u for u in urls)
    assert any("computing-msc" in u for u in urls)          # course-page section
    assert any(u.endswith(".pdf") for u in urls)            # PDF
    assert not any("news" in u or "history-ma" in u for u in urls)
    assert not any("/private" in u for u in urls)
    assert res.university == "Example University"


def test_full_run_with_fake_llm(tmp_path, monkeypatch):
    monkeypatch.setattr(run, "DATA_DIR", tmp_path)
    monkeypatch.setattr(run, "REGISTRY", tmp_path / "universities.json")
    monkeypatch.setattr(run, "SITE_DATA", tmp_path / "site.json")
    fake = FakeMessages()
    monkeypatch.setattr(run, "Extractor",
                        lambda s: extract.Extractor(s, client=SimpleNamespace(messages=fake)))

    s = Settings(delay=0)
    asyncio.run(run.scrape_one(URL, s))
    run.rebuild_site()
    site = json.loads((tmp_path / "site.json").read_text())
    names = {r["name"] for r in site["scholarships"]}
    assert "Global Excellence Scholarship" in names
    assert any("Computing Excellence" in n for n in names)
    ge = next(r for r in site["scholarships"] if r["name"] == "Global Excellence Scholarship")
    assert ge["amount_value"] == 10000 and ge["source_urls"]
    first_calls = len(fake.calls)
    assert first_calls >= 1

    # second run: everything cached -> no new LLM calls
    asyncio.run(run.scrape_one(URL, s))
    assert len(fake.calls) == first_calls
    report = json.loads((tmp_path / "reports" / "127-0-0-1.json").read_text())
    assert report["new_sections"] == 0 and report["cached_sections"] > 0
