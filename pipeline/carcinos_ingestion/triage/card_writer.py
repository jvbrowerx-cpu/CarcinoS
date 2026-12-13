"""
Card writer — rewrites the reader-facing text of A/B/C cards (Step 6b).

Why: Pass 2 screens ~190 papers a week on a low-cost model and its text fields
are written in the same call that extracts the tiering facts, so card text came
out generic, missed secondary results and safety data, and filled empty fields
with "Not applicable".

What it does (after Pass 2 has set the tier, only for cards that reach the
admin portal, ~20 a week):
  1. Gathers the source: the abstract, plus Results/Safety/Discussion sections
     from PubMed Central when the article is open access.
  2. A stronger model (CARCINOS_CARD_WRITER_MODEL, default gpt-6.1-sol)
     rewrites the seven fields shown on the card, using the Pass 2 draft as a
     starting point.
  3. Code checks every field, never the model:
       • every number must appear in the source text (trial names such as
         "KEYNOTE-522" are exempt) — a field with an unsupported number keeps
         the Pass 2 draft instead;
       • filler such as "Not applicable" / "Not reported" becomes empty, so
         the site and email simply leave that line out;
       • HTML tags are removed (the so-what is rendered as HTML on This Week).
  4. The tier, tiering facts, evidence quotes and grounding check are never
     touched. The draft and what changed are kept in summary_json.card_writer
     for audit.

Any failure leaves the Pass 2 draft in place (filler still removed). The step
can be switched off with CARCINOS_CARD_WRITER_MODEL=off.
"""

from __future__ import annotations

import copy
import logging
import re
import unicodedata
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

log = logging.getLogger("carcinos.card_writer")

# Fields shown on the card (This Week / Archive / email), in card order.
# (path in Pass 2 parsed dict, writer field name, max length)
FIELDS = [
    (("population",), "population", 500),
    (("regimen_description",), "regimen_description", 1400),
    (("key_results", "effect_size"), "effect_size", 700),
    (("key_results", "p_value_or_ci"), "p_value_or_ci", 500),
    (("key_results", "absolute_difference"), "absolute_difference", 400),
    (("key_results", "toxicity_qol_signal"), "toxicity_qol_signal", 600),
    (("carcinos_one_liner",), "carcinos_one_liner", 600),
]

WRITER_SCHEMA = {
    "name": "carcinos_card_text",
    "strict": True,
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {name: {"type": "string", "maxLength": mx} for _, name, mx in FIELDS},
        "required": [name for _, name, _ in FIELDS],
    },
}

WRITER_SYSTEM = """You are the CarcinoS card editor. A deterministic pipeline has already decided this
paper is worth showing to oncology providers and has set its tier. Your only job is
to write the reader-facing text of the card. Readers are busy oncology providers
(medical, radiation and surgical oncologists, nurses and APPs).

Write like a senior clinical editor: specific, complete, plain and restrained.
No hype ("practice-changing", "landmark", "groundbreaking"). Do not instruct
clinicians what to do; describe what the evidence shows and where it fits.

SOURCE RULES (strict)
- Every number you write (rates, medians, HRs, ORs, CIs, p-values, n, doses,
  fractions, follow-up, ages) must appear in the SOURCE below. Do not calculate,
  convert or round numbers yourself.
- Context from established oncology knowledge is allowed in the so-what only,
  and without numbers: the current standard of care in this setting, the
  established trial or approval this builds on or challenges, and whether it
  changes a treatment decision. Include context only when you are certain it is
  well established; otherwise leave it out.
- If the source does not report something, return an empty string "" for that
  field. Never write "Not applicable", "Not reported", "N/A", "None reported",
  "No data" or similar filler.

FIELDS
population
  Who was studied: disease, stage/setting, line of therapy, key biomarkers and
  eligibility (age, performance status) as reported.
regimen_description
  Design (phase, randomized or single-arm, blinding, comparator) and arms with
  drug doses/schedules or RT dose/fractionation, number randomized or enrolled,
  and median follow-up — whatever the source reports.
effect_size
  The primary endpoint result as one complete sentence: endpoint name, arms,
  numeric result (medians or landmark rates), HR/OR with 95% CI and p-value.
  If the primary endpoint was not met, say so plainly.
p_value_or_ci
  Other key results: important secondary endpoints with numbers (for example
  overall survival when the primary endpoint is PFS, response or pCR rates, or
  subgroup results the authors emphasize). Empty if there are none.
absolute_difference
  Absolute differences or landmark rates by arm when reported (for example
  "3-year DFS 72% vs 63%") and not already stated above. Empty otherwise.
toxicity_qol_signal
  Safety and quality of life: grade 3 or higher adverse events by arm,
  treatment-related deaths, discontinuations, notable specific toxicities, QoL
  findings. Empty if the source has no safety/QoL data or the paper is not a
  treatment study.
carcinos_one_liner
  The "So what", 1-2 sentences: what this means for the providers who treat this
  disease — where it fits relative to the current standard, who it applies to,
  and the main caveat (immature OS, surrogate endpoint, single-arm, subgroup,
  short follow-up). Do not simply restate the result. Do not use the characters
  < or > in this field.

You are given the Pass 2 draft. Keep what is correct, fix what is wrong, and add
what is missing. Return JSON only."""

