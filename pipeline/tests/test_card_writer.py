"""Tests for the model swap (models.py) and the card writer (triage/card_writer.py).
OpenAI is never called: a fake client returns canned JSON."""
import importlib.util
import os
import sys
import types

import pytest

_PIPELINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PIPELINE not in sys.path:
    sys.path.insert(0, _PIPELINE)

from carcinos_ingestion import models  # noqa: E402


def _load(modname, relpath):
    # conftest.py stubs the triage package, so load the real file directly.
    spec = importlib.util.spec_from_file_location(modname, os.path.join(_PIPELINE, relpath))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[modname] = mod
    spec.loader.exec_module(mod)
    return mod


cw = _load("carcinos_ingestion.triage.card_writer", "carcinos_ingestion/triage/card_writer.py")


# ── models.py ───────────────────────────────────────────────────────────────
def test_defaults_are_not_retiring_models(monkeypatch):
    for v in ("CARCINOS_TRIAGE_MODEL", "CARCINOS_DEEP_REVIEW_MODEL",
              "CARCINOS_CARD_WRITER_MODEL", "CARCINOS_SEARCH_MODEL"):
        monkeypatch.delenv(v, raising=False)
    assert models.triage_model() == "gpt-6-luna"
    assert models.deep_review_model() == "gpt-6-luna"
    assert models.card_writer_model() == "gpt-6.1-sol"
    assert "search-preview" not in models.search_model()


def test_unapproved_model_rejected(monkeypatch):
    monkeypatch.setenv("CARCINOS_DEEP_REVIEW_MODEL", "gpt-9-ultra")
    with pytest.raises(ValueError):
        models.deep_review_model()


def test_card_writer_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("CARCINOS_CARD_WRITER_MODEL", "off")
    assert models.card_writer_model() == "off"


def test_cost_usd():
    u = {"prompt_tokens": 1_000_000, "completion_tokens": 1_000_000}
    assert models.cost_usd(u, "gpt-6-luna") == pytest.approx(0.60)
    assert models.cost_usd(u, "gpt-6.1-sol") == pytest.approx(12.0)


def test_config_from_env_uses_new_defaults(monkeypatch):
    Config = _load("carcinos_ingestion._config_real", "carcinos_ingestion/config.py").Config
    for v in ("CARCINOS_TRIAGE_MODEL", "CARCINOS_DEEP_REVIEW_MODEL", "CARCINOS_CARD_WRITER_MODEL"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("NCBI_EMAIL", "x@y.z")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("SUPABASE_URL", "https://x.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "k")
    c = Config.from_env()
    assert c.triage_model == "gpt-6-luna"
    assert c.deep_review_model == "gpt-6-luna"
    assert c.card_writer_model == "gpt-6.1-sol"


def test_web_search_text_falls_back_and_never_raises():
    calls = []

    class Resp:
        def __init__(self, t): self.output_text = t

    class R:
        def create(self, model, tools, input):
            calls.append((model, tools[0]["type"]))
            if model == "bad":
                raise RuntimeError("model gone")
            return Resp("hello")

    client = types.SimpleNamespace(responses=R())
    assert models.web_search_text(client, "bad", "q", fallback_model="gpt-6-luna") == "hello"
    assert ("gpt-6-luna", "web_search") in calls

    class Dead:
        def create(self, **k): raise RuntimeError("down")
    assert models.web_search_text(types.SimpleNamespace(responses=Dead()), "x", "q") == ""


# ── filler ──────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("txt", ["Not applicable", "not_reported", "N/A", "None reported.",
                                 "Toxicity data not reported", "No data available", "  -  "])
def test_filler_blanked(txt):
    assert cw.clean_filler(txt) == ""


def test_real_text_kept():
    assert cw.clean_filler("Grade ≥3 AEs 12% vs 9%") == "Grade ≥3 AEs 12% vs 9%"


# ── number check ────────────────────────────────────────────────────────────
SRC = ("KEYNOTE-522 randomized 1,174 patients. Event-free survival at 60 months was 81.2% vs 72.2% "
       "(HR 0.65; 95% CI, 0.51-0.83). Grade 3 or higher treatment-related AEs occurred in 77.1% vs 73.3%.")


def test_numbers_in_source_pass():
    assert cw.unsupported_numbers("EFS 81.2% vs 72.2% (HR 0.65, 95% CI 0.51-0.83), n=1174", SRC) == []


