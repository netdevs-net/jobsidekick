import threading

import httpx
import pytest

from jobsidekick import dashboard, db


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "data" / "t.db")
    db.add_new([db.Job("a:1", "a", "Eng", "Acme", "Remote", "https://e.com", "https://e.com", "d")])
    db.update("a:1", cover_letter="Dear team", status="ready")
    srv = dashboard.serve(0, open_browser=False)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}/api/job/"
    yield lambda body, jid="a%3A1", hdr={"X-Sidekick": "1"}: httpx.post(f"{base}{jid}/letter", json=body, headers=hdr)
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