WRITER_USER = """SOURCE TYPE: {source_type}
TITLE: {title}
JOURNAL: {journal} ({pub_date})
TRIAL NAME: {trial_name}
STUDY PHASE (from extraction): {study_phase}

SOURCE:
{source}

PASS 2 DRAFT (may be incomplete or generic):
{draft}
"""

# ── Filler: text that means "nothing here" ──────────────────────────────────
_FILLER_RE = re.compile(
    r"^\s*(?:"
    r"n/?a|none|nil|null|unknown|-+|—|not[_ ]reported|not reported in (?:the )?(?:abstract|source|paper)"
    r"|not applicable|not available|not provided|not stated|not specified|not described"
    r"|no (?:data|information|details)(?: (?:reported|available|provided))?"
    r"|none reported|none stated|(?:toxicity|safety|qol|quality[- ]of[- ]life)(?: data)? not (?:reported|available|described)"
    r"|(?:no )?(?:toxicity|safety)(?: or qol)? data (?:were |was )?not reported"
    r")\s*\.?\s*$",
    re.IGNORECASE,
)


def clean_filler(text) -> str:
    """Return "" for filler like 'Not applicable'; otherwise the stripped text."""
    if not isinstance(text, str):
        return ""
    t = text.strip()
    if not t or _FILLER_RE.match(t):
        return ""
    return t


# ── Number check ───────────────────────────────────────────────────────────
# Trial / study identifiers whose digits are names, not results:
#   KEYNOTE-522, NSABP B-51, NRG-BR006, SWOG S1418, CheckMate 816, monarchE? (no digits)
_TRIAL_TOKEN_RE = re.compile(
    r"\b(?:[A-Z][A-Za-z]*-[A-Z]*\d+[A-Za-z]?"          # KEYNOTE-522, B-51, NRG-BR006
    r"|[A-Z]{1,6}\d{2,}[A-Za-z]?"                       # S1418, RTOG0617, BR006
    r"|[A-Z][a-z]+[A-Z][A-Za-z]* \d+"                  # CheckMate 816, DeLLphi 304
    r"|NCT\d{8})\b")
_NUM_RE = re.compile(r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)")


def _norm(text: str) -> str:
    t = unicodedata.normalize("NFKC", text or "")
    t = t.replace("·", ".").replace("−", "-")
    t = re.sub(r"(?<=\d),(?=\d{3}\b)", "", t)          # 1,234 -> 1234
    return t


def _numbers(text: str, drop_trial_tokens: bool) -> set[str]:
    t = _norm(text)
    if drop_trial_tokens:
        t = _TRIAL_TOKEN_RE.sub(" ", t)
    out = set()
    for m in _NUM_RE.finditer(t):
        n = m.group(1)
        if "." in n:
            n = n.rstrip("0").rstrip(".") or "0"
        out.add(n.lstrip("0") or "0" if "." not in n else n)
    return out


