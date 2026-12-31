"""
Share pictures for every published card ("share card backfill").

The weekly delivery makes a share picture (share_card.py) only for cards that
were emailed to someone. Cards shared from the website can be any published
card, including Incremental/Horizon cards nobody received by email and older
archive cards. This script makes the picture for every published card that
does not have one yet, so a link texted from the website shows the paper's
own CarcinoS picture instead of the generic one.

    python -m carcinos_ingestion.share_backfill            # all published cards
    python -m carcinos_ingestion.share_backfill --days 30  # only cards published in the last 30 days
    python -m carcinos_ingestion.share_backfill --dry-run  # list what would be made

Only adds pictures; never changes a card, never sends anything, never raises
on a single bad card. Existing pictures are left alone, except the few that once
showed an internal tag such as "WEB_SEARCH" (see _had_wrong_label).
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone

from .config import Config
from .digest import SITE_LABEL, meeting_name
from .share_card import BUCKET, _plain, render_share_card


def _existing(sb) -> set[str]:
    """Names (alert ids) of pictures already in the bucket."""
    have: set[str] = set()
    offset = 0
    while True:
        try:
            page = sb.storage.from_(BUCKET).list("", {"limit": 1000, "offset": offset})
        except Exception as e:
            print(f"[WARN] could not list {BUCKET}: {e}", file=sys.stderr)
            break
        if not page:
            break
        for f in page:
            name = (f.get("name") or "") if isinstance(f, dict) else ""
            if name.endswith(".png"):
                have.add(name[:-4])
        if len(page) < 1000:
            break
        offset += 1000
    return have


def _had_wrong_label(r: dict) -> bool:
    """Cards the pipeline tagged "WEB_SEARCH" etc. once got that tag drawn on their
    picture as if it were a meeting. Draw those again, without it."""
    s = r.get("summary_json")
    return isinstance(s, dict) and bool(s.get("conference_source")) and not meeting_name(s)


def run(days: int | None = None, dry_run: bool = False) -> int:
    cfg = Config.from_env()
    if not (cfg.supabase_url and cfg.supabase_service_role_key):
        print("ERROR: SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY not set.", file=sys.stderr)
        return 2
    from supabase import create_client
    sb = create_client(cfg.supabase_url, cfg.supabase_service_role_key)

    rows: list[dict] = []
    start = 0
    while True:
        q = (sb.table("alerts").select("id,title,tier,summary_json,published_at")
             .in_("status", ["PUBLISHED", "CORRECTED"])
             .order("published_at", desc=True))
        if days:
            since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
            q = q.gte("published_at", since)
        batch = q.range(start, start + 999).execute().data or []
        rows.extend(batch)
        if len(batch) < 1000:
            break
        start += 1000

    have = _existing(sb)
    todo = [r for r in rows if str(r.get("id")) not in have or _had_wrong_label(r)]
    print(f"Published cards: {len(rows)} · picture already fine: {len(rows) - len(todo)} · to make: {len(todo)}")

    made = failed = 0
    for r in todo:
        aid = str(r.get("id") or "")
        s = r.get("summary_json") or {}
        if not isinstance(s, dict):
            s = {}
        try:
            png = render_share_card(
                _plain(r.get("title") or ""),
                r.get("tier") or "A",
                SITE_LABEL.get(s.get("disease_site_code") or "", ""),
                meeting_name(s),
            )
            if dry_run:
                print(f"  would make {aid}")
                continue
            sb.storage.from_(BUCKET).upload(
                f"{aid}.png", png,
                {"content-type": "image/png", "upsert": "true", "cache-control": "86400"},
            )
            made += 1
        except Exception as e:  # one bad card never stops the rest
            failed += 1
            print(f"  [WARN] {aid}: {e}", file=sys.stderr)
    print(f"Made {made} picture(s); {failed} failed.")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=int, default=None, help="only cards published in the last N days")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    return run(days=a.days, dry_run=a.dry_run)


if __name__ == "__main__":
    sys.exit(main())
