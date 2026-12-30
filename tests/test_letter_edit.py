import threading

import httpx
import pytest

from jobsidekick import config, dashboard, db, matcher


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "data" / "t.db")
    db.add_new([db.Job("a:1", "a", "Eng", "Acme", "Remote", "https://e.com", "https://e.com", "d")])
    db.update("a:1", cover_letter="Dear team", status="ready")
    srv = dashboard.serve(0, open_browser=False)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}/api/job/"
    yield lambda body, jid="a%3A1", hdr={"X-Sidekick": "1"}, do="letter": httpx.post(f"{base}{jid}/{do}", json=body, headers=hdr)
    srv.shutdown()
    srv.server_close()


def job():
    return dict(db.conn().execute("SELECT * FROM jobs WHERE id='a:1'").fetchone())


def test_save_keeps_the_edit_and_the_status(api):
    r = api({"text": "Dear Acme,\r\n\r\nHello <b>\n", "was": "Dear team"})
    assert r.json() == {"ok": True, "text": "Dear Acme,\n\nHello <b>"}
    assert job()["cover_letter"] == "Dear Acme,\n\nHello <b>" and job()["status"] == "ready"


@pytest.mark.parametrize("body,code", [
    ({"text": "  ", "was": "Dear team"}, 400),
    ({"text": "x" * 20_001, "was": "Dear team"}, 400),
    ({"text": "Mine", "was": "an older version"}, 409),
    ({"text": "Mine"}, 409),
])
def test_refused_saves_change_nothing(api, body, code):
    r = api(body)
    assert r.status_code == code and r.json()["error"]
    assert job()["cover_letter"] == "Dear team"


def test_unknown_job_and_other_sites(api):
    assert api({"text": "Mine", "was": "Dear team"}, jid="nope").status_code == 404
    assert api({"text": "Mine", "was": "Dear team"}, hdr={}).status_code == 403
    assert job()["cover_letter"] == "Dear team"


def test_writing_the_first_letter_makes_a_matched_job_ready(api):
    db.update("a:1", cover_letter=None, status="matched")
    assert api({"text": "Mine", "was": ""}).status_code == 200
    assert job()["cover_letter"] == "Mine" and job()["status"] == "ready"


@pytest.fixture
def ai(monkeypatch):
    seen = {"reply": "Dear Acme\n---\nOK"}
    monkeypatch.setattr(config, "load", lambda: config.Config())
    monkeypatch.setattr(config, "load_profile", lambda cfg: {"basics": {"full_name": "Me"}})
    monkeypatch.setattr(config, "cv_text", lambda cfg, job=None: "MY CV")
    monkeypatch.setattr(matcher, "complete", lambda c, role, prompt, **k: seen.update(prompt=prompt) or seen["reply"])
    return seen


def test_comment_returns_a_suggestion_without_saving(api, ai):
    r = api({"text": "My unsaved text", "feedback": "Shorter please"}, do="revise")
    assert r.json() == {"ok": True, "text": "Dear Acme", "note": ""}
    assert all(x in ai["prompt"] for x in ("My unsaved text", "Shorter please", "MY CV"))
    assert job()["cover_letter"] == "Dear team"


def test_note_and_failures_reach_the_page(api, ai):
    ai["reply"] = "Dear Acme\n---\nI left out Rust at Google: your CV does not show it."
    assert "left out Rust" in api({"text": "x", "feedback": "y"}, do="revise").json()["note"]
    for bad in ("\n---\nOK", "Dear Acme, I was cut o"):
        ai["reply"] = bad
        r = api({"text": "x", "feedback": "y"}, do="revise")
        assert r.status_code == 502 and "incomplete" in r.json()["error"]
    assert api({"text": "x", "feedback": " "}, do="revise").status_code == 400
    assert api({"text": "x", "feedback": "y"}, do="revise", hdr={}).status_code == 403


def test_version_changes_with_the_page_files(api, tmp_path, monkeypatch):
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "app.js").write_text("1")
    monkeypatch.setattr(dashboard, "UI", ui)
    srv = dashboard.serve(0, open_browser=False)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    get = lambda: httpx.get(f"http://127.0.0.1:{srv.server_port}/api/version").json()["v"]
    before = get()
    assert before == get()
    (ui / "app.js").write_text("2")
    assert get() != before
    srv.shutdown()
    srv.server_close()
