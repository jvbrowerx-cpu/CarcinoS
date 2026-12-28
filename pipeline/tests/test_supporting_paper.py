"""An FDA approval card can carry the paper behind it (two links, one card)."""
from types import SimpleNamespace

from carcinos_ingestion.deliver import _card_links, _share_links
from carcinos_ingestion.digest import _flatten_alert

FDA = "https://www.fda.gov/drugs/x"
NEJM = "https://pubmed.ncbi.nlm.nih.gov/43183165/"


def _row(url=FDA, journal="FDA", paper=None):
    s = {"sources": [{"url": url, "journal": journal}], "carcinos_one_liner": "x"}
    if paper is not None:
        s["supporting_paper"] = paper
    return {"id": "1", "tier": "A", "title": "T", "summary_json": s}


def test_ordinary_card_unchanged():
    a = _flatten_alert(_row(url=NEJM, journal="NEJM"))
    assert a.supporting_paper is None
    assert _card_links(a) == [("Read paper", NEJM)]


def test_fda_card_with_paper_has_both_links():
    a = _flatten_alert(_row(paper={"url": NEJM, "journal": "NEJM"}))
    assert _card_links(a) == [("FDA approval", FDA), ("Read paper (NEJM)", NEJM)]
    assert "43183165" in _share_links(a)[0]


def test_bad_or_missing_links():
    assert _flatten_alert(_row(paper={"url": "javascript:alert(1)"})).supporting_paper is None
    assert _card_links(_flatten_alert(_row(url="", paper={"url": NEJM}))) == [("Read paper", NEJM)]
    assert _card_links(SimpleNamespace(source_url="")) == []
