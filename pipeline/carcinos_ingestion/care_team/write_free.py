"""Generate mode: the model writes every row itself (the default).

The model gets web search plus the FDA label and ClinicalTrials.gov text that
code already downloaded, and writes the rows in its own words, naming a source
for each one. Quotes are NOT required.

What code still enforces (a row failing these is removed):
  * a known row type, used once;
  * at least one named source per row;
  * report-don't-instruct wording and no drug doses (style.py);
  * length.

What code corrects on its own (boxed warnings):
  * The model may not write "boxed" or "black box" itself. For each condition it
    believes is on a boxed warning it must copy the exact words from that label's
    Boxed Warning section. Code checks those words against the downloaded label;
    only confirmed conditions are labeled "Boxed warning:" in the row. Unconfirmed
    ones stay in the row as ordinary label warnings, and the editor sees a note.
  * Any other row that mentions a boxed / black box warning is removed.

What code flags for the editor but does not remove ("check" warnings in the
admin portal):
  * any number in the row that is not found in the label, registry or paper
    text CarcinoS downloaded (it may be right, from web search, but it is
    not verified);
  * source links outside the primary-source list (kept for the editor, never
    shown to readers).
"""

from __future__ import annotations

import json
import logging
import re
from typing import Callable

from .fields import FIELDS, SECTION_TITLES, is_label_field
from .labels import DrugLabel
from .sources import domain_allowed
from .style import style_issues
from .text import normalize, numbers_in, quote_in

log = logging.getLogger("carcinos.care_team.write_free")

GEN_MAX_ROWS = 4
GEN_MAX_CHARS = 320          # hard limit; aim is ~150-260 (see prompt)

# Four dynamic categories (Dec 13, 2026). None is mandatory: a row appears only
# when the sources give something meaningful for it.
GEN_ORDER = ["administration", "toxicity", "precautions", "counseling"]

# Older row types from cards made before Dec 13, 2026 (still displayed; the
# model is no longer asked for them).
LEGACY_ORDER = ["schedule", "sequencing", "warnings", "monitoring", "interactions", "patient_reported"]

COUNSEL_PREFIX = "FDA label advises patients to: "

FIELD_GUIDE = {
    "administration": "Treatment & administration: route, schedule, cycle length, duration, partners, any loading or "
                      "step-up phase, premedication or infusion requirements, sequencing with surgery or radiation, "
                      "RT dose and fractionation. Drug doses ONLY if copied exactly from the FDA label's "
                      "dosage_and_administration section (the approved dose); never doses from the trial. e.g. "
                      "\"Subcutaneous injection weekly for 3 doses, then every 3 weeks until progression; first "
                      "dose given with observation for 2–4 hours; started within 12 weeks after surgery\"",
    "toxicity": "Key toxicities: clinically relevant side effects with rates and grade ≥3 rates when reported, "
                "serious ones named, when they typically started if reported; both arms when compared. e.g. "
                "\"Rash 81% (grade 3: 11%), usually in the first month; fatigue, nail changes and mouth sores each "
                "≥20%; interstitial lung disease (ILD) in 3%, including 1 death\"",
    "precautions": "Monitoring & precautions (FDA label only): required lab tests and when; label warnings; "
                   "required prophylaxis; important drug interactions. Do NOT write 'boxed' or 'black box' — list "
                   "boxed-warning conditions in \"boxed\" instead (code adds 'Boxed warning:' after checking). e.g. "
                   "\"Blood counts before each cycle; liver tests monthly for the first 3 months; ILD/pneumonitis, "
                   "eye toxicity and harm to a pregnancy; strong CYP3A inhibitors raise drug levels\"",
    "counseling": "Patient counseling (FDA label's Patient Counseling section ONLY): what the label says patients "
                  "should be told — symptoms to report, pregnancy/contraception, key safety points. Write the items "
                  "as the label states them, starting each with a verb; code adds the prefix "
                  "\"FDA label advises patients to:\". e.g. \"report new or worsening cough, shortness of breath or "
                  "fever; use effective contraception during treatment and for 7 months after the last dose\"",
}

