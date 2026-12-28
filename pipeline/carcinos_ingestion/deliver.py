"""
CarcinoS Weekly Delivery Script.

Runs every Sunday night (via GitHub Actions). For each opted-in subscriber:
  1. Calls get_user_feed_for_digest() to get their scoped, filtered alert list
  2. Sends via Resend (email) if delivery in ('email', 'both')
  3. Sends via Expo Push API (push) if delivery in ('push', 'both') and push_token set

Environment variables required:
  SUPABASE_URL
  SUPABASE_SERVICE_ROLE_KEY
  RESEND_API_KEY               — from resend.com
  CARCINOS_FROM_EMAIL          — e.g. "CarcinoS <digest@carcino-s.com>"

Usage:
  python -m carcinos_ingestion.deliver
  python -m carcinos_ingestion.deliver --days 14
  python -m carcinos_ingestion.deliver --dry-run
"""

from __future__ import annotations
import argparse
import json
import html
import os
import urllib.parse
import re
import sys
import urllib.error
import textwrap
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from .config import Config
from .digest import fetch_for_user, SITE_LABEL, TIER_LABEL, TIER_SIGNAL
from .share_card import ensure_share_cards

CARE_TEAM_DISCLAIMER = (
    "AI-assisted summary of the trial publication and FDA labeling, which may "
    "contain errors. Verify all information independently against the full "
    "prescribing information and primary sources. Not medical advice and not a "
    "substitute for clinical judgment or institutional protocols."
)


# LAUNCH SWITCH: the Care team line appears in emails only when the workflow sets
# CARE_TEAM_PUBLIC=true. Default off, so rows can be reviewed in the admin portal
# for a few weeks before readers see them.
CARE_TEAM_PUBLIC = os.getenv("CARE_TEAM_PUBLIC", "false").lower() == "true"


# Share links on each email card: open the reader's own email or text app with a
# short message already written (title, So what, paper link, invite). Nothing is
# sent unless the reader presses send. Turn off with SHARE_LINKS=false.
SHARE_LINKS = os.getenv("SHARE_LINKS", "true").lower() != "false"
INVITE_URL = "https://carcino-s.com/invite/"
SHARE_PAGE_URL = "https://carcino-s.com/share/"
# Only real formatting tags; keeps text like "<65 years" or "HR <0.8" intact.
_TAGS = re.compile(r"</?(?:b|i|u|em|strong|sup|sub|br|span|p|a|small|mark)\b[^>]*>", re.I)


def _plain(s: str) -> str:
    return " ".join(html.unescape(_TAGS.sub(" ", s or "")).split())


def _card_links(a) -> list[tuple[str, str]]:
    """(text, url) for the links at the foot of a card. Normally just "Read paper".

    An FDA approval card with an attached paper gets two: "FDA approval" and
    "Read paper (NEJM)".
    """
    source = (getattr(a, "source_url", "") or "").strip()
    paper = getattr(a, "supporting_paper", None)
    if not paper:
        return [("Read paper", source)] if source else []
    links = []
    if source and source != paper["url"]:
        host = (urllib.parse.urlsplit(source).hostname or "").lower()
        is_fda = (getattr(a, "conference_source", "") == "FDA"
                  or (getattr(a, "journal", "") or "").upper().startswith("FDA")
                  or host == "fda.gov" or host.endswith(".fda.gov"))
        links.append(("FDA approval" if is_fda else "Source", source))
    journal = paper.get("journal") or ""
    links.append((f"Read paper ({journal})" if journal else "Read paper", paper["url"]))
    return links


def _share_links(a) -> tuple[str, str]:
    """Return (mailto_href, text_href) for one card, or ("", "") when off.

    Email: a mailto link with a short, clean message (subject + body).
    Text: many email apps (Gmail, Outlook) block sms: links inside emails, so
    the Text button opens carcino-s.com/share/, a small page that opens the
    reader's Messages app (or their phone's share sheet) with the text filled in.
    The text itself is one line plus a carcino-s.com/s/ link (see share_card.py).
    """
    if not SHARE_LINKS:
        return "", ""
    title = _plain(getattr(a, "title", "")) or "An oncology paper"
    so_what = _plain(getattr(a, "one_liner", ""))
    # The paper itself when one is attached to an FDA card, else the card's link.
    paper = (_card_links(a) or [("", "")])[-1][1]
    short_title = title if len(title) <= 110 else title[:107].rstrip() + "..."
    subject = f"Worth a look: {short_title}"
    body_parts = ["Thought you'd want to see this one:", title]
    if so_what:
        body_parts.append(so_what)
    if paper:
        body_parts.append(f"Paper: {paper}")
    body_parts.append(f"Shared from CarcinoS, a free weekly digest of practice-changing "
                      f"oncology papers: {INVITE_URL}?utm_source=share&utm_medium=email")
    body = "\n\n".join(body_parts)
    q = lambda x: urllib.parse.quote(x, safe="")
    # Text: the share page needs only the card id. It sends one short line plus
    # carcino-s.com/s/?c=<id>, which chat apps show as a CarcinoS picture card.
    text_href = f"{SHARE_PAGE_URL}?c={q(str(getattr(a, 'id', '')))}&t={q(short_title)}"
    return f"mailto:?subject={q(subject)}&body={q(body)}", text_href


def _care_team_sources(rows: list | None) -> str:
    """'Kisqali FDA label + trial' — the one line shown in the email.

    The rows themselves stay on the website card (collapsed), to keep the
    email short.
    """
    if not CARE_TEAM_PUBLIC:
        return ""
    rows = [r for r in (rows or []) if isinstance(r, dict) and r.get("text")]
    if not rows:
        return ""
    names: list[str] = []
    for r in rows:
        if r.get("source") == "label":
            n = r.get("brand") or r.get("drug") or ""
            if n and n not in names:
                names.append(n)
    bits = []
    if names:
        bits.append(", ".join(names) + " FDA label")
    if any(r.get("source") == "trial" for r in rows):
        bits.append("trial")
    return " + ".join(bits) or "trial"


