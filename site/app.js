/* Scholarship Atlas dashboard — static, no build step. Data: data/scholarships.json */
(() => {
  "use strict";

  const PAGE = 60;
  const TODAY = new Date(); TODAY.setHours(0, 0, 0, 0);
  const SOON_DAYS = 30;

  const LABELS = {
    status: { ahead: "Deadline ahead", soon: "Closing within 30 days", past: "Deadline passed", none: "No exact date" },
    benefit: { full_tuition: "Full tuition", partial_tuition: "Partial tuition", stipend: "Living costs / stipend", extras: "Travel, housing or other" },
    fee: { overseas: "Overseas / international", home: "Home (UK)", open: "Not restricted / not stated" },
    level: { masters_taught: "Taught master's", masters_research: "Research master's", postgraduate_unspecified: "Any postgraduate", unspecified: "Not stated" },
    apply: { separate_application: "Separate application", automatic_consideration: "Considered automatically", nomination: "Nomination", unknown: "Not stated" },
  };
  const BENEFIT_TEXT = {
    full_tuition: "Full tuition", partial_tuition: "Partial tuition", stipend: "Stipend",
    living_costs: "Living costs", accommodation: "Accommodation", travel: "Travel",
    research_costs: "Research costs", other: "Other support",
  };
  const SCOPE_TEXT = {
    all_postgraduate: "All postgraduate programmes", all_masters: "All master's programmes",
    department: "Programmes in a department", specific_courses: "Specific courses",
    subject_area: "A subject area", unspecified: "",
  };
  // eligibility is one string of "; "-separated criteria (older data had separate fields)
  const ELIG_OLD = [["fee_status", "Fee status"], ["nationality", "Nationality"], ["academic", "Academic"],
    ["subject", "Subject"], ["experience", "Experience"], ["english", "English"],
    ["financial_need", "Financial need"], ["other", ""]];
  const eligText = (r) => {
    const e = r.eligibility;
    if (e && typeof e === "object")
      return ELIG_OLD.map(([k, l]) => (e[k] ? (l ? `${l}: ${e[k]}` : e[k]) : "")).filter(Boolean).join("; ");
    return (e || "").trim();
  };

  const $ = (id) => document.getElementById(id);
  const el = {
    q: $("q"), list: $("list"), count: $("count"), empty: $("empty"), more: $("more"),
    sort: $("sort"), uni: $("fUni"), tagline: $("tagline"), detail: $("detail"),
    detailInner: $("detailInner"), scrim: $("scrim"), uniLine: $("universitiesLine"),
    home: $("home"), grid: $("uniGrid"), homeEmpty: $("homeEmpty"), browse: $("browse"),
    uniHead: $("uniHead"), uniFilter: $("uniFilter"),
  };
  const groups = { status: $("fStatus"), benefit: $("fBenefit"), fee: $("fFee"), level: $("fLevel"), apply: $("fApply") };

  let DATA = { scholarships: [], universities: [] };
  let state = { q: "", uni: "", sort: "relevance", status: [], benefit: [], fee: [], level: [], apply: [], id: "" };
  let shown = PAGE;
  let UNIS = {};               // slug -> university info
  let lastFocus = null;

  // ---------------------------------------------------------------- helpers
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const safeUrl = (u) => { try { const x = new URL(u); return /^https?:$/.test(x.protocol) ? x.href : ""; } catch { return ""; } };
  const host = (u) => { try { return new URL(u).hostname.replace(/^www\./, ""); } catch { return u; } };
  const clip = (s, n) => (s && s.length > n ? s.slice(0, n - 1).trimEnd() + "…" : s || "");
  const fmtDate = (d) => d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });

  const CURRENCY = { "£": "GBP", "$": "USD", "€": "EUR", "¥": "JPY", POUNDS: "GBP", GBP: "GBP", USD: "USD", EUR: "EUR", CAD: "CAD", AUD: "AUD", AED: "AED", CHF: "CHF", SGD: "SGD", HKD: "HKD", JPY: "JPY" };
  function currencyCode(r) {
    const c = (r.currency || "").trim().toUpperCase();
    if (CURRENCY[c]) return CURRENCY[c];
    const m = (r.amount_text || "").match(/[£$€¥]/);
    return m ? CURRENCY[m[0]] : "";
  }
  function money(r) {
    if (r.amount_value == null) return "";
    const code = currencyCode(r);
    if (!code) return r.amount_value.toLocaleString("en-GB");
    try { return new Intl.NumberFormat("en-GB", { style: "currency", currency: code, currencyDisplay: "narrowSymbol", maximumFractionDigits: 0 }).format(r.amount_value); }
    catch { return `${code} ${r.amount_value.toLocaleString("en-GB")}`; }
  }

  function derive(r) {
    const d = r.deadline_date ? new Date(r.deadline_date + "T00:00:00") : null;
    let status = "none";
    if (d && !isNaN(d)) {
      const days = (d - TODAY) / 864e5;
      status = days < 0 ? "past" : days <= SOON_DAYS ? "soon" : "ahead";
    }
    const benefits = new Set(r.benefits || []);
    const bset = [];
    if (benefits.has("full_tuition")) bset.push("full_tuition");
    if (benefits.has("partial_tuition")) bset.push("partial_tuition");
    if (benefits.has("stipend") || benefits.has("living_costs")) bset.push("stipend");
    if (["accommodation", "travel", "research_costs", "other"].some((b) => benefits.has(b))) bset.push("extras");

    r.eligibility = eligText(r);
    const fee = r.eligibility;
    const fset = [];
    if (/overseas|international (fee|student|applicant)|non-uk|outside the uk|non-eu/i.test(fee)) fset.push("overseas");
    if (/home(-| )fee|home (student|status|applicant)|fee status: home|uk national|uk resident|british citizen/i.test(fee)) fset.push("home");
    if (!fset.length) fset.push("open");

    const levels = (r.degree_levels || []).filter((l) => LABELS.level[l]);
    const elig = r.eligibility;
    r._uni = r.university_slug || (DATA.universities.find((u) => u.name === r.university) || {}).slug || r.university;
    r._d = d; r._status = status; r._benefit = bset; r._fee = fset;
    r._level = levels.length ? levels : ["unspecified"];
    r._apply = [LABELS.apply[r.application_type] ? r.application_type : "unknown"];
    r._name = (r.name || "").toLowerCase();
    r._text = [r.name, r.university, r.provider, r.summary, r.department, r.programmes_text,
      (r.courses || []).join(" "), elig, r.amount_text, r.academic_year].join(" ").toLowerCase();
    return r;
  }

  // ---------------------------------------------------------------- filtering
  function tokens() { return state.q.toLowerCase().split(/\s+/).filter(Boolean); }

  function matches(r, skipGroup) {
    const t = tokens();
    if (t.length && !t.every((w) => r._text.includes(w))) return false;
    if (state.uni && r._uni !== state.uni) return false;
    for (const g of Object.keys(groups)) {
      if (g === skipGroup || !state[g].length) continue;
      const vals = g === "status" ? [r._status] : r["_" + g];
      if (!state[g].some((v) => vals.includes(v))) return false;
    }
    return true;
  }

  function relevance(r) {
    const t = tokens();
    let s = 0;
    for (const w of t) { if (r._name.includes(w)) s += 3; if (r._text.includes(w)) s += 1; }
    return s;
  }

  function sorted(rows) {
    const by = state.sort;
    const name = (a, b) => a._name.localeCompare(b._name);
    const cmp = {
      relevance: (a, b) => relevance(b) - relevance(a) || statusRank(a) - statusRank(b) || name(a, b),
      deadline: (a, b) => deadlineKey(a) - deadlineKey(b) || name(a, b),
      amount: (a, b) => (b.amount_value ?? -1) - (a.amount_value ?? -1) || name(a, b),
      name,
      university: (a, b) => a.university.localeCompare(b.university) || name(a, b),
    }[by] || name;
    return rows.slice().sort(cmp);
  }
  const statusRank = (r) => ({ soon: 0, ahead: 1, none: 2, past: 3 }[r._status]);
  const deadlineKey = (r) => r._status === "past" ? 9e15 + -r._d : r._d ? +r._d : 8e15;

  // ---------------------------------------------------------------- rendering
  function renderChips() {
    for (const [g, box] of Object.entries(groups)) {
      const counts = {};
      for (const r of DATA.scholarships) {
        if (!matches(r, g)) continue;
        const vals = g === "status" ? [r._status] : r["_" + g];
        for (const v of vals) counts[v] = (counts[v] || 0) + 1;
      }
      box.innerHTML = Object.entries(LABELS[g]).map(([v, label]) => {
        const on = state[g].includes(v);
        const n = counts[v] || 0;
        if (!n && !on) return "";
        return `<button type="button" class="chip" data-g="${g}" data-v="${v}" aria-pressed="${on}">${esc(label)}<span class="n">${n}</span></button>`;
      }).join("") || `<span class="row-meta">None in these results</span>`;
    }
  }

  function amountCell(r) {
    const m = money(r);
    if (m) return `<span class="big">${esc(m)}</span><span class="sub">${esc(clip(subAmount(r), 40))}</span>`;
    if (r.amount_text) return `<span class="big wordy">${esc(clip(r.amount_text, 48))}</span>`;
    const b = (r.benefits || []).map((x) => BENEFIT_TEXT[x]).filter(Boolean);
    if (b.length) return `<span class="big wordy">${esc(b.slice(0, 2).join(" + "))}</span>`;
    return `<span class="big unknown">Amount not stated</span>`;
  }
  function subAmount(r) {
    const b = (r.benefits || []).filter((x) => x !== "partial_tuition").map((x) => BENEFIT_TEXT[x]);
    return b.length ? b.join(", ").toLowerCase() : (r.number_of_awards ? `${r.number_of_awards} awards` : "");
  }
  function deadlineCell(r) {
    const when = r._d ? fmtDate(r._d) : clip(r.deadline_text, 42) || "Not stated";
    const label = r._status === "none" && r.deadline_text ? "Year or day not stated" : LABELS.status[r._status];
    return `<span class="when">${esc(when)}</span><span class="state ${r._status}">${esc(label)}</span>`;
  }

  // every row links straight to the page(s) the details were taken from
  function sourceLine(r) {
    const urls = (r.source_urls || []).map(safeUrl).filter(Boolean);
    if (!urls.length) return "";
    const u = new URL(urls[0]);
    const label = host(urls[0]) + decodeURIComponent(u.pathname).replace(/\/$/, "");
    const more = urls.length > 1 ? ` <span class="src-more">and ${urls.length - 1} more ${urls.length === 2 ? "page" : "pages"}</span>` : "";
    return `<p class="row-source">Source: <a href="${esc(urls[0])}" target="_blank" rel="noopener" title="${esc(urls[0])}">${esc(clip(label, 90))}</a>${more}</p>`;
  }

  function rowHtml(r) {
    const meta = [state.uni ? "" : r.university, r.department, r.academic_year].filter(Boolean).join(", ");
    const tags = [];
    const scope = SCOPE_TEXT[r.programme_scope];
    if (r.courses?.length) tags.push(r.courses.length === 1 ? r.courses[0] : `${r.courses.length} named courses`);
    else if (scope) tags.push(scope);
    if (r._fee[0] !== "open") tags.push(r._fee.map((f) => LABELS.fee[f]).join(" or ") + " fee status");
    if (r.application_type === "automatic_consideration") tags.push("No separate application");
    if (r.funding_source === "external" || r.funding_source === "government") tags.push("External funder");
    return `<li><button type="button" class="row${r._status === "past" ? " is-past" : ""}" data-id="${esc(r.id)}">
      <span><span class="row-name">${esc(r.name)}</span><span class="row-meta">${esc(meta)}</span>
      ${r.summary ? `<span class="row-summary">${esc(r.summary)}</span>` : ""}
      ${tags.length ? `<span class="tags">${tags.map((t) => `<span class="tag">${esc(clip(t, 60))}</span>`).join("")}</span>` : ""}</span>
      <span class="deadline">${deadlineCell(r)}</span>
      <span class="amount">${amountCell(r)}</span></button>${sourceLine(r)}</li>`;
  }

  const filtersActive = () => Object.keys(groups).some((g) => state[g].length);
  const isHome = () => !state.uni && !state.q && !filtersActive();
  const ago = (iso) => {
    if (!iso) return "";
    const days = Math.floor((TODAY - new Date(new Date(iso).toDateString())) / 864e5);
    return days <= 0 ? "today" : days === 1 ? "yesterday" : days < 30 ? `${days} days ago` : fmtDate(new Date(iso));
  };

  function uniStats(slug) {
    const recs = DATA.scholarships.filter((r) => r._uni === slug);
    const by = (s) => recs.filter((r) => r._status === s).length;
    const top = recs.filter((r) => r.amount_value != null).sort((a, b) => b.amount_value - a.amount_value)[0];
    return { recs, ahead: by("ahead") + by("soon"), soon: by("soon"), past: by("past"), none: by("none"), top };
  }

  function renderHome() {
    const unis = DATA.universities;
    if (!unis.length) {
      el.grid.innerHTML = "";
      el.homeEmpty.hidden = false;
      el.homeEmpty.innerHTML = `<h2>No universities scraped yet</h2>
        <p>Open the repository on GitHub, go to <strong>Actions → Scrape university → Run workflow</strong>, and paste a university homepage such as <code>https://www.imperial.ac.uk/</code>.</p>
        <p>Each scrape appears here as its own entry when the run finishes.</p>`;
      return;
    }
    el.homeEmpty.hidden = true;
    el.grid.innerHTML = unis.map((u) => {
      const s = uniStats(u.slug);
      const url = safeUrl(u.url);
      const details = [
        u.pages_fetched != null ? `${u.pages_fetched.toLocaleString()} pages checked` : "",
        u.pdfs ? `${u.pdfs} PDFs` : "",
        u.cost_usd != null ? `$${u.cost_usd.toFixed(2)} extraction` : "",
        u.seconds ? `${Math.round(u.seconds / 60)} min` : "",
      ].filter(Boolean).join(", ");
      return `<li class="uni">
        <button type="button" class="uni-open" data-uni="${esc(u.slug)}" aria-label="Open ${esc(u.name)}, ${s.recs.length} awards">
          <span class="uni-name">${esc(u.name)}</span>
          <span class="uni-host">${esc(host(url || u.url))}</span>
          <span class="uni-count"><strong>${s.recs.length.toLocaleString()}</strong> ${s.recs.length === 1 ? "award" : "awards"}</span>
          <span class="uni-facts">
            <span><b>${s.ahead}</b> deadline ahead${s.soon ? `, <b class="soon">${s.soon}</b> closing within 30 days` : ""}</span>
            <span><b>${s.none}</b> with no date, <b>${s.past}</b> passed</span>
            ${s.top ? `<span>Largest listed: <b class="money">${esc(money(s.top))}</b></span>` : ""}
          </span>
          <span class="uni-scrape">Scraped ${esc(ago(u.scraped_at))}${details ? `. ${esc(details)}` : ""}</span>
        </button>
      </li>`;
    }).join("");
  }

  function renderUniHead() {
    if (state.uni) {
      const u = UNIS[state.uni] || { name: state.uni };
      const url = safeUrl(u.url);
      const n = DATA.scholarships.filter((r) => r._uni === state.uni).length;
      el.uniHead.innerHTML = `<button type="button" class="back" data-home>All universities</button>
        <h2>${esc(u.name)}</h2>
        <p>${n.toLocaleString()} awards found${u.pages_fetched != null ? ` across ${u.pages_fetched.toLocaleString()} pages` : ""}, scraped ${esc(u.scraped_at ? fmtDate(new Date(u.scraped_at)) : "")}.
        ${url ? `<a href="${esc(url)}" target="_blank" rel="noopener">${esc(host(url))}</a>` : ""}</p>`;
    } else {
      el.uniHead.innerHTML = `<button type="button" class="back" data-home>All universities</button>
        <h2>Searching all universities</h2>`;
    }
    el.uniHead.hidden = false;
  }

  function render() {
    const home = isHome();
    el.home.hidden = !home;
    el.browse.hidden = home;
    if (home) {
      el.q.placeholder = "Search all universities…";
      renderHome();
      writeHash();
      return;
    }
    renderUniHead();
    el.uniFilter.hidden = !!state.uni;
    el.q.placeholder = state.uni ? `Search ${(UNIS[state.uni] || {}).name || "this university"}…` : "Search all universities…";
    const rows = sorted(DATA.scholarships.filter((r) => matches(r)));
    renderChips();
    const total = state.uni ? DATA.scholarships.filter((r) => r._uni === state.uni).length : DATA.scholarships.length;
    el.count.innerHTML = total
      ? `<strong>${rows.length.toLocaleString()}</strong> of ${total.toLocaleString()} awards`
      : "";
    el.list.innerHTML = rows.slice(0, shown).map(rowHtml).join("");
    el.more.hidden = rows.length <= shown;
    el.more.textContent = `Show ${Math.min(PAGE, rows.length - shown)} more`;
    if (!total) {
      el.empty.hidden = false;
      el.empty.innerHTML = `<h2>No scholarships collected yet</h2>
        <p>Open the repository on GitHub, go to <strong>Actions → Scrape university → Run workflow</strong>, and paste a university homepage such as <code>https://www.imperial.ac.uk/</code>.</p>
        <p>This page updates when the run finishes.</p>`;
    } else if (!rows.length) {
      el.empty.hidden = false;
      el.empty.innerHTML = `<h2>No awards match</h2><p>Try fewer words, or clear some filters.</p>
        <button type="button" class="btn-quiet" data-clear>Clear search and filters</button>`;
    } else el.empty.hidden = true;
    el.list.hidden = !rows.length;
    writeHash();
    window._visible = rows;
  }

  // ---------------------------------------------------------------- detail
  // only show facts the source actually states
  function fact(label, value) {
    return value ? `<dt>${esc(label)}</dt><dd>${esc(value)}</dd>` : "";
  }
  function facts(html, emptyMsg) {
    return html.trim() ? `<dl class="facts">${html}</dl>` : `<p class="row-meta">${esc(emptyMsg)}</p>`;
  }

  function openDetail(id, push = true) {
    const r = DATA.scholarships.find((x) => x.id === id);
    if (!r) return;
    lastFocus = document.activeElement;
    state.id = id;
    const m = money(r);
    const benefits = (r.benefits || []).map((b) => BENEFIT_TEXT[b]).filter(Boolean).join(", ");
    const criteria = (r.eligibility || "").split(/;\s+/).map((c) => c.trim()).filter(Boolean);
    const sources = (r.source_urls || []).map(safeUrl).filter(Boolean);
    const applyUrl = safeUrl(r.application_url);
    const scope = SCOPE_TEXT[r.programme_scope];

    el.detailInner.innerHTML = `
      <button type="button" class="btn-quiet d-close" data-close>Close</button>
      <p class="d-uni">${esc([r.university, r.department].filter(Boolean).join(", "))}</p>
      <h2 class="d-name" id="dName">${esc(r.name)}</h2>
      ${r.summary ? `<p class="d-summary">${esc(r.summary)}</p>` : ""}
      <dl class="d-figures">
        <div><dt>Funding</dt><dd class="${m ? "money" : ""}">${esc(m || r.amount_text || benefits || "Not stated")}</dd></div>
        <div><dt>Deadline</dt><dd>${esc(r._d ? fmtDate(r._d) : r.deadline_text || "Not stated")}</dd>
          <dd class="state ${r._status}" style="display:inline-block;font-size:.75rem;font-weight:500;margin-top:.3rem">${esc(LABELS.status[r._status])}</dd></div>
      </dl>
      <section class="d-section"><h3>The award</h3>${facts(
        fact("Amount as written", r.amount_text) + fact("Covers", benefits) +
        fact("Number of awards", r.number_of_awards) + fact("Duration", r.duration) +
        fact("Academic year", r.academic_year) + fact("Renewal", r.renewal) +
        fact("Funded by", r.provider), "No further details on the source page.")}</section>
      <section class="d-section"><h3>Who can apply</h3>
        ${criteria.length ? `<ul class="criteria">${criteria.map((c) => `<li>${esc(c)}</li>`).join("")}</ul>` : `<p class="row-meta">The source doesn't list eligibility criteria.</p>`}
        ${r.restrictions ? `<p style="margin-top:.6rem"><strong>Restrictions:</strong> ${esc(r.restrictions)}</p>` : ""}
      </section>
      <section class="d-section"><h3>Courses covered</h3>
        ${facts(fact("Scope", scope) + fact("Details", r.programmes_text), r.courses?.length ? "" : "The source doesn't say which courses qualify.")}
        ${r.courses?.length ? `<ul style="margin-top:.5rem">${r.courses.map((c) => `<li>${esc(c)}</li>`).join("")}</ul>` : ""}
      </section>
      <section class="d-section"><h3>How to apply</h3>${facts(
        fact("Application", LABELS.apply[r.application_type] !== "Not stated" ? LABELS.apply[r.application_type] : "") +
        fact("Process", r.application_process) + fact("Opens", r.opening_date) +
        fact("Deadline as written", r.deadline_text) + fact("Selection", r.selection_criteria),
        "The source doesn't describe how to apply.")}
        ${r.documents?.length ? `<p style="margin:.6rem 0 .3rem"><strong>Documents</strong></p><ul>${r.documents.map((d) => `<li>${esc(d)}</li>`).join("")}</ul>` : ""}
      </section>
      ${r.evidence?.length ? `<section class="d-section"><h3>From the source page</h3>${r.evidence.map((q) => `<blockquote class="quote">${esc(q)}</blockquote>`).join("")}</section>` : ""}
      <div class="d-actions">
        ${sources[0] ? `<a class="btn-primary" href="${esc(sources[0])}" target="_blank" rel="noopener">Open official page</a>` : ""}
        ${applyUrl && applyUrl !== sources[0] ? `<a class="btn-quiet" href="${esc(applyUrl)}" target="_blank" rel="noopener">Application page</a>` : ""}
      </div>
      <section class="d-section sources"><h3>Sources</h3><ul>
        ${sources.map((u) => `<li><a href="${esc(u)}" target="_blank" rel="noopener">${esc(host(u) + new URL(u).pathname)}</a></li>`).join("")}
      </ul></section>
      <p class="d-foot">Last seen on the university website ${esc(r.last_seen ? fmtDate(new Date(r.last_seen)) : "")}. Details were extracted automatically; check the official page before applying.</p>`;

    el.scrim.hidden = false;
    el.detail.hidden = false;
    el.detail.classList.add("entering");
    requestAnimationFrame(() => el.detail.classList.remove("entering"));
    el.detail.scrollTop = 0;
    el.detail.querySelector("[data-close]").focus();
    document.body.style.overflow = "hidden";
    if (push) writeHash();
  }

  function closeDetail() {
    if (el.detail.hidden) return;
    el.detail.hidden = true; el.scrim.hidden = true;
    document.body.style.overflow = "";
    state.id = "";
    writeHash();
    if (lastFocus) lastFocus.focus();
  }

  // ---------------------------------------------------------------- URL state
  function writeHash() {
    const p = new URLSearchParams();
    if (state.q) p.set("q", state.q);
    if (state.uni) p.set("uni", state.uni);
    if (state.sort !== "relevance") p.set("sort", state.sort);
    for (const g of Object.keys(groups)) if (state[g].length) p.set(g, state[g].join(","));
    if (state.id) p.set("id", state.id);
    const h = p.toString();
    history.replaceState(null, "", h ? "#" + h : location.pathname + location.search);
  }
  function readHash() {
    const p = new URLSearchParams(location.hash.slice(1));
    state.q = p.get("q") || ""; state.uni = p.get("uni") || ""; state.sort = p.get("sort") || "relevance";
    for (const g of Object.keys(groups)) state[g] = (p.get(g) || "").split(",").filter((v) => LABELS[g][v]);
    state.id = p.get("id") || "";
  }

  // ---------------------------------------------------------------- CSV
  // minimal (default) export leaves these out; "Full CSV" keeps everything
  const FULL_ONLY = new Set(["Amount value", "Number of awards", "Deadline status", "Course scope",
    "Application URL", "Summary"]);

  function exportCsv(full = false) {
    const rows = window._visible || [];
    const allCols = [
      ["University", (r) => r.university], ["Scholarship", (r) => r.name], ["Department", (r) => r.department],
      ["Academic year", (r) => r.academic_year], ["Amount", (r) => r.amount_text], ["Amount value", (r) => r.amount_value ?? ""],
      ["Currency", (r) => currencyCode(r)], ["Covers", (r) => (r.benefits || []).map((b) => BENEFIT_TEXT[b]).join("; ")],
      ["Number of awards", (r) => r.number_of_awards], ["Deadline", (r) => r.deadline_date || r.deadline_text],
      ["Deadline status", (r) => LABELS.status[r._status]],
      ["Eligibility", (r) => r.eligibility],
      ["Course scope", (r) => SCOPE_TEXT[r.programme_scope]], ["Courses", (r) => (r.courses || []).join("; ")],
      ["Programmes", (r) => r.programmes_text], ["How to apply", (r) => LABELS.apply[r.application_type]],
      ["Application process", (r) => r.application_process], ["Application URL", (r) => r.application_url],
      ["Summary", (r) => r.summary], ["Source", (r) => (r.source_urls || []).join(" ")], ["Last seen", (r) => r.last_seen],
    ];
    const cols = full ? allCols : allCols.filter(([name]) => !FULL_ONLY.has(name));
    const q = (v) => { const s = String(v ?? ""); return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s; };
    const csv = [cols.map((c) => q(c[0])).join(","), ...rows.map((r) => cols.map((c) => q(c[1](r))).join(","))].join("\n");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob(["\ufeff" + csv], { type: "text/csv;charset=utf-8" }));
    a.download = `scholarships${full ? "-full" : ""}-${new Date().toISOString().slice(0, 10)}.csv`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }

  // ---------------------------------------------------------------- events
  let timer;
  el.q.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => { state.q = el.q.value.trim(); shown = PAGE; render(); }, 120); });
  el.sort.addEventListener("change", () => { state.sort = el.sort.value; render(); });
  el.uni.addEventListener("change", () => { state.uni = el.uni.value; shown = PAGE; render(); });
  document.addEventListener("click", (e) => {
    const chip = e.target.closest(".chip");
    if (chip) {
      const { g, v } = chip.dataset;
      state[g] = state[g].includes(v) ? state[g].filter((x) => x !== v) : [...state[g], v];
      shown = PAGE; render();
      const again = document.querySelector(`.chip[data-g="${g}"][data-v="${v}"]`);
      if (again) again.focus();
      return;
    }
    const tile = e.target.closest(".uni-open");
    if (tile) return go({ uni: tile.dataset.uni });
    if (e.target.closest("[data-home]") || e.target.id === "homeLink") { e.preventDefault(); return go({ uni: "" }, true); }
    const row = e.target.closest(".row");
    if (row) return openDetail(row.dataset.id);
    if (e.target.closest("[data-close]") || e.target === el.scrim) return closeDetail();
    if (e.target.closest("[data-clear]") || e.target.id === "clearAll") {
      Object.keys(groups).forEach((g) => (state[g] = []));
      if (e.target.closest("[data-clear]")) { state.q = ""; el.q.value = ""; }
      shown = PAGE; render();
    }
  });
  el.more.addEventListener("click", () => { shown += PAGE; render(); });

  // moving between home and a university is a real navigation, so Back works
  function go({ uni }, clearAll = false) {
    state.uni = uni;
    if (clearAll) { state.q = ""; el.q.value = ""; Object.keys(groups).forEach((g) => (state[g] = [])); }
    el.uni.value = uni;
    shown = PAGE;
    history.pushState(null, "", location.pathname + location.search);
    render();
    window.scrollTo(0, 0);
    if (!uni) { const t = el.grid.querySelector(".uni-open"); if (t) t.focus({ preventScroll: true }); }
    else el.uniHead.querySelector("h2")?.setAttribute("tabindex", "-1"), el.uniHead.querySelector("h2")?.focus({ preventScroll: true });
  }
  window.addEventListener("popstate", () => {
    readHash();
    el.q.value = state.q; el.sort.value = state.sort; el.uni.value = state.uni;
    closeDetailSilently();
    render();
    if (state.id) openDetail(state.id, false);
  });
  function closeDetailSilently() {
    el.detail.hidden = true; el.scrim.hidden = true; document.body.style.overflow = "";
  }
  $("exportCsv").addEventListener("click", () => exportCsv(false));
  $("exportCsvFull").addEventListener("click", () => exportCsv(true));
  $("filtersToggle").addEventListener("click", (e) => {
    const f = $("filters"); const open = !f.classList.contains("open");
    f.classList.toggle("open", open); e.currentTarget.setAttribute("aria-expanded", open);
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeDetail();
    if (e.key === "/" && document.activeElement !== el.q && el.detail.hidden) { e.preventDefault(); el.q.focus(); }
    if (e.key === "Tab" && !el.detail.hidden) {           // keep focus inside the drawer
      const f = el.detail.querySelectorAll("a[href], button");
      if (!f.length) return;
      const first = f[0], last = f[f.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    }
  });

  // ---------------------------------------------------------------- boot
  fetch("data/scholarships.json", { cache: "no-cache" })
    .then((r) => (r.ok ? r.json() : { scholarships: [], universities: [] }))
    .catch(() => ({ scholarships: [], universities: [] }))
    .then((d) => {
      DATA = d;
      DATA.universities = d.universities || [];
      DATA.universities.forEach((u) => (UNIS[u.slug] = u));
      DATA.scholarships = (d.scholarships || []).map(derive);
      const unis = DATA.universities;
      el.uni.innerHTML = `<option value="">All universities</option>` +
        unis.map((u) => `<option value="${esc(u.slug)}">${esc(u.name)} (${u.count})</option>`).join("");
      const updated = d.generated_at ? fmtDate(new Date(d.generated_at)) : "";
      el.tagline.textContent = DATA.scholarships.length
        ? `${DATA.scholarships.length.toLocaleString()} master's awards from ${unis.length} ${unis.length === 1 ? "university" : "universities"}. Updated ${updated}.`
        : "Master's scholarships, collected from university websites";
      el.uniLine.textContent = "";
      readHash();
      el.q.value = state.q; el.sort.value = state.sort; el.uni.value = state.uni;
      render();
      if (state.id) openDetail(state.id, false);
    });
})();
