"""
CarcinoS New Year 2027 email (one-time send, Tuesday January 5, 2027).

Sends ONE email per member: the New Year greeting and three questions, then this
week's regular cards (if that member has any), then the ten papers from 2026.
Members with no new cards get the same email without the "New this week" part.

It uses the regular weekly delivery (deliver.py) unchanged to pick each member's
cards and record them, so running the weekly delivery afterwards sends nobody a
second copy. Each member can receive this email only once (campaign_sends table).

  python -m carcinos_ingestion.new_year --dry-run
  python -m carcinos_ingestion.new_year --test-to you@example.com   # real email, records nothing
  python -m carcinos_ingestion.new_year --send-to-everyone
"""
from __future__ import annotations
import argparse
import html
import os
import re
import sys
import time
from datetime import datetime, timezone
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from . import deliver
from .config import Config

CAMPAIGN = "new_year_2027"
SITE = "https://carcino-s.com"
IMG = SITE + "/email/new-year-2027/"
SUBJECT = "Happy New Year from CarcinoS"

G = "#72a37a"
GOLD = "#e8c97a"
F = "font-family:Helvetica,Arial,sans-serif;"
S = "font-family:Georgia,'Times New Roman',serif;"
WM = f'<span style="color:#fff;">Carcino</span><span style="color:{G};">S</span>'
WMD = f'<span style="{F}font-weight:700;color:#0b130c;">Carcino</span><span style="{F}font-weight:700;color:#fff;">S</span>'

# (title, journal and site, [(link text or "", card id), ...])
TOP = [
    ("Multidisciplinary management of resectable stage III non-small cell lung cancer: upfront management",
     "Practical Radiation Oncology · Thoracic", [("", "dab70a4c-aca7-48f3-a10b-3005dc78510f")]),
    ("NRG-LU002: maintenance therapy with or without local consolidative therapy in limited metastatic NSCLC",
     "Journal of Clinical Oncology · Thoracic", [("", "e380871a-930c-4130-8ecb-7a00e1428ca4")]),
    ("Chlorophyllin to prevent toxicity during total neoadjuvant therapy for rectal cancer",
     "JAMA Oncology · Gastrointestinal", [("", "8eb36f35-d103-45ee-8ad4-bfcc6ae6fa7a")]),
    ("CSCO-ASCO nasopharyngeal carcinoma guidelines",
     "Journal of Clinical Oncology · Head and Neck",
     [("Stage IB to III", "c032987c-1390-452f-831b-db89dc1bab37"),
      ("Recurrent or metastatic", "10aed5a2-d483-418c-97fb-bf976954233b")]),
    ("FDA approves adjuvant giredestrant for ER-positive, HER2-negative early breast cancer at intermediate to high risk of recurrence",
     "FDA · Breast", [("", "a50df379-ada5-4a02-8f69-71e5ddb0e046")]),
]
PICKS = [
    ("RT CHARM: hypofractionated postmastectomy radiation with breast reconstruction",
     "Journal of Clinical Oncology · Breast", [("", "bd94bfcb-c6b6-45ca-a795-4a29d95a736e")]),
    ("FDA approves Lu 177 vipivotide tetraxetan with an ARPI for metastatic hormone-sensitive prostate cancer",
     "FDA · Genitourinary", [("", "21c73a06-e5d4-4e88-a02d-77aaecad703b")]),
    ("FDA approves daraxonrasib for metastatic pancreatic adenocarcinoma",
     "FDA · Gastrointestinal", [("", "22664fef-8347-4969-9c09-67260b676799")]),
    ("ROAM/EORTC-1308: radiotherapy versus observation after resection of atypical meningioma",
     "Lancet · CNS", [("", "77eb8ab7-d330-4fde-94a1-d4255f827298")]),
    ("KEYNOTE-C93: first-line pembrolizumab versus chemotherapy in mismatch repair-deficient endometrial cancer",
     "Lancet · Gynecologic", [("", "3a6128ab-6aff-4cac-8dc0-8b9fe22ae295")]),
]
NEXT = [("experts", "Expert commentary on more cards"), ("podcast", "An 8-minute weekly podcast"),
        ("careteam", "Care team notes for nurses and APPs"), ("recaps", "Quarterly recaps by disease site"),
        ("cme", "CME credit"), ("asis", "I like it as it is")]