GEN_PROMPT = """You write the "Care Team Takeaway" section of a CarcinoS card: a short,
factual reference for oncology nurses and advanced practice providers about
ONE study. Physicians already see a "So what" line; do not repeat it.

Search the web for this study (publication, PubMed/PMC abstract, meeting
abstract, ClinicalTrials.gov, FDA label/approval documents) and use the source
text supplied below. Write what the sources REPORT. Never invent a number; if
you are not confident a figure is from this study or this label, leave it out.

CARD
Title: {title}
Journal / source: {journal}
Population: {population}
Study / regimen: {regimen}
So what (do not repeat): {so_what}
Trial IDs: {ncts}

CATEGORIES (at most {max_rows} rows, one per category, in this order). They are
optional: include a category ONLY when the sources give something meaningful
for a nurse or APP. Never pad a row or force a category; skipping is expected.
{guide}

The examples show STYLE only; never copy their content or numbers — use only what the sources for THIS study say.
Priorities: serious or common toxicities with rates; label warnings and required
monitoring; administration details that change the visit; counseling points.

BOXED WARNINGS (strict): a condition is "boxed" ONLY if it is named in the
[SECTION: boxed_warning] of the FDA label text supplied below. A serious side
effect listed under Warnings and Precautions or Adverse Reactions is NOT a boxed
warning. If a label shows no boxed_warning section, that drug has no boxed
warning. Never use the words "boxed" or "black box" in any row text; report
boxed conditions only in the "boxed" list of the precautions row.
Radiation, surgery and de-escalation trials have no label-based rows
(precautions, counseling) and no drug doses.

WORDING RULES (strict; a row that breaks them is removed):
  • Written for an oncology nurse or APP who has NOT read the paper: complete,
    clear phrases they can use at the chair without looking anything up.
    About 150-260 characters per row (hard limit {max_chars}). Short phrases
    or one to two short sentences; ' · ' or ';' between items; no final period.
    Give enough detail to be useful: for toxicity, name each side effect with
    its rate and the grade ≥3 rate when reported, and when it typically started
    if the source says; for monitoring, what is checked AND when.
  • Spell out schedules and routes in plain words ("subcutaneous injection",
    "IV infusion", "every 3 weeks", "weekly for 3 doses"); no order-set
    shorthand (no q3w, SC, PO, BID, "monotherapy", "AEs", "TRAEs", "irAEs",
    "G3+"). Write terms out at first use with the abbreviation after
    ("interstitial lung disease (ILD)", "cytokine release syndrome (CRS)",
    "immune-related side effects"). Symbols ≥ and % are fine.
  • Keep only what changes care: no sample sizes (n=), no cohort names, no
    grade 4 or rare-percentage detail, no trial name, no "per the label".
  • Plain clinic terms when equally precise ("injection reactions", "severe
    skin reactions", "eye toxicity", "mouth sores", "harm to a pregnancy").
  • Never instruct (except the counseling row, which reports the label): no
    imperatives (monitor, check, give, hold, avoid, consider, watch...), no
    "should", "must", "need to", "you", "patients should". Describe instead:
    "blood counts before each cycle", not "check blood counts".
  • Drug doses ONLY in the administration row and ONLY copied exactly from the
    FDA label's dosage_and_administration text (e.g. "5.4 mg/kg IV every 3
    weeks"). Never trial doses, dose reductions or dose-modification tables.
    Code checks every dose against the label; a row with an unmatched dose is
    removed. Radiation Gy/fractions are fine.
  • Each row names its source(s): for FDA label rows use "FDA label" with the
    DailyMed link if known; for trial rows give the page you used (journal,
    PubMed, ClinicalTrials.gov, meeting abstract).
If the study is negative, purely prognostic/biomarker/imaging, or nothing
practical exists, return no rows.

{source_blocks}

Reply with ONLY this JSON, nothing else:
{{"rows": [{{"field": "<row type>", "text": "...", "label_drug": "<generic name or null>",
  "sources": [{{"name": "e.g. JCO 2026 publication / FDA label / NCT06385080", "url": "https://... or null"}}],
  "boxed": [{{"condition": "<name exactly as written in text>", "drug": "<generic name>",
             "quote": "<at least 4 words copied exactly from that label's boxed_warning section>"}}]}}],
  "omit_reason": null}}
("boxed" is only for the precautions row; use [] when no condition is on a boxed warning.)
"""


def default_writer(model: str, fallback: str = "") -> Callable[[str], str]:
    """OpenAI Responses API with web search (same call the finder uses)."""
    def _write(prompt: str) -> str:
        from openai import OpenAI
        client = OpenAI()
        last = None
        for m in [model] + ([fallback] if fallback and fallback != model else []):
            try:
                resp = client.responses.create(model=m, tools=[{"type": "web_search_preview"}], input=prompt)
                return resp.output_text or ""
            except Exception as e:
                last = e
                log.info("care-team writer: %s failed (%s)", m, e)
        raise last if last else RuntimeError("care-team writer failed")
    return _write


def build_prompt(alert: dict, ncts: list[str], source_blocks: str) -> str:
    s = alert.get("summary_json") or {}
    guide = "\n".join(f"  • {k}: {FIELD_GUIDE[k]}" for k in GEN_ORDER)
    return GEN_PROMPT.format(
        title=alert.get("title") or "", journal=s.get("journal") or "",
        population=s.get("population") or "",
        regimen=s.get("regimen_description") or s.get("intervention") or "",
        so_what=s.get("carcinos_one_liner") or "", ncts=", ".join(ncts) or "none listed",
        max_rows=GEN_MAX_ROWS, guide=guide, max_chars=GEN_MAX_CHARS,
        source_blocks=source_blocks or "(No downloaded source text; rely on web search.)",
    )