# ---------------------------------------------------------------------------
# HTML email template
# ---------------------------------------------------------------------------

_EMAIL_CSS = """
body, table, td { margin:0; padding:0; border:0; }
body { background-color:#060609; }
"""


def _esc(s: Any) -> str:
    import html
    return html.escape(str(s or ""), quote=True)


def _safe_text(s: str) -> str:
    """Escape and append ellipsis if the text appears mid-sentence truncated."""
    s = (s or "").strip()
    if s and s[-1] not in ".!?)\"'":
        s = s + "…"
    return _esc(s)


# One-line announcement shown above the footer until this date (then it
# disappears automatically — no need to remove it).
ANNOUNCE_EMAIL_CATS_UNTIL = date(2026, 12, 22)
ANNOUNCE_EMAIL_CATS_TEXT = ("For those who want more: you can now choose to receive Incremental "
                            "and Horizon findings by email too. Practice Impacting stays the default.")
ANNOUNCE_EMAIL_CATS_LINK = "https://carcino-s.com/settings"


def _announcement_active() -> bool:
    return datetime.now(timezone.utc).date() <= ANNOUNCE_EMAIL_CATS_UNTIL


def _announcement_html() -> str:
    if not _announcement_active():
        return ""
    return f"""
  <!-- ANNOUNCEMENT -->
  <tr><td style="padding:28px 0 0;">
    <table width="100%" cellpadding="0" cellspacing="0" style="background:#72a37a;border-radius:10px;">
      <tr><td style="padding:16px 18px;font-family:Helvetica,Arial,sans-serif;">
        <span style="display:inline-block;background:#0b130c;color:#ffffff;font-size:10px;font-weight:800;letter-spacing:1.5px;padding:4px 9px;border-radius:20px;">NEW</span>
        <p style="margin:10px 0 12px;font-size:15px;line-height:1.45;font-weight:600;color:#0b130c;">{_esc(ANNOUNCE_EMAIL_CATS_TEXT)}</p>
        <a href="{ANNOUNCE_EMAIL_CATS_LINK}" style="display:inline-block;background:#0b130c;color:#ffffff;font-size:13px;font-weight:700;text-decoration:none;padding:9px 14px;border-radius:8px;">Choose what to receive &#8599;</a>
      </td></tr>
    </table>
  </td></tr>
"""


