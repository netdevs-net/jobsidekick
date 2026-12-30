import json

import pytest

from jobsidekick import matcher
from jobsidekick.config import Config

RULE = {"levels_small": ["senior", "manager"], "levels_large": ["mid", "unlevelled"], "large_companies": ["Coinbase"], "small_companies": ["Render"]}


def run(monkeypatch, level, size, company="Acme", search=RULE, score=5):
    seen = {}
    monkeypatch.setattr(matcher, "complete", lambda c, r, p, **k: seen.update(p=p) or json.dumps({"score": score, "reasons": "ok", "level": level, "company_size": size}))
    job = {"title": "E", "company": company, "location": "", "salary": "", "description": ""}
    return matcher.score(job, Config(search=search), "cv", {}), seen["p"]


@pytest.mark.parametrize("level,size,company,want", [
    ("senior", "small", "Acme", 5), ("senior", "large", "Acme", 2), ("mid", "large", "Acme", 5),
    ("staff", "small", "Acme", 2), ("senior", "unknown", "Acme", 5),
    ("senior", "small", "coinbase", 2), ("senior", "large", "render", 5)])
def test_level_depends_on_company_size(monkeypatch, level, size, company, want):
    out, _ = run(monkeypatch, level, size, company)
    assert out["score"] == want and ("outside what you want" in out["reasons"]) == (want == 2)


def test_never_raises_a_low_score(monkeypatch):
    assert run(monkeypatch, "senior", "large", score=1)[0]["score"] == 1


def test_off_by_default(monkeypatch):
    out, prompt = run(monkeypatch, "staff", "large", search={})
    assert out["score"] == 5 and "company_size" not in prompt


def test_unknown_level_is_an_error(monkeypatch):
    with pytest.raises(RuntimeError, match="unknown level"):
        run(monkeypatch, "wizard", "large")


def test_size_line_is_yours_to_set(monkeypatch):
    assert "more than about 100 employees" in run(monkeypatch, "mid", "large", search={**RULE, "large_company_size": 100})[1]
