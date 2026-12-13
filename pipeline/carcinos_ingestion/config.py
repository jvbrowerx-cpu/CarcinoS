"""
Runtime configuration. Reads from environment variables (.env file
recommended for local dev).
"""

from __future__ import annotations
import os
from dataclasses import dataclass

# ── Approved OpenAI models ────────────────────────────────────────────────────
# Defaults and the approved list live in models.py (GPT-4o / GPT-4o-mini shut
# down Jan 14, 2027; replaced by gpt-6-luna). Any model not on the list raises
# a ValueError at startup — preventing accidental cost explosions.
from . import models as _models
APPROVED_TRIAGE_MODELS = set(_models.APPROVED)
APPROVED_DEEP_REVIEW_MODELS = set(_models.APPROVED)


@dataclass(frozen=True)
class Config:
    # NCBI / PubMed
    ncbi_email: str
    ncbi_api_key: str | None

    # OpenAI
    openai_api_key: str | None
    triage_model: str
    deep_review_model: str

    # Supabase
    supabase_url: str | None
    supabase_service_role_key: str | None

    # Pipeline knobs
    max_pmids_per_query: int
    keep_threshold: int
    high_priority_floor: int

    # QS-none (uncertain oncology item) routing thresholds
    #
    # Items that fail Gate 2 (no qualifying signal) go through a three-stage path:
    #
    #   Stage 1 — Relevance gate (deterministic, free):
    #     deterministic_relevance_score < qs_none_min_relevance → HARD REJECT
    #     No LLM call made. Low-relevance junk never reaches mini-triage.
    #
    #   Stage 2 — Pass 1 mini-triage (LLM, triage model):
    #     Pass 1 score >= qs_none_promote_threshold → PROMOTE to Pass 2
    #     Pass 1 score >= qs_none_quarantine_threshold (but < promote) → QUARANTINE_REVIEW
    #     Pass 1 score < qs_none_quarantine_threshold or keep=False → REJECT
    #
    #   Stage 3 — Pass 2 (only promoted items, triage model):
    #     Normal deep review; tiers as A/B/C/NOISE.
    qs_none_min_relevance: int       # deterministic floor before any LLM (default 40)
    qs_none_quarantine_threshold: int  # Pass 1 score floor for quarantine (default 45)
    qs_none_promote_threshold: int     # Pass 1 score floor for Pass 2 promotion (default 65)

    # Lane 6 — hybrid news monitoring
    #
    # include_news_lane: enables both primary (journal early-access / society)
    #   and secondary (trade press trial-name discovery) feed monitoring.
    # news_enrich_abstracts: follow article URLs to extract body text as the
    #   abstract for primary feed records. Adds ~1 HTTP request per record.
    #   Disable for dry runs or when rate-limiting is a concern.
    include_news_lane: bool
    news_enrich_abstracts: bool

    # Card writer: a stronger model rewrites the reader-facing text of A/B/C
    # cards only (after the tier is set). "off" skips the step.
    card_writer_model: str = _models.CARD_WRITER_DEFAULT

    @staticmethod
    def from_env() -> "Config":
        triage_model = (os.getenv("CARCINOS_TRIAGE_MODEL") or "").strip() or _models.TRIAGE_DEFAULT
        deep_review_model = (os.getenv("CARCINOS_DEEP_REVIEW_MODEL") or "").strip() or _models.DEEP_REVIEW_DEFAULT

        if triage_model not in APPROVED_TRIAGE_MODELS:
            raise ValueError(
                f"CARCINOS_TRIAGE_MODEL='{triage_model}' is not approved. "
                f"Allowed: {APPROVED_TRIAGE_MODELS}"
            )
        if deep_review_model not in APPROVED_DEEP_REVIEW_MODELS:
            raise ValueError(
                f"CARCINOS_DEEP_REVIEW_MODEL='{deep_review_model}' is not approved. "
                f"Allowed: {APPROVED_DEEP_REVIEW_MODELS}"
            )

        return Config(
            ncbi_email=os.getenv("CARCINOS_NCBI_EMAIL", ""),
            ncbi_api_key=os.getenv("CARCINOS_NCBI_API_KEY"),
            openai_api_key=os.getenv("OPENAI_API_KEY"),
            triage_model=triage_model,
            deep_review_model=deep_review_model,
            supabase_url=os.getenv("SUPABASE_URL"),
            supabase_service_role_key=os.getenv("SUPABASE_SERVICE_ROLE_KEY"),
            max_pmids_per_query=int(os.getenv("CARCINOS_MAX_PMIDS", "75")),
            keep_threshold=int(os.getenv("CARCINOS_KEEP_THRESHOLD", "45")),
            high_priority_floor=int(os.getenv("CARCINOS_HIGH_PRIORITY_FLOOR", "25")),
            qs_none_min_relevance=int(os.getenv("CARCINOS_QS_NONE_MIN_RELEVANCE", "40")),
            qs_none_quarantine_threshold=int(os.getenv("CARCINOS_QS_NONE_QUARANTINE_THRESHOLD", "45")),
            qs_none_promote_threshold=int(os.getenv("CARCINOS_QS_NONE_PROMOTE_THRESHOLD", "65")),
            include_news_lane=os.getenv("CARCINOS_INCLUDE_NEWS_LANE", "true").lower() not in ("false", "0", "no"),
            news_enrich_abstracts=os.getenv("CARCINOS_NEWS_ENRICH_ABSTRACTS", "true").lower() not in ("false", "0", "no"),
            card_writer_model=_models.card_writer_model(),
        )