def test_trial_name_numbers_ignored():
    assert cw.unsupported_numbers("In KEYNOTE-522, EFS was 81.2%", SRC) == []


def test_invented_number_caught():
    assert cw.unsupported_numbers("OS 89.5% vs 86.6%", SRC) == ["86.6", "89.5"]


# ── rewrite_card ────────────────────────────────────────────────────────────
class FakeClient:
    def __init__(self, out): self.out = out; self.calls = 0
    def structured(self, model, system, user, schema, temperature=0.0):
        self.calls += 1
        assert "SOURCE" in user and "not applicable" in system.lower()
        return types.SimpleNamespace(parsed=self.out, usage={"prompt_tokens": 3000, "completion_tokens": 800})


def _parsed():
    return {
        "trial_name": "KEYNOTE-522",
        "population": "Early TNBC",
        "regimen_description": "Pembrolizumab + chemo",
        "key_results": {"effect_size": "EFS improved", "p_value_or_ci": "not_reported",
                        "absolute_difference": "Not applicable", "toxicity_qol_signal": "Not applicable"},
        "carcinos_one_liner": "Important study.",
        "evidence_quotes": ["q"],
    }


def _cand():
    return types.SimpleNamespace(pmid="1", title="Pembrolizumab in early TNBC", abstract=SRC,
                                 journal="NEJM", publication_date="2026", pmc_id=None)


def test_rewrite_replaces_supported_fields_and_keeps_draft_for_invented_numbers():
    out = {
        "population": "Stage II-III triple-negative breast cancer",
        "regimen_description": "Phase 3, randomized; 1,174 patients",
        "effect_size": "60-month EFS 81.2% vs 72.2% (HR 0.65; 95% CI 0.51-0.83)",
        "p_value_or_ci": "OS 89.5% vs 86.6%",          # not in source → keep draft
        "absolute_difference": "",
        "toxicity_qol_signal": "Grade ≥3 treatment-related AEs 77.1% vs 73.3%",
        "carcinos_one_liner": "Supports <b>neoadjuvant</b> pembrolizumab as the standard for this group.",
    }
    new, meta, cost = cw.rewrite_card(FakeClient(out), _cand(), _parsed(), "gpt-6.1-sol")
    kr = new["key_results"]
    assert kr["effect_size"].startswith("60-month EFS 81.2%")
    assert kr["toxicity_qol_signal"].startswith("Grade ≥3")
    assert kr["p_value_or_ci"] == ""                     # draft was filler → blank, invented OS rejected
    assert kr["absolute_difference"] == ""
    assert "<" not in new["carcinos_one_liner"] and "neoadjuvant" in new["carcinos_one_liner"]
    assert "p_value_or_ci" in meta["kept_draft"]
    assert new["evidence_quotes"] == ["q"] and new["trial_name"] == "KEYNOTE-522"
    assert cost > 0


def test_improve_alerts_never_raises_and_skips_guidelines():
    class Boom:
        def structured(self, **k): raise RuntimeError("api down")
    trial = types.SimpleNamespace(candidate=_cand(), pass2=types.SimpleNamespace(parsed=_parsed()))
    guideline = types.SimpleNamespace(candidate=_cand(), pass2=types.SimpleNamespace(parsed={"guideline_body": "NCCN"}))
    cost = cw.improve_alerts(Boom(), [trial, guideline], "gpt-6.1-sol", workers=1)
    assert cost == 0.0
    assert trial.pass2.parsed["key_results"]["toxicity_qol_signal"] == ""   # filler still removed
    assert "error" in trial.pass2.parsed["_card_writer"]
    assert "_card_writer" not in guideline.pass2.parsed


def test_writer_off_only_cleans_filler():
    a = types.SimpleNamespace(candidate=_cand(), pass2=types.SimpleNamespace(parsed=_parsed()))
    client = FakeClient({})
    assert cw.improve_alerts(client, [a], "off") == 0.0
    assert client.calls == 0
    assert a.pass2.parsed["key_results"]["absolute_difference"] == ""
    assert a.pass2.parsed["key_results"]["effect_size"] == "EFS improved"


def test_less_than_kept_in_escaped_fields_but_not_in_so_what():
    assert cw._safe("PFS HR 0.61; P<0.001", "effect_size") == "PFS HR 0.61; P<0.001"
    assert "<" not in cw._safe("Benefit at P<0.001 <b>clear</b>", "carcinos_one_liner")
