"""Boxed-warning check in the care-team section (code only, no model)."""
import importlib.util
import os
import sys
import types

_PIPELINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PIPELINE not in sys.path:
    sys.path.insert(0, _PIPELINE)

_CT = os.path.join(_PIPELINE, "carcinos_ingestion", "care_team")
pkg = types.ModuleType("carcinos_ingestion.care_team")
pkg.__path__ = [_CT]
sys.modules["carcinos_ingestion.care_team"] = pkg


def _load(name):
    full = f"carcinos_ingestion.care_team.{name}"
    spec = importlib.util.spec_from_file_location(full, os.path.join(_CT, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[full] = mod
    spec.loader.exec_module(mod)
    return mod


for _m in ("fields", "text", "style", "sources", "labels"):
    _load(_m)
wf = _load("write_free")
DrugLabel = sys.modules["carcinos_ingestion.care_team.labels"].DrugLabel

BOXED = DrugLabel(drug="trastuzumab deruxtecan", set_id="x", brand="Enhertu", sections={
    "boxed_warning": "WARNING: INTERSTITIAL LUNG DISEASE and EMBRYO-FETAL TOXICITY. Interstitial lung disease (ILD) "
                     "and pneumonitis, including fatal cases, have been reported.",
    "warnings_and_cautions": "Neutropenia: severe neutropenia, including febrile neutropenia, can occur. "
                             "Left ventricular dysfunction.",
    "dosage_and_administration": "The recommended dosage is 5.4 mg/kg given as an intravenous infusion once every 3 weeks.",
    "patient_counseling": "Advise patients to contact their healthcare provider immediately for new or worsening "
                          "cough, shortness of breath or fever. Advise females to use effective contraception during "
                          "treatment and for 7 months after the last dose.",
})
NOBOX = DrugLabel(drug="sacituzumab", set_id="y", brand="Trodelvy", sections={
    "warnings_and_cautions": "Severe diarrhea may occur. Neutropenia."})

SRC = [{"name": "FDA label", "url": None}]


def _row(field, text, **kw):
    return {"field": field, "text": text, "label_drug": kw.pop("drug", "trastuzumab deruxtecan"), "sources": SRC, **kw}


def test_side_effect_wrongly_called_boxed_is_corrected():
    text, notes = wf.apply_boxed(
        "Boxed warning: ILD/pneumonitis; neutropenia; blood counts before each cycle",
        [{"condition": "ILD/pneumonitis", "drug": "trastuzumab deruxtecan",
          "quote": "Interstitial lung disease (ILD) and pneumonitis, including fatal cases"},
         {"condition": "neutropenia", "drug": "trastuzumab deruxtecan",
          "quote": "severe neutropenia, including febrile neutropenia, can occur"}],
        [BOXED])
    assert text == "Boxed warning: ILD/pneumonitis; neutropenia; blood counts before each cycle"
    assert any("neutropenia" in n and "not confirmed" in n for n in notes)


def test_no_boxed_warning_label_never_says_boxed():
    text, notes = wf.apply_boxed("Black box warning: severe diarrhea; blood counts weekly",
                                 [{"condition": "severe diarrhea", "drug": "sacituzumab", "quote": "Severe diarrhea may occur"}],
                                 [NOBOX])
    assert "box" not in text.lower()
    assert text == "severe diarrhea; blood counts weekly"
    assert any("no boxed warning" in n for n in notes)


def test_confirmed_boxed_goes_first():
    text, _ = wf.apply_boxed("Neutropenia; embryo-fetal toxicity; blood counts before each cycle",
                             [{"condition": "embryo-fetal toxicity", "drug": "trastuzumab deruxtecan",
                               "quote": "INTERSTITIAL LUNG DISEASE and EMBRYO-FETAL TOXICITY"}], [BOXED])
    assert text == "Boxed warning: embryo-fetal toxicity; Neutropenia; blood counts before each cycle"


def test_other_rows_cannot_claim_boxed():
    out = wf.validate_free({"rows": [_row("toxicity", "Neutropenia 40% (boxed warning)")]}, "Neutropenia 40%", [BOXED])
    assert out["rows"][0]["passed"] is False


def test_label_prompt_says_when_no_boxed_warning():
    assert "NO boxed warning" in NOBOX.prompt_block()
    assert "NO boxed warning" not in BOXED.prompt_block()


def test_label_dose_allowed_trial_dose_removed():
    ok = wf.validate_free({"rows": [_row("administration", "5.4 mg/kg IV infusion every 3 weeks until progression")]},
                          "", [BOXED])
    assert ok["rows"][0]["passed"] is True
    bad = wf.validate_free({"rows": [_row("administration", "6.4 mg/kg IV infusion every 3 weeks")]}, "", [BOXED])
    assert bad["rows"][0]["passed"] is False
    assert any("not found in the FDA label" in i for i in bad["rows"][0]["issues"])


def test_doses_still_blocked_in_other_rows():
    out = wf.validate_free({"rows": [_row("toxicity", "Neutropenia 40% at 5.4 mg/kg")]}, "Neutropenia 40% 5.4", [BOXED])
    assert out["rows"][0]["passed"] is False


def test_counseling_is_label_only_and_attributed():
    out = wf.validate_free({"rows": [_row("counseling",
        "Report new or worsening cough, shortness of breath or fever; use effective contraception for 7 months after the last dose")]},
        "", [BOXED])
    r = out["rows"][0]
    assert r["passed"] is True
    assert out["display_rows"][0]["text"].startswith("FDA label advises patients to: report new")
    assert out["display_rows"][0]["label"] == "Patient counseling"
    bad = wf.validate_free({"rows": [_row("counseling", "Report fever; contraception for 6 months", drug="sacituzumab")]},
                           "", [NOBOX])
    assert bad["rows"][0]["passed"] is False


def test_four_categories_max_and_old_types_refused():
    rows = [_row("administration", "IV infusion every 3 weeks"), _row("toxicity", "Nausea 70%"),
            _row("precautions", "Blood counts before each cycle"), _row("counseling", "Report fever"),
            _row("schedule", "IV every 3 weeks")]
    out = wf.validate_free({"rows": rows}, "70", [BOXED])
    assert len(out["rows"]) == 4
    assert [r["field"] for r in out["display_rows"]] == ["administration", "toxicity", "precautions", "counseling"]
    old = wf.validate_free({"rows": [_row("schedule", "IV every 3 weeks")]}, "", [BOXED])
    assert old["rows"][0]["passed"] is False
