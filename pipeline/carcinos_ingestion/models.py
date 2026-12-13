"""
OpenAI models used by the pipeline, in one place.

GPT-4o and GPT-4o-mini shut down in the OpenAI API on January 14, 2027
(OpenAI's recommended replacement: gpt-6-luna). The *-search-preview models the
FDA and news lanes used were shut down on July 23, 2026, which is why the FDA
LLM lane had been failing every week.

Defaults (each can be overridden with an environment variable / GitHub secret):

  CARCINOS_TRIAGE_MODEL        gpt-6-luna    context brief, mini-triage, news/web lanes
  CARCINOS_DEEP_REVIEW_MODEL   gpt-6-luna    Pass 2 screening of every gated paper (~190/wk)
  CARCINOS_CARD_WRITER_MODEL   gpt-6.1-sol   rewrites the card text of A/B/C cards only (~20/wk);
                                             set to "off" to skip the rewrite step
  CARCINOS_SEARCH_MODEL        gpt-6-luna    LLM web search (FDA lane, news lane, lane 5)

Only models listed in APPROVED may be used, so a typo can never select an
expensive model by accident. The old GPT-4o models stay approved until they
shut down so a one-line rollback is possible.
"""

from __future__ import annotations
import logging
import os

log = logging.getLogger("carcinos.models")

TRIAGE_DEFAULT = "gpt-6-luna"
DEEP_REVIEW_DEFAULT = "gpt-6-luna"
CARD_WRITER_DEFAULT = "gpt-6.1-sol"
SEARCH_DEFAULT = "gpt-6-luna"

# Standard list prices, USD per 1M tokens (input, output), prompts under 272K.
# Used for cost telemetry in pipeline_runs only — never for billing.
PRICES: dict[str, tuple[float, float]] = {
    "gpt-6-luna": (0.10, 0.50),
    "gpt-6.1-terra": (1.00, 5.00),
    "gpt-6-sol": (2.00, 10.00),
    "gpt-6.1-sol": (2.00, 10.00),
    "gpt-6-astra": (10.00, 50.00),
    # legacy (until shutdown on Jan 14, 2027)
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
}

APPROVED = set(PRICES)


def _pick(env_name: str, default: str, allow_off: bool = False) -> str:
    val = (os.getenv(env_name) or "").strip() or default
    if allow_off and val.lower() in ("off", "none", "disabled", "0"):
        return "off"
    if val not in APPROVED:
        raise ValueError(
            f"{env_name}='{val}' is not an approved model. Allowed: {sorted(APPROVED)}"
        )
    return val


def triage_model() -> str:
    return _pick("CARCINOS_TRIAGE_MODEL", TRIAGE_DEFAULT)


def deep_review_model() -> str:
    return _pick("CARCINOS_DEEP_REVIEW_MODEL", DEEP_REVIEW_DEFAULT)


def card_writer_model() -> str:
    return _pick("CARCINOS_CARD_WRITER_MODEL", CARD_WRITER_DEFAULT, allow_off=True)


def search_model() -> str:
    return _pick("CARCINOS_SEARCH_MODEL", SEARCH_DEFAULT)


def cost_usd(usage: dict, model: str) -> float:
    """Token cost estimate. Unknown models are priced like Sol (conservative)."""
    m = (model or "").lower()
    price = None
    for name in sorted(PRICES, key=len, reverse=True):   # longest match first
        if m.startswith(name):
            price = PRICES[name]
            break
    if price is None:
        price = PRICES["gpt-6.1-sol"]
    pt = usage.get("prompt_tokens", 0) or usage.get("input_tokens", 0) or 0
    ct = usage.get("completion_tokens", 0) or usage.get("output_tokens", 0) or 0
    return (pt / 1e6) * price[0] + (ct / 1e6) * price[1]


# Newer models take the "web_search" tool; older ones only "web_search_preview".
_SEARCH_TOOL_TYPES = ("web_search", "web_search_preview")


def web_search_text(client, model: str, input, fallback_model: str | None = None,
                    label: str = "web search") -> str:
    """
    Run one Responses API call with web search and return its text ("" on failure).

    Tries the "web_search" tool, then "web_search_preview", on `model`, then on
    `fallback_model` if given. Never raises — callers treat "" as "nothing found".
    """
    models = [model] + ([fallback_model] if fallback_model and fallback_model != model else [])
    last_err = None
    for m in models:
        for tool in _SEARCH_TOOL_TYPES:
            try:
                resp = client.responses.create(model=m, tools=[{"type": tool}], input=input)
                return getattr(resp, "output_text", "") or ""
            except Exception as e:   # try the next tool type / model
                last_err = e
    log.error("%s failed on %s: %s", label, ", ".join(models), last_err)
    return ""