def _e(s: str) -> str:
    return html.escape(s, quote=True)


def _card_url(cid: str) -> str:
    return f"{SITE}/this-week/?utm_source=email&utm_medium=newyear#card-{cid}"


def _vote(uid: str, q: str, a: str = "") -> str:
    return f"{SITE}/feedback/?" + urlencode({"u": uid, "q": q, "a": a})


def _title(kicker: str, text: str, sub: str = "", color: str = G) -> str:
    sub = f'<p style="margin:6px 0 0;font-size:14px;color:#b5b5be;{F}">{sub}</p>' if sub else ""
    return (f'<tr><td style="padding:40px 0 16px;"><p style="margin:0 0 6px;font-size:12px;font-weight:700;letter-spacing:2px;color:{color};{F}">{kicker}</p>'
            f'<p style="margin:0;font-size:27px;line-height:1.25;color:#fff;{S}">{text}</p>{sub}</td></tr>')


def _paper(i: int, title: str, meta: str, links: list, bg: str, arrow: str) -> str:
    t = f"margin:0;font-size:15.5px;font-weight:700;line-height:1.4;color:#161616;{F}"
    if len(links) == 1:
        u = _e(_card_url(links[0][1]))
        body = f'<a href="{u}" style="display:block;color:#161616;text-decoration:none;">{_e(title)}</a>'
        extra = ""
        num = f'<a href="{u}" style="color:#0b130c;text-decoration:none;">{i}</a>'
        arr = f'<a href="{u}" style="color:{arrow};text-decoration:none;">&#8250;</a>'
    else:
        body, num, arr = _e(title), str(i), "&nbsp;"
        extra = (f'<p style="margin:7px 0 0;font-size:14px;line-height:1.7;{F}">' + " &nbsp;&nbsp; ".join(
            f'<a href="{_e(_card_url(c))}" style="color:#3f6b48;font-weight:700;text-decoration:none;white-space:nowrap;">{_e(x)} &#8250;</a>'
            for x, c in links) + "</p>")
    return (f'<tr><td style="padding:0 0 12px;"><table width="100%" cellpadding="0" cellspacing="0" style="background:#fff;border-radius:12px;"><tr>'
            f'<td width="64" align="center" valign="middle" style="background:{bg};border-radius:12px 0 0 12px;{S}font-size:30px;color:#0b130c;">{num}</td>'
            f'<td style="padding:17px 14px 17px 18px;"><p style="margin:0 0 5px;font-size:11.5px;font-weight:700;color:#5b6b5b;{F}">{_e(meta)}</p>'
            f'<p style="{t}">{body}</p>{extra}</td>'
            f'<td width="34" valign="middle" style="font-size:20px;{F}">{arr}</td></tr></table></td></tr>')


def _chip(url: str, text: str, w: str) -> str:
    return (f'<td width="{w}" height="38" valign="middle" align="center" style="border:1px solid #4a6b50;border-radius:9px;">'
            f'<a href="{_e(url)}" style="display:block;padding:9px 6px;color:#fff;font-size:13px;line-height:1.3;text-decoration:none;{F}">{_e(text)}</a></td>')


