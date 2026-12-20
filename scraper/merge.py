"""Clean, filter and de-duplicate extracted records."""
from __future__ import annotations

import hashlib
import re
from datetime import date

MASTERS_LEVELS = {"masters_taught", "masters_research", "postgraduate_unspecified", "unspecified"}
STOP = re.compile(r"\b(the|scholarships?|awards?|bursar(y|ies)|programme|program|for|of|and|in|at)\b")


def norm_name(name: str) -> str:
    n = name.lower()
    n = re.sub(r"\(.*?\)", " ", n)
    n = STOP.sub(" ", n)
    n = re.sub(r"[^a-z0-9]+", " ", n)
    return " ".join(n.split())


def norm_year(y: str) -> str:
    m = re.search(r"(20\d\d)\s*[/\-–]\s*(\d{2,4})", y or "")
    if m:
        return f"{m.group(1)}/{m.group(2)[-2:]}"
    m = re.search(r"20\d\d", y or "")
    return m.group(0) if m else ""


def masters_relevant(r: dict) -> bool:
    levels = set(r.get("degree_levels") or ["unspecified"])
    return bool(levels & MASTERS_LEVELS)


def filled(r: dict) -> int:
    n = 0
    for v in r.values():
        if isinstance(v, dict):
            n += sum(1 for x in v.values() if x)
        elif v:
            n += 1
    return n


ELIG_LABELS = {"fee_status": "Fee status", "nationality": "Nationality", "academic": "Academic",
               "subject": "Subject", "experience": "Experience", "english": "English",
               "financial_need": "Financial need", "other": ""}


def eligibility_text(e) -> str:
    """One eligibility string. Older records stored separate fields; join those."""
    if isinstance(e, dict):
        parts = []
        for k, label in ELIG_LABELS.items():
            v = (e.get(k) or "").strip()
            if v:
                parts.append(f"{label}: {v}" if label else v)
        return "; ".join(parts)
    return (e or "").strip()


def clean(r: dict) -> dict:
    r = dict(r)
    r["eligibility"] = eligibility_text(r.get("eligibility"))
    r["academic_year"] = norm_year(r.get("academic_year", "")) or r.get("academic_year", "")
    # amount_value -> number
    digits = re.sub(r"[^\d.]", "", r.get("amount_value") or "")
    try:
        r["amount_value"] = float(digits) if digits else None
    except ValueError:
        r["amount_value"] = None
    # deadline_date must be a real ISO date
    d = r.get("deadline_date") or ""
    try:
        r["deadline_date"] = date.fromisoformat(d).isoformat() if d else ""
    except ValueError:
        r["deadline_date"] = ""
    for k in ("courses", "documents", "evidence", "benefits", "degree_levels"):
        r[k] = list(dict.fromkeys(x.strip() for x in (r.get(k) or []) if x and x.strip()))
    r["name"] = (r.get("name") or "").strip() or "Unnamed award"
    return r


def merge_records(records: list[dict], university: str, uni_url: str, scraped_at: str) -> list[dict]:
    groups: dict[str, dict] = {}
    for raw in records:
        r = clean(raw)
        if not masters_relevant(r):
            continue
        key_parts = [norm_name(r["name"]), r["academic_year"]]
        if r["name"].lower().startswith(("unnamed", "department", "school")) or len(norm_name(r["name"])) < 4:
            key_parts += [r.get("department", "").lower(), r.get("amount_text", "").lower(),
                          (r["source_urls"] or [""])[0]]
        key = "|".join(key_parts)
        if key not in groups:
            groups[key] = r
            continue
        base = groups[key]
        best, other = (r, base) if filled(r) > filled(base) else (base, r)
        merged = dict(best)
        for k, v in other.items():
            if not merged.get(k) and v:
                merged[k] = v
        for k in ("source_urls", "evidence", "courses", "documents", "benefits", "degree_levels"):
            merged[k] = list(dict.fromkeys((best.get(k) or []) + (other.get(k) or [])))
        groups[key] = merged

    out = []
    for key, r in groups.items():
        r.pop("_sections", None)
        r["university"] = university
        r["university_url"] = uni_url
        r["last_seen"] = scraped_at
        r["id"] = hashlib.sha1(f"{university}|{key}".encode()).hexdigest()[:12]
        out.append(r)
    out.sort(key=lambda x: (x["name"].lower(), x["academic_year"]))
    return out