def parse_rows(text: str) -> dict:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return {"rows": [], "omit_reason": "model reply was not readable"}
    try:
        data = json.loads(m.group(0))
    except Exception:
        return {"rows": [], "omit_reason": "model reply was not readable"}
    rows = [r for r in (data.get("rows") or []) if isinstance(r, dict)]
    return {"rows": rows, "omit_reason": data.get("omit_reason")}


def validate_free(parsed: dict, known_text: str, labels: list[DrugLabel]) -> dict:
    label_map = {normalize(l.drug): l for l in labels}
    label_by_base = {normalize(l.drug).split(" and ")[0]: l for l in labels}
    known_numbers = numbers_in(known_text)
    order = {k: i for i, k in enumerate(GEN_ORDER)}
    seen: set[str] = set()
    rows_out: list[dict] = []

    for row in (parsed.get("rows") or [])[:GEN_MAX_ROWS]:
        field = row.get("field")
        text = (row.get("text") or "").strip()
        issues: list[str] = []
        warnings: list[str] = []
        if field not in FIELDS:
            issues.append(f"unknown row type {field!r}")
        if field in seen:
            issues.append("duplicate row type")
        seen.add(field)
        if not text:
            issues.append("empty text")
        if field in FIELDS and field not in GEN_ORDER:
            issues.append(f"row type {field!r} is not one of the four categories")
        if len(text) > GEN_MAX_CHARS:
            issues.append(f"longer than {GEN_MAX_CHARS} characters")
        elif len(text) > 280:
            warnings.append(f"long for a quick scan ({len(text)} characters)")
        style = style_issues(text)
        if field == "counseling":
            # Reports what the label tells patients; verbs like "report"/"avoid" are expected.
            style = [x for x in style if x.startswith("dosing")]
        elif field == "administration":
            dose_ok, dose_note = _doses_from_label(text, labels)
            style = [x for x in style if not (x.startswith("dosing") and dose_ok)]
            if dose_note:
                (warnings if dose_ok else issues).append(dose_note)
        issues.extend(style)

        srcs = [s for s in (row.get("sources") or []) if isinstance(s, dict) and (s.get("name") or s.get("url"))]
        if not srcs:
            issues.append("no source named")

        meta: dict = {"label_drug": None, "brand": "", "url": None, "sections": [], "links": []}
        drug = normalize(row.get("label_drug") or "")
        lab = label_map.get(drug) or label_by_base.get(drug.split(" and ")[0]) if drug else None
        if lab is None and field in FIELDS and is_label_field(field) and len(labels) == 1:
            lab = labels[0]
        if lab is not None:
            meta.update(label_drug=lab.drug, brand=lab.display_brand, url=lab.url, sections=["FDA label"])
        elif field in FIELDS and is_label_field(field):
            warnings.append("label row, but no FDA label was downloaded — check against the label")

        for s in srcs:
            url = (s.get("url") or "").strip()
            name = (s.get("name") or url)[:120]
            if url and url.startswith("https://") and domain_allowed(url):
                if not any(l["url"] == url for l in meta["links"]) and "dailymed" not in url:
                    meta["links"].append({"name": name, "url": url})
            elif url:
                warnings.append(f"source not on the primary-source list (hidden from readers): {url[:120]}")

        if field == "precautions":
            text, box_notes = apply_boxed(text, row.get("boxed"), labels, lab)
            warnings.extend(box_notes)
        elif _BOX_WORDS.search(text):
            issues.append("mentions a boxed / black box warning outside the Monitoring & precautions row")
        if field == "counseling":
            src = [l for l in labels if (l.sections.get("patient_counseling") or "").strip()]
            if not src:
                issues.append("no FDA label Patient Counseling section was downloaded")
            else:
                counsel_nums = numbers_in(" ".join(l.sections["patient_counseling"] for l in src))
                bad = sorted(n for n in numbers_in(text) if n not in counsel_nums)
                if bad:
                    issues.append("numbers not in the label's Patient Counseling section: " + ", ".join(bad))
                if lab is None:
                    lab = src[0]
                    meta.update(label_drug=lab.drug, brand=lab.display_brand, url=lab.url, sections=["FDA label"])
            body = re.sub(r"^\s*(?:fda label[^:]*:|per (?:the )?fda label,?)\s*", "", text, flags=re.I)
            text = COUNSEL_PREFIX + body[:1].lower() + body[1:]

        missing = sorted(n for n in numbers_in(text) if n not in known_numbers)
        if missing:
            warnings.append("not found in downloaded sources, check: " + ", ".join(missing))

        rows_out.append({**row, **meta, "text": text, "issues": issues, "warnings": warnings,
                         "passed": not issues, "ai_written": True})

    passing = sorted((r for r in rows_out if r["passed"]), key=lambda r: order.get(r["field"], 99))
    display = [_display(r) for r in passing]
    if display:
        status = "ready"
    elif rows_out:
        status = "needs_review"
    else:
        status = "omitted"
    return {"status": status, "omit_reason": None if rows_out else (parsed.get("omit_reason") or "nothing practical found"),
            "rows": rows_out, "display_rows": display}