def _survey(uid: str) -> str:
    gap = '<td width="2%" style="font-size:0;">&nbsp;</td>'
    h = f"font-size:16px;line-height:1.35;font-weight:700;color:#fff;{F}"

    def thumb(a, img, label):
        return (f'<td width="70" align="center" valign="middle"><a href="{_e(_vote(uid, "useful", a))}" style="display:block;text-decoration:none;color:#c9d4cb;font-size:11px;font-weight:700;white-space:nowrap;{F}">'
                f'<img src="{IMG}{img}" width="52" height="52" alt="" style="display:block;margin:0 auto -4px;border:0;">{label}</a></td>')
    amount = gap.join(_chip(_vote(uid, "amount", a), t, "32%") for a, t in (("little", "Too little"), ("right", "Just right"), ("much", "Too much")))
    rows = '<tr><td height="7" colspan="3" style="font-size:0;line-height:0;"></td></tr>'.join(
        "<tr>" + gap.join(_chip(_vote(uid, "next", a), t, "49%") for a, t in NEXT[i:i + 2]) + "</tr>" for i in range(0, len(NEXT), 2))
    cell = 'style="padding:14px 14px 14px 18px;border-top:1px solid #26382a;"'
    return (f'<tr><td><table width="100%" cellpadding="0" cellspacing="0" style="background:#0b130c;border:1px solid {G};border-radius:12px;">'
            f'<tr><td style="padding:10px 12px 10px 18px;"><table width="100%" cellpadding="0" cellspacing="0"><tr><td valign="middle" style="{h}">Did you find {WM} useful in 2026?</td>'
            f'{thumb("yes", "thumb_up.gif", "Yes")}{thumb("no", "thumb_down.gif", "Not really")}</tr></table></td></tr>'
            f'<tr><td {cell}><p style="margin:0 0 9px;{h}">How much do we send you?</p><table width="100%" cellpadding="0" cellspacing="0"><tr>{amount}</tr></table></td></tr>'
            f'<tr><td {cell}><p style="margin:0 0 9px;{h}">Which would help you most in 2027?</p><table width="100%" cellpadding="0" cellspacing="0">{rows}</table>'
            f'<p style="margin:10px 0 0;font-size:13px;{F}"><a href="{_e(_vote(uid, "other"))}" style="color:{G};font-weight:700;text-decoration:none;">Something else? Tell us &#8250;</a></p></td></tr></table></td></tr>')


def _week_cards(weekly_html: str) -> str:
    """The card sections exactly as the weekly email draws them."""
    m = re.search(r"<!-- ARTICLES -->(.*?)<!-- FOOTER -->", weekly_html, re.S)
    if not m or "<table" not in m.group(1):
        raise RuntimeError("Could not find this week's cards in the weekly email layout")
    return m.group(1)


def build_html(uid: str, unsubscribe_url: str, weekly_html: str | None = None) -> str:
    week = ""
    if weekly_html:
        week = _title("NEW THIS WEEK", "Your latest updates") + _week_cards(weekly_html)
    top = "".join(_paper(i, *p, G, G) for i, p in enumerate(TOP, 1))
    picks = "".join(_paper(i, *p, GOLD, "#c79a35") for i, p in enumerate(PICKS, 1))
    link = f"color:{G};text-decoration:none;"
    page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"/><meta name="viewport" content="width=device-width,initial-scale=1"/><title>{SUBJECT}</title></head>