def build_email_html(
    alerts: list,
    scope: str,
    week_label: str,
    unsubscribe_url: str = "https://carcino-s.com/settings",
    papers_scanned: int = 0,
    headline: str = "Weekly Digest",
) -> str:
    scope_note = (
        "Radiation Oncology scope — showing only alerts with direct or indirect radiation oncology relevance."
        if scope == "radiation_oncology"
        else "All Oncology scope — across your selected disease sites."
    )

    pi  = [a for a in alerts if a.tier == "A"]
    inc = [a for a in alerts if a.tier == "B"]
    hor = [a for a in alerts if a.tier == "C"]

    # tier: (label, card_bg, card_border, header_bg, header_text, text_dark, text_mid, text_muted, badge_color)
    TIER_CARD = {
        "A": ("Practice Impacting", "#ffffff", "1px solid #d8e8d8", "#7a9e7d", "#ffffff", "#1a1a1a", "#333333", "#888888", "#3a6a3a"),
        # Same colours as the website: green / grey / white section headers.
        "B": ("Incremental",        "#ffffff", "1px solid #d6d6d6", "#c8c8c8", "#1a2a1a", "#1a1a1a", "#333333", "#888888", "#555555"),
        "C": ("Horizon",            "#ffffff", "1px solid #e2e2e2", "#ffffff", "#1a2a1a", "#1a1a1a", "#333333", "#888888", "#555555"),
    }
    TIER_SQUARES = {"A": "&#9632;&nbsp;&#9632;&nbsp;&#9632;", "B": "&#9632;&nbsp;&#9632;", "C": "&#9632;"}

    def _card(a, tier: str) -> str:
        is_conference = bool(getattr(a, "conference_source", ""))
        if is_conference:
            # Conference abstract cards use gold/amber styling and a distinct label
            label       = "Potentially Practice Impacting"
            card_bg     = "#fffbf2"
            card_border = "1px solid #e8c97a"
            header_bg   = "#c98a1a"
            header_text = "#ffffff"
            text_dark   = "#1a1200"
            text_mid    = "#3d2e00"
            text_muted  = "#7a6030"
            badge_color = "#9a6a00"
        else:
            label, card_bg, card_border, header_bg, header_text, text_dark, text_mid, text_muted, badge_color = TIER_CARD[tier]
        site_label = SITE_LABEL.get(a.disease_site_code or "", a.disease_site_code or "").upper()

        # Conference badge row — shown above journal/date for conference abstracts
        conference_badge_row = ""
        if is_conference:
            conf_label = _esc(a.conference_source.upper())
            conference_badge_row = f"""
              <tr><td style="padding-bottom:8px;">
                <span style="display:inline-block;font-size:10px;font-weight:700;letter-spacing:0.8px;color:#9a6a00;background:#fff3d0;border:1px solid #e8c97a;border-radius:4px;padding:3px 10px;font-family:Helvetica,Arial,sans-serif;">{conf_label} &nbsp;·&nbsp; CONFERENCE ABSTRACT</span>
              </td></tr>"""

        # Conference label row — shows "Potentially Practice Impacting" on the card itself,
        # making it visually distinct from regular Practice Impacting tier A cards.
        label_row = ""
        if is_conference:
            label_row = f"""
              <tr><td style="padding-bottom:6px;">
                <span style="font-size:12px;font-weight:700;color:{badge_color};font-family:Helvetica,Arial,sans-serif;letter-spacing:0.2px;">{_esc(label)}</span>
              </td></tr>"""

        # Journal / Date line
        meta_parts = []
        if a.journal:
            meta_parts.append(f'<strong style="color:{text_dark};font-family:Helvetica,Arial,sans-serif;">Journal:</strong> <em>{_esc(a.journal)}</em>')
        if a.pub_date:
            meta_parts.append(f'<strong style="color:{text_dark};font-family:Helvetica,Arial,sans-serif;">Date:</strong> {_esc(a.pub_date)}')
        meta_line = ' &nbsp;&middot;&nbsp; '.join(meta_parts)

        # Relevant population
        population_row = ""
        if a.population:
            population_row = f"""
              <tr><td style="padding-bottom:10px;">
                <p style="margin:0;font-size:13px;color:{text_mid};font-family:Helvetica,Arial,sans-serif;line-height:1.6;"><strong style="color:{text_dark};">Relevant population:</strong> {_safe_text(a.population)}</p>
              </td></tr>"""

        # Study / regimen — regimen_description is the human-readable narrative from the LLM
        study_display = _safe_text(a.study_design) if a.study_design else '<em style="color:{muted};">See full paper</em>'.format(muted=text_muted)
        study_row = f"""
              <tr><td style="padding-bottom:10px;">
                <p style="margin:0;font-size:13px;color:{text_mid};font-family:Helvetica,Arial,sans-serif;line-height:1.6;"><strong style="color:{text_dark};">Study / regimen:</strong> {study_display}</p>
              </td></tr>"""

        # Key findings — effect_size is the human-readable finding sentence from the LLM
        key_findings_text = a.effect_size or ""
        key_display = _safe_text(key_findings_text) if key_findings_text else '<em style="color:{muted};">See full paper</em>'.format(muted=text_muted)
        findings_row = f"""
              <tr><td style="padding-bottom:10px;">
                <p style="margin:0;font-size:13px;color:{text_dark};font-family:Helvetica,Arial,sans-serif;line-height:1.6;font-weight:600;"><strong>Key findings:</strong> {key_display}</p>
              </td></tr>"""

        # So what / clinical implication — always shown
        one_liner_display = _safe_text(a.one_liner) if a.one_liner else '<em style="color:{muted};">See full paper</em>'.format(muted=text_muted)
        one_liner_row = f"""
              <tr><td style="padding-bottom:14px;">
                <p style="margin:0;font-size:13px;color:{text_mid};font-family:Helvetica,Arial,sans-serif;line-height:1.6;"><strong style="color:{text_dark};">So what (clinical implication):</strong> {one_liner_display}</p>
              </td></tr>"""

        # Care Team — one line linking to the card (rows stay on the website)
        care_team_row = ""
        ct_sources = _care_team_sources(getattr(a, "care_team_rows", None))
        if ct_sources:
            care_team_row = f"""
              <tr><td style="padding-bottom:12px;">
                <a href="https://carcino-s.com/this-week/?utm_source=email&amp;utm_medium=digest#card-{_esc(str(a.id))}" style="display:block;background:#eef4ee;border-left:3px solid #4f8a5a;border-radius:4px;padding:7px 12px;font-size:12.5px;color:{text_dark};text-decoration:none;font-family:Helvetica,Arial,sans-serif;"><span style="color:#1db84a;font-size:13px;">&#9679;</span> <strong>Care team</strong> <span style="color:#3f4f43;">&middot; {_esc(ct_sources)} &mdash; details on the card &#8599;</span></a>
              </td></tr>"""

        # Contributing expert — photo, name and a link; the commentary itself is on the site
        expert_row = ""
        _x = getattr(a, "expert", None)
        if _x:
            _photo = _x.get("photo_url") or ""
            _photo_html = (
                f'<img src="{_esc(_photo)}" width="48" height="48" alt="" style="display:block;width:48px;height:48px;border-radius:50%;border:2px solid #72a37a;">'
                if _photo.startswith("https://") else
                '<div style="width:48px;height:48px;border-radius:50%;border:2px solid #72a37a;background:#4f8a5a;"></div>'
            )
            _aff = f' &middot; {_esc(_x.get("affiliation"))}' if _x.get("affiliation") else ""
            expert_row = f"""
              <tr><td style="padding-bottom:12px;">
                <a href="https://carcino-s.com/this-week/?utm_source=email&amp;utm_medium=digest#card-{_esc(str(a.id))}" style="display:block;background:#eef4ee;border-left:3px solid #4f8a5a;border-radius:4px;padding:8px 12px;text-decoration:none;">
                  <table cellpadding="0" cellspacing="0" border="0"><tr>
                    <td style="vertical-align:middle;padding-right:10px;">{_photo_html}</td>
                    <td style="vertical-align:middle;font-family:Helvetica,Arial,sans-serif;">
                      <span style="font-size:10px;font-weight:700;letter-spacing:0.8px;color:#3f6f48;">EXPERT COMMENTARY</span><br>
                      <span style="font-size:12.5px;font-weight:700;color:{text_dark};">{_esc(_expert_name(_x))}</span><span style="font-size:12px;color:#3f4f43;">{_aff}</span><br>
                      <span style="font-size:12.5px;font-weight:700;color:#4f8a5a;">Read it on CarcinoS &#8599;</span>
                    </td>
                  </tr></table>
                </a>
              </td></tr>"""

        # "Discuss on CarcinoS" deep-link, then Share buttons on their own line
        # (separate, padded buttons so they are easy to tap on a phone).
        mail_href, text_href = _share_links(a)
        share_html = ""
        if mail_href:
            pill = ("display:inline-block;margin:8px 8px 0 0;padding:7px 14px;border:1px solid #7da27d;background:#7da27d;"
                    "border-radius:16px;font-size:13px;font-weight:700;color:#ffffff;text-decoration:none;"
                    "font-family:Helvetica,Arial,sans-serif;")
            share_html = (
                f'<br><a href="{_esc(mail_href)}" style="{pill}">&#9993;&nbsp; Email a colleague</a>'
                f'<a href="{_esc(text_href)}" style="{pill}">&#128172;&nbsp; Text a colleague</a>'
            )
        discuss_row = f"""
              <tr><td style="padding-bottom:14px;">
                <a href="https://carcino-s.com/this-week/?utm_source=email&amp;utm_medium=digest#card-{_esc(str(a.id))}" style="font-size:14px;font-weight:800;color:#7da27d;text-decoration:none;font-family:Helvetica,Arial,sans-serif;">&#128172; Discuss on CarcinoS &#8599;</a>{share_html}
              </td></tr>"""

        # Divider + bottom row
        evidence_cell = ""
        if a.evidence_strength:
            ev = _esc(a.evidence_strength.upper())
            evidence_cell = f'<td style="vertical-align:middle;"><span style="font-size:10px;font-weight:700;letter-spacing:0.5px;color:{badge_color};border:1px solid {badge_color};border-radius:4px;padding:3px 8px;font-family:Helvetica,Arial,sans-serif;">EVIDENCE {ev}</span></td>'

        source_cell = ""
        links = _card_links(a)
        if links:
            _style = (f"font-size:12px;font-weight:700;color:{text_dark};text-decoration:none;"
                      "font-family:Helvetica,Arial,sans-serif;"
                      + ("white-space:nowrap;" if len(links) > 1 else ""))
            if len(links) > 1:  # keep the Evidence badge on one line on phones
                evidence_cell = evidence_cell.replace("font-size:10px;", "white-space:nowrap;font-size:10px;", 1)
            _links_html = " &nbsp; ".join(
                f'<a href="{_esc(u)}" style="{_style}">&#8599; {_esc(t)}'
                + (" &nbsp;&#9632;&nbsp;&#9632;&nbsp;&#9632;" if len(links) == 1 else "") + "</a>"
                for t, u in links)
            source_cell = f'<td align="right" style="vertical-align:middle;{"padding-left:14px;line-height:1.7;" if len(links) > 1 else ""}">{_links_html}</td>'

        bottom_row = ""
        if evidence_cell or source_cell:
            bottom_row = f"""
              <tr><td style="padding-top:2px;border-top:1px solid rgba(0,0,0,0.1);">
                <table width="100%" cellpadding="0" cellspacing="0" style="padding-top:10px;"><tr>{evidence_cell}{source_cell}</tr></table>
              </td></tr>"""

        return f"""
        <table width="100%" cellpadding="0" cellspacing="0" style="background:{card_bg};border:{card_border};border-radius:10px;margin-bottom:10px;">
          <tr><td style="padding:16px 18px;">
            <table width="100%" cellpadding="0" cellspacing="0">
              {conference_badge_row}
              {label_row}
              <tr><td style="font-size:11px;color:{text_muted};padding-bottom:8px;font-family:Helvetica,Arial,sans-serif;">{meta_line}</td></tr>
              <tr><td style="font-size:15px;font-weight:700;color:{text_dark};line-height:1.4;padding-bottom:12px;font-family:Helvetica,Arial,sans-serif;"><strong>Title:</strong> {_esc(a.title)}</td></tr>
              {population_row}
              {study_row}
              {findings_row}
              {one_liner_row}{expert_row}{care_team_row}
              {discuss_row}
              {bottom_row}
            </table>
          </td></tr>
        </table>"""

    def _section(tier: str, items: list) -> str:
        if not items:
            return ""
        label = TIER_LABEL[tier]
        _, _, _, header_bg, header_text, _, _, _, _ = TIER_CARD[tier]
        squares = TIER_SQUARES[tier]
        count = len(items)
        cards = "".join(_card(a, tier) for a in items)
        # Light headers (Incremental grey, Horizon white) need dark secondary text.
        light = tier in ("B", "C")
        sq_color    = "rgba(0,0,0,0.45)" if light else "rgba(255,255,255,0.4)"
        count_color = "rgba(0,0,0,0.45)" if light else "rgba(255,255,255,0.6)"
        hdr_border  = "border:1px solid rgba(0,0,0,0.10);" if tier == "C" else ""
        return f"""
        <tr><td style="padding-top:24px;padding-bottom:10px;">
          <table width="100%" cellpadding="0" cellspacing="0" style="background:{header_bg};border-radius:8px;{hdr_border}">
            <tr><td style="padding:13px 16px;">
              <table width="100%" cellpadding="0" cellspacing="0">
                <tr>
                  <td style="vertical-align:middle;">
                    <span style="font-size:9px;color:{sq_color};margin-right:8px;">{squares}</span>
                    <span style="font-size:13px;font-weight:700;color:{header_text};letter-spacing:0.3px;font-family:Helvetica,Arial,sans-serif;">{_esc(label)}</span>
                  </td>
                  <td align="right" style="vertical-align:middle;font-size:12px;color:{count_color};font-family:Helvetica,Arial,sans-serif;">{count} finding{"s" if count != 1 else ""}</td>
                </tr>
              </table>
            </td></tr>
          </table>
        </td></tr>
        <tr><td>{cards}</td></tr>"""

    body_rows = _section("A", pi) + _section("B", inc) + _section("C", hor)
    if not body_rows:
        body_rows = '<tr><td style="text-align:center;padding:24px;color:rgba(255,255,255,0.3);font-size:13px;border:1px dashed rgba(255,255,255,0.08);border-radius:10px;">No new updates matched your preferences this week.</td></tr>'

    total = len(alerts)
    _updates = f'{total} update{"s" if total != 1 else ""}'
    if headline == "Weekly Digest":
        # Weekly email: unchanged.
        header_line = (
            f'{_esc(headline)} &middot; {_esc(week_label)} &middot; {_updates}'
            + (f" &middot; <strong style='color:rgba(255,255,255,0.75);'>{papers_scanned:,} papers scanned</strong>" if papers_scanned > 0 else "")
            + " &middot; Sent on Tuesdays"
        )
    else:
        # Meeting special edition: "Meeting Highlights · SABCS 2026 · 14 updates"
        # (no weekly paper count, no "Sent on Tuesdays").
        header_line = f'{_esc(headline)} &middot; {_esc(week_label)} &middot; {_updates}'
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8"/>
  <meta name="viewport" content="width=device-width,initial-scale=1"/>
  <title>CarcinoS {_esc(headline)} &middot; {_esc(week_label)}</title>
  <style>{_EMAIL_CSS}</style>