_BOX_WORDS = re.compile(r"\b(?:black[- ]?box(?:ed)?|boxed)\b(?:\s+warnings?)?\s*:?\s*", re.I)
_SEP = re.compile(r"\s*(?:·|;|\|)\s*")


def _label_for(drug: str, labels: list[DrugLabel], fallback: DrugLabel | None):
    d = normalize(drug or "")
    if d:
        for l in labels:
            ld = normalize(l.drug)
            if ld == d or ld.split(" and ")[0] == d.split(" and ")[0] or normalize(l.label_generic or "") == d:
                return l
    if fallback is not None:
        return fallback
    return labels[0] if len(labels) == 1 else None


def apply_boxed(text: str, boxed, labels: list[DrugLabel], row_label: DrugLabel | None = None) -> tuple[str, list[str]]:
    """Put "Boxed warning: ..." at the start of the precautions row only for
    conditions confirmed word for word in a downloaded label's Boxed Warning
    section. Any boxed wording the model wrote itself is removed. Returns
    (new_text, editor_notes). Never raises."""
    notes: list[str] = []
    t = text or ""
    if _BOX_WORDS.search(t):
        notes.append("model wrote 'boxed' itself; removed and re-checked against the label")
        t = _BOX_WORDS.sub("", t)
        t = re.sub(r"\(\s*\)", "", t)
        t = re.sub(r"\s{2,}", " ", t).strip(" .;:·")

    confirmed: list[str] = []
    for b in (boxed if isinstance(boxed, list) else []):
        if not isinstance(b, dict):
            continue
        cond = (b.get("condition") or "").strip(" .")
        if not cond:
            continue
        lab = _label_for(b.get("drug") or "", labels, row_label)
        box_text = (lab.sections.get("boxed_warning") or "") if lab else ""
        if box_text and quote_in(b.get("quote") or "", box_text, min_len=15):
            if normalize(cond) not in [normalize(c) for c in confirmed]:
                confirmed.append(cond)
        else:
            why = "no FDA label downloaded" if not lab else (
                "this label has no boxed warning" if not box_text else "quoted words not found in the label's boxed warning")
            notes.append(f"'{cond}' not confirmed as a boxed warning ({why}); not labeled boxed")

    if not confirmed:
        return t, notes
    # Avoid repeating a boxed condition right after the prefix.
    rest = t
    for c in confirmed:
        rest = re.sub(r"(^|[;·,]\s*)" + re.escape(c) + r"\s*(?=[;·,]|$)", r"\1", rest, flags=re.I)
    rest = re.sub(r"\s*([;·,]\s*)+", lambda m: m.group(0).strip()[0] + " ", rest).strip(" ;·,")
    out = "Boxed warning: " + " · ".join(confirmed)
    return (out + "; " + rest) if rest else out, notes


_DOSE_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:mg|mcg|µg|g|mL|ml|units?|IU)(?:\s*/\s*(?:m2|m²|kg))?\b|\bAUC\s*\d+", re.I)


def _doses_from_label(text: str, labels: list[DrugLabel]) -> tuple[bool, str]:
    """(ok, note). ok=True when the row has no doses, or every dose in it is
    found in a downloaded label's Dosage and Administration section."""
    doses = [m.group(0) for m in _DOSE_RE.finditer(text or "")]
    if not doses:
        return True, ""
    da = normalize(" ".join(l.sections.get("dosage_and_administration", "") for l in labels)).replace(" ", "")
    if not da:
        return False, "drug dose in the row, but no FDA label dosing section was downloaded"
    missing = [d for d in doses if normalize(d).replace(" ", "") not in da]
    if missing:
        return False, "dose not found in the FDA label's Dosage and Administration: " + ", ".join(missing)
    return True, "dose(s) checked against the FDA label: " + ", ".join(doses)


def _display(r: dict) -> dict:
    return {
        "field": r["field"],
        "label": FIELDS[r["field"]]["label"],
        "text": r["text"],
        "source": "label" if (r.get("label_drug") and r["field"] != "administration") or r["field"] in ("precautions", "counseling") else "trial",
        "drug": r.get("label_drug"),
        "brand": r.get("brand") or "",
        "url": r.get("url"),
        "sections": r.get("sections") or [],
        "links": r.get("links") or [],
        "ai_written": True,
    }