<body style="background-color:#060609;margin:0;padding:0;">
<div style="display:none;max-height:0;overflow:hidden;">Three quick taps, the most-read papers of the fall, and our top picks of 2026.</div>
<table width="100%" cellpadding="0" cellspacing="0" style="background-color:#060609;"><tr><td align="center" style="padding:0 16px 50px;">
<table width="600" cellpadding="0" cellspacing="0" style="max-width:600px;width:100%;">
<tr><td><a href="{SITE}/?utm_source=email&amp;utm_medium=newyear"><img src="{IMG}header.gif" width="600" alt="Happy New Year from CarcinoS" style="display:block;width:100%;height:auto;border:0;color:#fff;font-size:26px;"></a></td></tr>
<tr><td align="center" style="padding:20px 10px 26px;"><p style="margin:0 0 10px;font-size:25px;line-height:1.3;color:#fff;{S}">Thank you for your early support!</p><p style="margin:0;font-size:16px;line-height:1.6;color:#c9c9d1;{F}">Three quick taps as we continue to grow.</p></td></tr>
{_survey(uid)}
{week}
{_title("MEMBER FAVORITES", "The 5 most-read papers", "What members opened most this fall")}{top}
{_title("EDITOR'S CHOICE", "Our 5 top picks of 2026", "", GOLD)}{picks}
{_title("COMING IN 2027", "Exciting things ahead")}
<tr><td><table width="100%" cellpadding="0" cellspacing="0" style="background:#0e0e14;border:1.5px solid {G};border-radius:14px;"><tr><td width="96" valign="middle" style="padding:22px 0 22px 22px;"><img src="{SITE}/partners/acro-logo.png" width="76" alt="ACRO" style="display:block;width:76px;height:auto;border:7px solid #fff;border-radius:8px;background:#fff;"></td><td valign="middle" style="padding:22px 22px 22px 20px;"><p style="margin:0 0 8px;font-size:18px;font-weight:700;color:#fff;{F}">The new ACRO RadOnc Weekly, powered by {WM}</p><p style="margin:0 0 14px;font-size:15px;line-height:1.6;color:#c9c9d1;{F}">For ACRO members: two CarcinoS cards in every issue, starting this Thursday.</p><a href="https://acro.org/page/membership" style="font-size:15px;font-weight:700;{link}{F}">About ACRO membership &#8599;</a></td></tr></table></td></tr>
<tr><td style="padding:14px 0 0;"><table width="100%" cellpadding="0" cellspacing="0" style="background:{G};border-radius:14px;"><tr><td align="center" style="padding:28px 20px 26px;"><p style="margin:0 0 6px;font-size:23px;color:#0b130c;{S}">Know someone who'd use {WMD}?</p><p style="margin:0 0 18px;font-size:15px;color:#0b130c;{F}">It's free to join.</p><a href="{SITE}/share/?invite=1" style="display:inline-block;background:#0b130c;color:#fff;font-size:18px;font-weight:700;text-decoration:none;padding:16px 34px;border-radius:12px;{F}">&#128172;&nbsp; Text a colleague</a></td></tr></table></td></tr>
<tr><td align="center" style="padding:32px 10px 0;"><p style="margin:0 0 8px;font-size:20px;color:#fff;{S}">Get involved as we grow in 2027</p><p style="margin:0 0 16px;font-size:15px;line-height:1.6;color:#c9c9d1;{F}">We'd love your help, whether that's reviewing evidence, outreach or new ideas.</p><a href="{SITE}/join/?utm_source=email&amp;utm_medium=newyear" style="display:inline-block;border:1.5px solid {G};font-size:15px;font-weight:700;padding:12px 24px;border-radius:10px;{link}{F}">See how to help &#8599;</a></td></tr>
<tr><td align="center" style="padding:36px 0 0;"><p style="margin:0;font-size:15px;line-height:1.6;color:#c9c9d1;{F}"><strong style="color:#fff;">Jeff Brower, MD, PhD</strong><br>Founder, <strong>{WM}</strong></p></td></tr>
<tr><td align="center" style="padding-top:28px;"><p style="margin:0;padding-top:16px;border-top:1px solid rgba(255,255,255,.12);font-size:11px;line-height:1.8;color:#8d8d97;{F}">You're receiving this because you signed up for CarcinoS.<br><a href="{SITE}/settings/" style="{link}">Manage preferences</a> &nbsp;&middot;&nbsp; <a href="{_e(unsubscribe_url)}" style="{link}">Unsubscribe</a> &nbsp;&middot;&nbsp; <a href="{SITE}/disclaimer/" style="{link}">Medical Disclaimer</a> &nbsp;&middot;&nbsp; carcino-s.com</p></td></tr>
</table></td></tr></table></body></html>"""
    # Gmail cuts off emails over about 102 KB, so drop the layout's indentation.
    return re.sub(r">\s+<", "><", re.sub(r"\n\s+", "\n", page))


def build_text(uid: str, unsubscribe_url: str, weekly_text: str | None = None) -> str:
    out = ["HAPPY NEW YEAR FROM CARCINOS", "", "Thank you for your early support!", "",
           "Three quick questions (one tap each):",
           f"Did you find CarcinoS useful in 2026?\n  Yes: {_vote(uid, 'useful', 'yes')}\n  Not really: {_vote(uid, 'useful', 'no')}",
           f"The other two questions are on the same page.", ""]
    if weekly_text:
        out += ["NEW THIS WEEK", "", weekly_text.strip(), ""]
    for head, items in (("THE 5 MOST-READ PAPERS (what members opened most this fall)", TOP), ("OUR 5 TOP PICKS OF 2026", PICKS)):
        out.append(head)
        for i, (t, m, links) in enumerate(items, 1):
            out.append(f"{i}. {t} ({m})")
            out += [f"   {(x + ': ') if x else ''}{_card_url(c)}" for x, c in links]
        out.append("")
    out += ["COMING IN 2027", "The new ACRO RadOnc Weekly, powered by CarcinoS. For ACRO members: two CarcinoS cards in every issue, starting this Thursday.",
            "https://acro.org/page/membership", "", f"Know someone who'd use CarcinoS? It's free to join: {SITE}/invite/",
            f"Get involved: {SITE}/join/", "", "Jeff Brower, MD, PhD", "Founder, CarcinoS", "", f"Unsubscribe: {unsubscribe_url}"]
    return "\n".join(out)


def _all(sb, table: str, cols: str, build=lambda q: q) -> list:
    """Every row (Supabase returns at most 1,000 at a time)."""
    rows, n = [], 0
    while True:
        got = build(sb.table(table).select(cols)).range(n, n + 999).execute().data or []
        rows += got
        if len(got) < 1000:
            return rows
        n += 1000


def run(cfg: Config, mode: str, test_to: str | None = None) -> dict:
    """mode: 'dry' (send nothing), 'test' (one real email, nothing recorded), 'all'."""
    from supabase import create_client
    if not (cfg.supabase_url and cfg.supabase_service_role_key):
        sys.exit("ERROR: SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY not set.")
    key = os.getenv("RESEND_API_KEY", "")
    if mode != "dry" and not key:
        sys.exit("ERROR: RESEND_API_KEY not set.")
    sender = os.getenv("CARCINOS_FROM_EMAIL", "CarcinoS <digest@carcino-s.com>")
    sb = create_client(cfg.supabase_url, cfg.supabase_service_role_key)

    members = _all(sb, "users", "id, email", lambda q: q.in_("delivery", ["email", "both"]).eq("verified", True).order("id"))
    if test_to:
        members = [m for m in members if m["email"].lower() == test_to.lower()]
        if not members:
            sys.exit(f"ERROR: {test_to} is not a verified CarcinoS member with email turned on.")
    by_email = {m["email"].lower(): m["id"] for m in members}

    # Never twice: anyone already sent this email, or already emailed cards today, is skipped.
    done: set = set()
    if mode != "test":
        try:
            done = {r["user_id"] for r in _all(sb, "campaign_sends", "user_id", lambda q: q.eq("campaign", CAMPAIGN).order("user_id"))}
        except Exception as e:
            sys.exit(f"ERROR: could not read campaign_sends, so nothing was sent. Has the SQL been run? ({e})")
        today = datetime.now(ZoneInfo("America/New_York")).replace(hour=0, minute=0, second=0, microsecond=0)
        since = today.astimezone(timezone.utc).isoformat()
        done |= {r["user_id"] for r in _all(sb, "digest_deliveries", "id, user_id", lambda q: q.gte("delivered_at", since).order("id"))}

    stats = {"members": len(members), "with_cards": 0, "without_cards": 0, "already_sent": 0, "failed": 0}
    handled: set = set()      # members this run has dealt with, so nobody gets a second email
    original = {n: getattr(deliver, n) for n in ("build_email_html", "build_email_text", "send_email", "fetch_for_user")}

    def record(uid: str) -> None:
        if mode != "all":
            return
        for attempt in (1, 2, 3):
            try:
                sb.table("campaign_sends").insert({"campaign": CAMPAIGN, "user_id": uid}).execute()
                return
            except Exception as e:
                if "duplicate" in str(e).lower():
                    return
                if attempt == 3:
                    # Without this record a re-run could email people twice, so stop here.
                    raise SystemExit(f"STOPPED: could not record the send to {uid}: {e}")
                time.sleep(2)

    def send(uid: str, email: str, page: str, text: str, unsub: str, has_cards: bool) -> bool:
        handled.add(uid)
        if uid in done:
            stats["already_sent"] += 1
            print("    Already emailed, skipping")
            return False
        kb = len(page.encode()) / 1024
        print(f"    {'with this week' if has_cards else 'New Year only'} | {kb:.0f} KB{'  (over 100 KB: Gmail may cut off the end)' if kb > 100 else ''}")
        ok = original["send_email"](key, sender, email, ("[TEST] " if mode == "test" else "") + SUBJECT, page,
                                    text_body=text, unsubscribe_url=unsub, dry_run=(mode == "dry"))
        if ok:
            stats["with_cards" if has_cards else "without_cards"] += 1
            record(uid)
        else:
            stats["failed"] += 1
        if mode != "dry":
            time.sleep(0.6)   # stay under Resend's sending limit
        return ok

    def html_hook(alerts, scope, week_label, unsubscribe_url="", **kw):
        weekly = original["build_email_html"](alerts, scope, week_label, unsubscribe_url=unsubscribe_url, **kw)
        return build_html(unsubscribe_url.rsplit("uid=", 1)[-1], unsubscribe_url, weekly)

    def send_hook(_key, _from, to_email, _subject, html_body, text_body="", unsubscribe_url="", dry_run=False):
        uid = by_email.get(to_email.lower())
        if not uid:
            return False
        return send(uid, to_email, html_body, build_text(uid, unsubscribe_url, text_body), unsubscribe_url, True)

    def fetch_hook(config, user_id=None, **kw):
        try:
            return original["fetch_for_user"](config, user_id=user_id, **kw)
        except Exception:
            handled.add(user_id)      # reported as an error; re-run picks them up
            stats["failed"] += 1
            raise

    # The weekly delivery only calls the email step when a key is present; a dry run may not have one.
    os.environ.setdefault("RESEND_API_KEY", "dry-run")
    deliver.build_email_html, deliver.send_email, deliver.fetch_for_user = html_hook, send_hook, fetch_hook
    try:
        # A test uses the weekly "dry run", so it is not recorded and Tuesday is unaffected.
        deliver.run_delivery(cfg, days=7, dry_run=(mode != "all"), user_email=test_to)
    finally:
        for n, f in original.items():
            setattr(deliver, n, f)

    print("\nMembers with no new cards this week:")
    for m in members:
        if m["id"] in handled:
            continue
        print(f"  → {m['email']}")
        unsub = f"{SITE}/unsubscribe?uid={m['id']}"
        send(m["id"], m["email"], build_html(m["id"], unsub), build_text(m["id"], unsub), unsub, False)

    print(f"\nNew Year email finished ({mode}): {stats}")
    return stats


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Send the CarcinoS New Year 2027 email.")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--test-to", metavar="EMAIL")
    g.add_argument("--send-to-everyone", action="store_true")
    a = p.parse_args(argv)
    mode = "all" if a.send_to_everyone else "test" if a.test_to else "dry"
    stats = run(Config.from_env(), mode, a.test_to)
    return 1 if stats["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