</head>
<body style="background-color:#060609;margin:0;padding:0;">
<table width="100%" cellpadding="0" cellspacing="0" style="background-color:#060609;">
<tr><td align="center" style="padding:32px 16px 60px;">
<table width="600" cellpadding="0" cellspacing="0" style="max-width:600px;width:100%;">

  <!-- HEADER -->
  <tr><td style="padding-bottom:24px;border-bottom:1px solid rgba(255,255,255,0.1);">
    <table width="100%" cellpadding="0" cellspacing="0">
      <tr>
        <td width="48" valign="middle">
          <div style="width:40px;height:40px;border:1.5px solid rgba(255,255,255,0.5);border-radius:9px;background:rgba(255,255,255,0.04);text-align:center;line-height:40px;font-family:Georgia,serif;font-size:15px;font-weight:800;color:#72a37a;">CS</div>
        </td>
        <td valign="middle" style="padding-left:12px;">
          <p style="margin:0;font-size:20px;font-weight:700;color:#ffffff;font-family:Helvetica,Arial,sans-serif;letter-spacing:-0.3px;">Carcino<span style="color:#72a37a;">S</span></p>
          <p style="margin:0;font-size:12px;color:rgba(255,255,255,0.45);font-family:Helvetica,Arial,sans-serif;">{header_line}</p>
        </td>
      </tr>
    </table>
  </td></tr>

  <!-- CTA BANNER -->
  <tr><td style="padding:20px 0 4px;">
    <table width="100%" cellpadding="0" cellspacing="0" style="background:rgba(114,163,122,0.08);border:1px solid rgba(114,163,122,0.25);border-radius:8px;">
      <tr><td style="padding:12px 18px;">
        <table width="100%" cellpadding="0" cellspacing="0">
          <tr>
            <td style="font-size:12px;color:rgba(255,255,255,0.5);font-family:Helvetica,Arial,sans-serif;">View the full interactive digest online</td>
            <td align="right">
              <a href="https://carcino-s.com/this-week/?utm_source=email&amp;utm_medium=digest" style="font-size:12px;font-weight:700;color:#72a37a;text-decoration:none;font-family:Helvetica,Arial,sans-serif;">Open this week &#8599;</a>
            </td>
          </tr>
        </table>
      </td></tr>
    </table>
  </td></tr>

  <!-- SCOPE NOTE -->
  <tr><td style="padding:14px 0 0;">
    <p style="margin:0;font-size:12px;color:rgba(255,255,255,0.35);font-family:Helvetica,Arial,sans-serif;line-height:1.5;">{_esc(scope_note)}</p>
  </td></tr>

  <!-- ARTICLES -->
  {body_rows}
{_announcement_html()}
  <!-- FOOTER -->
  <tr><td style="padding-top:44px;border-top:1px solid rgba(255,255,255,0.07);margin-top:44px;">
    <p style="margin:0 0 6px;font-size:11px;color:rgba(255,255,255,0.25);font-family:Helvetica,Arial,sans-serif;line-height:1.7;">
      You're receiving this because you signed up for CarcinoS early access.<br/>
      <a href="{_esc(unsubscribe_url)}" style="color:rgba(114,163,122,0.8);text-decoration:none;">Manage preferences</a>
      &nbsp;&middot;&nbsp;
      <a href="{_esc(unsubscribe_url)}" style="color:rgba(114,163,122,0.8);text-decoration:none;">Unsubscribe</a>
    </p>
    <p style="margin:6px 0 0;font-size:11px;color:rgba(255,255,255,0.2);font-family:Helvetica,Arial,sans-serif;">
      CarcinoS &middot; Salient Oncology Intelligence &middot; carcino-s.com
    </p>
    <p style="margin:12px 0 0;padding-top:12px;border-top:1px solid rgba(255,255,255,0.05);font-size:10px;color:rgba(255,255,255,0.2);font-family:Helvetica,Arial,sans-serif;">
      <a href="https://carcino-s.com/tos/" style="color:rgba(255,255,255,0.2);text-decoration:none;">Terms of Service</a>
      &nbsp;|&nbsp;
      <a href="https://carcino-s.com/privacy/" style="color:rgba(255,255,255,0.2);text-decoration:none;">Privacy Policy</a>
      &nbsp;|&nbsp;
      <a href="https://carcino-s.com/disclaimer/" style="color:rgba(255,255,255,0.2);text-decoration:none;">Medical Disclaimer</a>
    </p>
  </td></tr>