def unsupported_numbers(field_text: str, source_text: str) -> list[str]:
    """Numbers in field_text that do not appear anywhere in source_text."""
    src = _numbers(source_text, drop_trial_tokens=False)
    return sorted(n for n in _numbers(field_text, drop_trial_tokens=True) if n not in src)


_TAG_RE = re.compile(r"</?[A-Za-z][^>]*>")


def _safe(text: str, field: str = "") -> str:
    """Remove HTML tags. The so-what is rendered as HTML on This Week, so a bare
    '<' or '>' there is written out in words; other fields are escaped by the
    site and keep them (e.g. "P<0.001")."""
    t = _TAG_RE.sub("", text or "")
    if field == "carcinos_one_liner":
        t = t.replace("<", " less than ").replace(">", " greater than ")
        t = re.sub(r"\s{2,}", " ", t)
    return t.strip()


# ── PMC full text (open access only) ───────────────────────────────────────
_EFETCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
_WANTED = re.compile(r"result|safety|adverse|toxicit|tolerab|quality of life|discussion|conclusion|outcome", re.I)


def fetch_fulltext_sections(pmc_id: Optional[str], api_key: Optional[str] = None,
                            email: str = "carcinos@pipeline", limit: int = 14000) -> str:
    """Results/Safety/Discussion text from PMC for open-access articles; "" otherwise."""
    if not pmc_id:
        return ""
    num = str(pmc_id).upper().replace("PMC", "").strip()
    if not num:
        return ""
    try:
        import requests
        params = {"db": "pmc", "id": num, "retmode": "xml", "tool": "carcinos", "email": email}
        if api_key:
            params["api_key"] = api_key
        r = requests.get(_EFETCH, params=params, timeout=30)
        if r.status_code != 200 or "<body" not in r.text:
            return ""
        root = ET.fromstring(r.text)
    except Exception as e:
        log.info("card writer: PMC fetch failed for %s: %s", pmc_id, e)
        return ""
    parts = []

    def _walk(el):
        for sec in el.findall("sec"):
            title_el = sec.find("title")
            title = "".join(title_el.itertext()).strip() if title_el is not None else ""
            if _WANTED.search(title):
                body = " ".join(" ".join(p.itertext()) for p in sec.iter("p"))   # includes subsections
                body = re.sub(r"\s+", " ", body).strip()
                if body:
                    parts.append(f"[{title}] {body}")
            else:
                _walk(sec)

    for body_el in root.iter("body"):
        _walk(body_el)
    # table captions/footnotes often carry the AE table summary
    for tw in root.iter("table-wrap"):
        cap = " ".join(tw.itertext())
        if re.search(r"adverse|toxicit|grade", cap, re.I):
            parts.append("[Table] " + re.sub(r"\s+", " ", cap).strip()[:1500])
    text = "\n".join(parts)
    return text[:limit]


# ── Main entry points ──────────────────────────────────────────────────────
def _get(d: dict, path):
    for k in path:
        d = (d or {}).get(k) if isinstance(d, dict) else None
    return d


def _set(d: dict, path, value):
    for k in path[:-1]:
        if not isinstance(d.get(k), dict):
            d[k] = {}
        d = d[k]
    d[path[-1]] = value


def clean_card_filler(parsed: dict) -> None:
    """Blank filler in the card fields in place (used even when the writer is off)."""
    for path, _, _ in FIELDS:
        v = _get(parsed, path)
        if isinstance(v, str):
            _set(parsed, path, clean_filler(v))


def is_writable(parsed: dict) -> bool:
    """Trial-style cards only; guideline cards use their own schema and are left alone."""
    return isinstance(parsed, dict) and isinstance(parsed.get("key_results"), dict)


