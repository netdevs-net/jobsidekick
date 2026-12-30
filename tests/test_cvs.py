import json

import pytest
from typer.testing import CliRunner

from jobsidekick import cli, db, matcher
from jobsidekick import config as C

JOB = {"id": "a:1", "title": "Engineer", "company": "Acme", "location": "Remote", "salary": "", "description": "Own incident response."}


def reply(**kw):
    return json.dumps({"score": 5, "reasons": "ok", "gaps": [], **kw})


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "ROOT", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "data" / "t.db")
    (tmp_path / "ai.md").write_text("AI CV TEXT")
    (tmp_path / "sre.md").write_text("SRE CV TEXT")
    (tmp_path / "profile").mkdir()
    (tmp_path / "profile" / "profile.yaml").write_text("basics: {full_name: A}")
    (tmp_path / "config.yaml").write_text(
        "cvs:\n- {name: ai, path: ai.md, use_for: models}\n- {name: sre, path: sre.md, use_for: reliability}\n")
    db.add_new([db.Job(source="x", url="u", apply_url="u", **JOB)])
    return tmp_path


def test_one_cv_works_as_before():
    cfg = C.Config()
    assert C.cv_texts(cfg) == {} and cfg.cv_file_for({"cv": "sre"}) == cfg.cv_file == C.ROOT / "profile/cv.pdf"


def test_score_sees_every_cv_and_returns_the_choice(home, monkeypatch):
    seen = {}
    monkeypatch.setattr(matcher, "complete", lambda c, r, p, cache_prefix="", **k: seen.update(prefix=cache_prefix) or reply(cv="SRE"))
    cfg = C.load()
    assert matcher.score(JOB, cfg, C.cv_texts(cfg), {})["cv"] == "sre"
    assert all(x in seen["prefix"] for x in ("AI CV TEXT", "SRE CV TEXT", "Meant for: reliability"))


def test_unknown_choice_is_an_error_not_a_guess(home, monkeypatch):
    monkeypatch.setattr(matcher, "complete", lambda *a, **k: reply(cv="nope"))
    cfg = C.load()
    with pytest.raises(RuntimeError, match="unknown CV"):
        matcher.score(JOB, cfg, C.cv_texts(cfg), {})


def test_long_cv_reaches_the_model_whole(monkeypatch):
    seen = {}
    monkeypatch.setattr(matcher, "complete", lambda c, r, p, cache_prefix="", **k: seen.update(prefix=cache_prefix) or reply())
    matcher.score(JOB, C.Config(), "x" * 9700 + "CERTIFICATIONS", {})
    assert "CERTIFICATIONS" in seen["prefix"]


def test_chosen_cv_is_used_for_the_letter(home, monkeypatch):
    monkeypatch.setattr(matcher, "complete", lambda *a, **k: reply(cv="sre"))
    monkeypatch.setattr("jobsidekick.liveness.check", lambda u: "open")
    used = []
    monkeypatch.setattr(matcher, "cover_letter", lambda job, cfg, cv, profile: used.append(cv) or "letter")
    cli.match(limit=5)
    cli.draft()
    row = dict(db.by_status("ready")[0])
    assert used == ["SRE CV TEXT"] and row["cv"] == "sre"
    assert C.load().cv_file_for(row) == home / "sre.md"


def test_job_scored_earlier_gets_a_cv_at_draft(home, monkeypatch):
    db.update("a:1", status="matched", score=4)
    monkeypatch.setattr(matcher, "complete", lambda *a, **k: '{"cv": "sre"}')
    monkeypatch.setattr("jobsidekick.liveness.check", lambda u: "open")
    monkeypatch.setattr(matcher, "cover_letter", lambda job, cfg, cv, profile: cv)
    cli.draft()
    assert db.by_status("ready")[0]["cover_letter"] == "SRE CV TEXT"


def test_changing_the_cv_discards_the_old_documents(home):
    db.update("a:1", status="ready", cv="ai", cover_letter="old", resume_path="old.pdf")
    assert CliRunner().invoke(cli.app, ["cv", "a:1", "sre"]).exit_code == 0
    row = db.by_status("matched")[0]
    assert (row["cv"], row["cover_letter"], row["resume_path"]) == ("sre", None, None)
    db.update("a:1", status="applied")
    assert CliRunner().invoke(cli.app, ["cv", "a:1", "ai"]).exit_code != 0


def test_duplicate_names_and_word_files_are_refused(home):
    with pytest.raises(ValueError):
        C.Config(cvs=[{"name": "a", "path": "x"}, {"name": "A", "path": "y"}])
    (home / "cv.docx").write_bytes(b"PK")
    with pytest.raises(SystemExit, match="Word"):
        C.cv_text(C.Config(cv_path="cv.docx"))