</table>
</td></tr>
</table>
</body>
</html>"""


def build_push_messages(alerts: list, scope: str) -> list[dict]:
    """Build Expo push message objects — one per alert, Tier A only for push
    (to avoid overwhelming users; all tiers go in the email digest)."""
    pi = [a for a in alerts if a.tier == "A"]
    if not pi:
        # Send a single summary push if no Tier A but there are other alerts
        if alerts:
            return [{
                "title": "CarcinoS Weekly Update",
                "body": f"{len(alerts)} new oncology update{'s' if len(alerts) != 1 else ''} in your digest.",
                "data": {"type": "weekly_summary"},
            }]
        return []

    messages = []
    for a in pi[:3]:  # Cap at 3 push notifications per week
        site_label = SITE_LABEL.get(a.disease_site_code or "", "")
        conf_source = getattr(a, "conference_source", "")
        if conf_source:
            title = f"[{site_label}] {conf_source} — Potentially Practice Impacting" if site_label else f"{conf_source} — Potentially Practice Impacting"
        else:
            title = f"[{site_label}] Practice Impacting" if site_label else "Practice Impacting Update"
        body = (a.one_liner or a.title or "")[:200]
        messages.append({
            "title": title,
            "body": body,
            "data": {"type": "alert", "tier": "A"},
        })
    return messages


# ---------------------------------------------------------------------------
# Sending helpers
# ---------------------------------------------------------------------------

def build_email_text(alerts: list, scope: str, week_label: str, headline: str = "Weekly Digest") -> str:
    """Plain-text fallback for the HTML digest. Required for deliverability."""
    pi  = [a for a in alerts if a.tier == "A"]
    inc = [a for a in alerts if a.tier == "B"]
    hor = [a for a in alerts if a.tier == "C"]

    lines = [
        f"CarcinoS {headline} — {week_label}",
        "=" * 50,
        "",
    ]

    def _section(label: str, items: list) -> list[str]:
        if not items:
            return []
        out = [f"── {label.upper()} ──", ""]
        for a in items:
            out.append(f"• {a.title or '(no title)'}")
            if a.journal:
                out.append(f"  Journal: {a.journal}")
            if a.effect_size:
                out.append(f"  Key finding: {a.effect_size}")
            if a.one_liner:
                out.append(f"  So what: {a.one_liner}")
            _x = getattr(a, "expert", None)
            if _x:
                out.append(f"  Expert commentary from {_expert_name(_x)}: https://carcino-s.com/this-week/?utm_source=email&utm_medium=digest#card-{a.id}")
            _ct = _care_team_sources(getattr(a, "care_team_rows", None))
            if _ct:
                out.append(f"  Care team ({_ct}): https://carcino-s.com/this-week/?utm_source=email&utm_medium=digest#card-{a.id}")
            links = _card_links(a)
            if len(links) == 1:
                out.append(f"  Link: {links[0][1]}")
            else:
                out.extend(f"  {t}: {u}" for t, u in links)
            out.append("")
        return out

    lines += _section("Practice Impacting", pi)
    lines += _section("Incremental", inc)
    lines += _section("Horizon", hor)

    if _announcement_active():
        lines += ["NEW: " + ANNOUNCE_EMAIL_CATS_TEXT + " Choose what to receive: " + ANNOUNCE_EMAIL_CATS_LINK, ""]
    lines += [
        "-" * 50,
        "View the full digest: https://carcino-s.com/this-week/?utm_source=email&utm_medium=digest",
        "Manage preferences / Unsubscribe: https://carcino-s.com/settings",
        "",
        "CarcinoS · Salient Oncology Intelligence · carcino-s.com",
    ]
    return "\n".join(lines)


def send_email(
    resend_api_key: str,
    from_email: str,
    to_email: str,
    subject: str,
    html_body: str,
    text_body: str = "",
    unsubscribe_url: str = "https://carcino-s.com/settings",
    dry_run: bool = False,
) -> bool:
    """Send via Resend SDK. Returns True on success."""
    if dry_run:
        print(f"    [DRY RUN] Would email → {to_email}: {subject}")
        return True
    try:
        import resend
        resend.api_key = resend_api_key
        params = {
            "from": from_email,
            "to": [to_email],
            "subject": subject,
            "html": html_body,
            # Plain-text fallback — required for deliverability at institutional
            # mail filters (Proofpoint, Mimecast). HTML-only emails score poorly.
            "text": text_body or subject,
            # List-Unsubscribe headers — required for bulk/digest email.
            # Institutional spam filters (especially Proofpoint) look for these
            # in any recurring digest. RFC 8058 one-click variant is included
            # alongside the mailto: fallback for maximum compatibility.
            "headers": {
                "List-Unsubscribe": f"<{unsubscribe_url}>, <mailto:unsubscribe@carcino-s.com?subject=unsubscribe>",
                "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
            },
        }
        email = resend.Emails.send(params)
        print(f"    [EMAIL SENT] {to_email} — id: {email.get('id', '?')}")
        return True
    except Exception as e:
        print(f"    [EMAIL ERROR] {to_email}: {e}", file=sys.stderr)
        return False


def send_push(
    push_token: str,
    messages: list[dict],
    dry_run: bool = False,
) -> bool:
    """Send via Expo Push API. Returns True on success."""
    if not messages:
        return True
    if dry_run:
        print(f"    [DRY RUN] Would push → {push_token[:30]}… ({len(messages)} message(s))")
        return True
    try:
        import urllib.request
        payloads = [{"to": push_token, **msg} for msg in messages]
        data = json.dumps(payloads).encode()
        req = urllib.request.Request(
            "https://exp.host/--/api/v2/push/send",
            data=data,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status in (200, 201)
    except Exception as e:
        print(f"    [PUSH ERROR] {push_token[:30]}…: {e}", file=sys.stderr)
        return False


# ---------------------------------------------------------------------------
# Emailed categories (Practice Impacting / Incremental / Horizon)
# ---------------------------------------------------------------------------
# A card's tier IS its category on the site (A = Practice Impacting,
# B = Incremental, C = Horizon); the database stores the same label in
# alerts.category (migration 19). Each person chooses which categories they
# want emailed (user_preferences.email_categories). Before migration 19 is run,
# the older min_tier setting is used instead, so behaviour is unchanged.

TIER_TO_CATEGORY = {"A": "practice_impacting", "B": "incremental", "C": "horizon"}
ALL_CATEGORIES = ("practice_impacting", "incremental", "horizon")
DEFAULT_CATEGORIES = frozenset({"practice_impacting"})


def categories_from_min_tier(min_tier) -> frozenset:
    t = (str(min_tier or "A")).upper()
    if t == "C":
        return frozenset(ALL_CATEGORIES)
    if t == "B":
        return frozenset({"practice_impacting", "incremental"})
    return DEFAULT_CATEGORIES


def categories_from_pref_row(row: dict | None) -> frozenset:
    """Emailed categories for one user_preferences row (or the default)."""
    if not row:
        return DEFAULT_CATEGORIES
    cats = row.get("email_categories")
    if isinstance(cats, list):
        chosen = frozenset(c for c in cats if c in ALL_CATEGORIES)
        if chosen:
            return chosen
    return categories_from_min_tier(row.get("min_tier"))


def load_expert_commentary(sb) -> dict:
    """alert_id (str) -> contributing-expert commentary row. Never raises.

    Uses get_expert_commentary (migration 22), which returns only commentary the
    editor switched on, on published cards. If the migration hasn't been run or
    anything fails, returns {} and the email looks exactly as before."""
    try:
        rows = sb.rpc("get_expert_commentary", {"p_alert_ids": None}).execute().data or []
        return {str(r["alert_id"]): r for r in rows if r.get("alert_id") and r.get("commentary")}
    except Exception as e:
        print(f"  [INFO] expert commentary not available ({e}); emails sent without it", file=sys.stderr)
        return {}


def _expert_name(x: dict) -> str:
    return ", ".join(p for p in (x.get("display_name"), x.get("credentials")) if p)


def load_email_categories(sb) -> dict:
    """user_id -> frozenset of emailed categories. Never raises."""
    rows = None
    try:
        rows = sb.table("user_preferences").select("user_id, min_tier, email_categories").execute().data
    except Exception as e:
        # Column not there yet (migration 19 not run): fall back to min_tier.
        print(f"  [INFO] email_categories not available ({e}); using min_tier", file=sys.stderr)
        try:
            rows = sb.table("user_preferences").select("user_id, min_tier").execute().data
        except Exception as e2:
            print(f"  [WARN] could not read user_preferences ({e2}); defaulting to Practice Impacting only", file=sys.stderr)
            rows = []
    return {r["user_id"]: categories_from_pref_row(r) for r in (rows or []) if r.get("user_id")}


def filter_to_categories(alerts: list, categories) -> list:
    """Keep only cards in the person's chosen categories (order preserved)."""
    cats = set(categories or DEFAULT_CATEGORIES)
    return [a for a in alerts if TIER_TO_CATEGORY.get(a.tier) in cats]