def rewrite_card(client, candidate, parsed: dict, model: str,
                 ncbi_api_key: Optional[str] = None, email: str = "carcinos@pipeline",
                 fulltext_fetcher=None) -> tuple[dict, dict, float]:
    """
    Returns (new_parsed, meta, cost_usd). new_parsed is a copy of parsed with
    the card fields replaced where the rewrite passed the checks.
    """
    from ..models import cost_usd

    new = copy.deepcopy(parsed)
    clean_card_filler(new)
    abstract = (getattr(candidate, "abstract", "") or "").strip()
    fetch = fulltext_fetcher or fetch_fulltext_sections
    fulltext = fetch(getattr(candidate, "pmc_id", None), ncbi_api_key, email) if getattr(candidate, "pmc_id", None) else ""
    source_type = "ABSTRACT + FULL-TEXT SECTIONS (PubMed Central)" if fulltext else "ABSTRACT"
    source = abstract[:8000] + (("\n\nFULL-TEXT SECTIONS:\n" + fulltext) if fulltext else "")
    title = getattr(candidate, "title", "") or ""
    source_for_check = f"{title}\n{source}"

    draft = {name: (_get(new, path) or "") for path, name, _ in FIELDS}
    meta = {"model": model, "source": "abstract+pmc" if fulltext else "abstract",
            "changed": [], "kept_draft": {}, "draft": draft}
    if not abstract and not fulltext:
        meta["skipped"] = "no source text"
        return new, meta, 0.0

    import json as _json
    user = WRITER_USER.format(
        source_type=source_type, title=title,
        journal=getattr(candidate, "journal", "") or "", pub_date=getattr(candidate, "publication_date", "") or "",
        trial_name=parsed.get("trial_name") or "(none)", study_phase=parsed.get("study_phase") or "(unknown)",
        source=source, draft=_json.dumps(draft, ensure_ascii=False, indent=1),
    )
    res = client.structured(model=model, system=WRITER_SYSTEM, user=user, schema=WRITER_SCHEMA)
    cost = cost_usd(res.usage, model)
    out = res.parsed or {}

    for path, name, mx in FIELDS:
        proposed = clean_filler(_safe(out.get(name, "") or "", name))[:mx]
        bad = unsupported_numbers(proposed, source_for_check) if proposed else []
        if bad:
            meta["kept_draft"][name] = "numbers not in source: " + ", ".join(bad[:6])
            continue                         # keep the (filler-cleaned) draft
        if proposed != (draft.get(name) or ""):
            meta["changed"].append(name)
        _set(new, path, proposed)
    return new, meta, cost


def improve_alerts(client, alerts: list, model: str, workers: int = 4,
                   ncbi_api_key: Optional[str] = None, email: str = "carcinos@pipeline") -> float:
    """
    Rewrite the card text of each AlertOutput in place (a.pass2.parsed).
    Returns the total estimated cost. Never raises.
    """
    if not alerts:
        return 0.0
    todo = []
    for a in alerts:
        p = getattr(a.pass2, "parsed", None)
        if not is_writable(p):
            continue
        clean_card_filler(p)
        if model and model != "off":
            todo.append(a)
    if not todo:
        return 0.0

    def _one(a):
        try:
            new, meta, cost = rewrite_card(client, a.candidate, a.pass2.parsed, model,
                                           ncbi_api_key=ncbi_api_key, email=email)
            new["_card_writer"] = meta
            a.pass2.parsed.clear()
            a.pass2.parsed.update(new)
            log.info("card writer: PMID %s rewritten (%s; changed %s; kept draft %s)",
                     getattr(a.candidate, "pmid", "-"), meta["source"],
                     ",".join(meta["changed"]) or "none", ",".join(meta["kept_draft"]) or "none")
            return cost
        except Exception as e:
            a.pass2.parsed["_card_writer"] = {"model": model, "error": str(e)[:300]}
            log.warning("card writer failed for PMID %s (draft kept): %s",
                        getattr(a.candidate, "pmid", "-"), e)
            return 0.0

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        return float(sum(pool.map(_one, todo)))