# ---------------------------------------------------------------------------
# Main delivery loop
# ---------------------------------------------------------------------------

def run_delivery(config: Config, days: int = 7, dry_run: bool = False, user_email: str | None = None, label: str | None = None, subject_override: str | None = None, cards_since: "datetime | None" = None) -> dict:
    """
    Fetch all opted-in subscribers, pull their filtered alert feeds, and deliver.

    If user_email is set, only that subscriber is processed (useful for one-off sends).

    Returns a summary dict with counts for logging.
    """
    try:
        from supabase import create_client
    except ImportError:
        print("ERROR: supabase-py not installed.", file=sys.stderr)
        sys.exit(2)

    if not (config.supabase_url and config.supabase_service_role_key):
        print("ERROR: SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY not set.", file=sys.stderr)
        sys.exit(2)

    resend_key  = os.getenv("RESEND_API_KEY", "")
    from_email  = os.getenv("CARCINOS_FROM_EMAIL", "CarcinoS <digest@carcino-s.com>")

    sb = create_client(config.supabase_url, config.supabase_service_role_key)

    # Fetch all verified subscribers who want email or push delivery.
    # verified = false (the default) means the user signed up but has not yet
    # been activated — they will not receive digests until verified is set to
    # true in Supabase Studio (Table Editor → users → edit row).
    resp = sb.table("users") \
        .select("id, email, delivery, push_token") \
        .in_("delivery", ["email", "push", "both"]) \
        .eq("verified", True) \
        .execute()

    subscribers = resp.data or []
    if user_email:
        subscribers = [s for s in subscribers if s.get("email", "").lower() == user_email.lower()]
        print(f"Delivery run (single-user): {user_email}, days={days}, dry_run={dry_run}")
    else:
        print(f"Delivery run: {len(subscribers)} subscriber(s), days={days}, dry_run={dry_run}")

    as_of = date.today()
    monday = as_of - timedelta(days=as_of.weekday())
    # Show the scanned week: the 7 days ending on the most recent Sunday
    last_sunday = monday - timedelta(days=1)
    prior_monday = last_sunday - timedelta(days=6)
    if prior_monday.month == last_sunday.month:
        week_label = f"{prior_monday.strftime('%B')} {prior_monday.day} – {last_sunday.day}, {last_sunday.year}"
    else:
        week_label = f"{prior_monday.strftime('%B')} {prior_monday.day} – {last_sunday.strftime('%B')} {last_sunday.day}, {last_sunday.year}"

    if label:
        week_label = label
    headline = "Meeting Highlights" if label else "Weekly Digest"

    stats = {"total": len(subscribers), "email_sent": 0, "push_sent": 0, "skipped": 0, "errors": 0}

    # Fetch this week's scan count from pipeline_runs (non-critical: silently skip if absent)
    papers_scanned = 0
    try:
        run_rows = sb.table("pipeline_runs") \
            .select("stats_json") \
            .order("run_date", desc=True) \
            .limit(1) \
            .execute()
        if run_rows.data:
            papers_scanned = run_rows.data[0].get("stats_json", {}).get("papers_fetched", 0) or 0
    except Exception:
        pass  # non-critical

    # Share preview images, rendered once per alert for the whole run (share_card.py).
    share_cards_done: set = set()

    # Which categories each person wants emailed (default: Practice Impacting only).
    email_categories = load_email_categories(sb)

    # Contributing-expert commentary, once for the whole run (empty if none / not set up).
    expert_by_alert = load_expert_commentary(sb)
    if expert_by_alert:
        print(f"Expert commentary on {len(expert_by_alert)} published card(s)")

    for sub in subscribers:
        user_id  = sub["id"]
        email    = sub["email"]
        delivery = sub.get("delivery", "email")
        token    = sub.get("push_token")

        print(f"  → {email} | delivery={delivery}")

        try:
            alerts, scope = fetch_for_user(config, user_id=user_id, days=days, as_of=as_of, since=cards_since)
        except Exception as e:
            print(f"    [ERROR] fetch_for_user failed: {e}", file=sys.stderr)
            stats["errors"] += 1
            continue

        # Drop any alert whose journal publication date is more than 10 days old.
        # The pipeline looks back 7 days; delivery runs up to 2 days later (Tuesday
        # after Monday pipeline). 10 days gives a 1-day safety margin without
        # letting articles from the prior week bleed into the current digest.
        pub_cutoff = as_of - timedelta(days=10)
        def _recent_enough(a) -> bool:
            if not a.pub_date:
                return True  # no date → keep (don't silently drop)
            try:
                from datetime import date as _date
                pd = _date.fromisoformat(str(a.pub_date)[:10])
                return pd >= pub_cutoff
            except ValueError:
                return True  # unparseable → keep
        before = len(alerts)
        if cards_since is None:
            # Weekly digest only. A meeting edition is already limited to cards
            # published since --cards-since, so this check is not applied there.
            alerts = [a for a in alerts if _recent_enough(a)]
        dropped = before - len(alerts)
        if dropped:
            print(f"    Dropped {dropped} alert(s) with pub_date older than {pub_cutoff}")

        # Deduplicate: drop alerts already sent to this user in a previous digest.
        # digest_deliveries holds one row per (user_id, alert_id); presence means
        # the article was included in a prior successful send.
        try:
            delivered_rows = sb.table("digest_deliveries") \
                .select("alert_id") \
                .eq("user_id", user_id) \
                .execute()
            already_sent = {r["alert_id"] for r in (delivered_rows.data or [])}
        except Exception as e:
            # Non-fatal: if the table doesn't exist yet, skip dedup rather than
            # blocking delivery.  Log loudly so the operator notices.
            print(f"    [WARN] digest_deliveries query failed (run migration 09?): {e}", file=sys.stderr)
            already_sent = set()

        before_dedup = len(alerts)
        alerts = [a for a in alerts if a.id not in already_sent]
        deduped = before_dedup - len(alerts)
        if deduped:
            print(f"    Deduped {deduped} alert(s) already sent in a prior digest")

        if not alerts:
            print(f"    No new alerts this week — skipping")
            stats["skipped"] += 1
            continue

        # Keep only the categories this person chose to have emailed
        # (Practice Impacting / Incremental / Horizon, any combination).
        # Send only if at least one card is left; otherwise no email this week.
        cats = email_categories.get(user_id, DEFAULT_CATEGORIES)
        held = len(alerts)
        alerts = filter_to_categories(alerts, cats)
        if not alerts:
            print(f"    Nothing in chosen categories ({', '.join(sorted(cats))}) — skipping ({held} other card(s) held)")
            stats["skipped"] += 1
            continue

        print(f"    {len(alerts)} alert(s) | scope={scope}")

        for a in alerts:
            try:
                a.expert = expert_by_alert.get(str(a.id))
            except Exception:
                pass

        if SHARE_LINKS:
            ensure_share_cards(sb, alerts, share_cards_done, SITE_LABEL, dry_run=dry_run)

        # EMAIL
        email_ok = False
        if delivery in ("email", "both") and resend_key:
            unsubscribe_url = f"https://carcino-s.com/unsubscribe?uid={user_id}"
            html_body  = build_email_html(alerts, scope, week_label, unsubscribe_url=unsubscribe_url, papers_scanned=papers_scanned, headline=headline)
            text_body  = build_email_text(alerts, scope, week_label, headline=headline)
            subject    = subject_override if subject_override else f"CarcinoS Weekly Digest | {week_label}"
            email_ok = send_email(
                resend_key, from_email, email, subject, html_body,
                text_body=text_body,
                unsubscribe_url=unsubscribe_url,
                dry_run=dry_run,
            )
            if email_ok:
                stats["email_sent"] += 1

        # PUSH
        push_ok = False
        if delivery in ("push", "both") and token:
            messages = build_push_messages(alerts, scope)
            push_ok = send_push(token, messages, dry_run=dry_run)
            if push_ok:
                stats["push_sent"] += 1

        # Record deliveries so these alerts are never re-sent to this user.
        # Only record on a successful send (email or push) to avoid marking
        # articles as "delivered" when the send actually failed.
        # In dry-run mode, send_email/send_push return True — we intentionally
        # skip recording so dry runs don't poison the dedup table.
        if (email_ok or push_ok) and not dry_run and already_sent is not None:
            rows_to_insert = [
                {"user_id": user_id, "alert_id": a.id}
                for a in alerts
            ]
            try:
                sb.table("digest_deliveries") \
                    .upsert(rows_to_insert, on_conflict="user_id,alert_id") \
                    .execute()
                print(f"    Recorded {len(rows_to_insert)} delivery row(s)")
            except Exception as e:
                # Non-fatal: article was delivered; dedup will re-try next run.
                print(f"    [WARN] Failed to record deliveries: {e}", file=sys.stderr)

    print(f"\nDelivery complete: {stats}")
    return stats


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _build_argparser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="carcinos-deliver",
        description="Send weekly CarcinoS digest via email (Resend) and push (Expo).",
    )
    p.add_argument("--days", type=int, default=7,
        help="Lookback window in days (default 7).")
    p.add_argument("--dry-run", action="store_true",
        help="Print what would be sent without actually sending.")
    p.add_argument("--user-email", type=str, default=None,
        help="If set, only deliver to this subscriber (one-off send).")
    p.add_argument("--label", type=str, default=None,
        help="Override the week label and email headline (e.g. 'ASTRO 2026').")
    p.add_argument("--cards-since", type=str, default=None,
        help="Meeting editions: include only cards published on/after this date "
             "(YYYY-MM-DD, Eastern). Keeps this week's regular cards out.")
    p.add_argument("--subject", type=str, default=None,
        help="Override the email subject line entirely.")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_argparser().parse_args(argv)
    cfg  = Config.from_env()
    cards_since = None
    if args.cards_since:
        from zoneinfo import ZoneInfo
        d = date.fromisoformat(args.cards_since)
        # Midnight Eastern on that date.
        cards_since = datetime(d.year, d.month, d.day, tzinfo=ZoneInfo("America/New_York"))
        print(f"Meeting edition: only cards published since {cards_since.isoformat()}")
    run_delivery(cfg, days=args.days, dry_run=args.dry_run, user_email=args.user_email, label=args.label, subject_override=args.subject, cards_since=cards_since)
    return 0


if __name__ == "__main__":
    sys.exit(main())
