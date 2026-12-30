import threading

import httpx
import pytest

from jobsidekick import dashboard, db, references

ANN = {"name": "Ann Example", "company": "CTO, Acme", "relationship": "My manager", "email": "ann@example.com", "phone": "555-0100", "message": "Hi Ann", "notes": "secret note"}


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "data" / "t.db")
    srv = dashboard.serve(0, open_browser=False)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}/api/references"
    yield lambda body=None, path="", hdr={"X-Sidekick": "1"}: httpx.get(base) if body is None else httpx.post(base + path, json=body, headers=hdr)
    srv.shutdown()
    srv.server_close()


def test_add_edit_and_delete(api):
    p = api(ANN).json()["person"]
    assert p["status"] == "not_asked" and p["kind"] == "professional"
    r = api({**p, "status": "asked", "message": "Hi\r\nAnn"})
    assert r.status_code == 200 and r.json()["person"]["message"] == "Hi\nAnn"
    assert [x["status"] for x in api().json()["people"]] == ["asked"]
    assert api({}, f"/{p['id']}/delete").status_code == 200 and api().json()["people"] == []
    assert api({}, f"/{p['id']}/delete").status_code == 404 and api(p).status_code == 404


@pytest.mark.parametrize("bad", [{"name": " "}, {"kind": "x"}, {"status": "x"}, {"message": "x" * 5_001}])
def test_bad_input_is_refused(api, bad):
    r = api({**ANN, **bad})
    assert r.status_code == 400 and r.json()["error"] and api().json()["people"] == []


def test_an_older_copy_does_not_overwrite_a_newer_one(api):
    p = api(ANN).json()["person"]
    assert api({**p, "phone": "1"}).status_code == 200
    assert api({**p, "phone": "2"}).status_code == 409
    assert api().json()["people"][0]["phone"] == "1"


def test_other_sites_cannot_write(api):
    assert api(ANN, hdr={}).status_code == 403
    assert api({}, "/1/delete", hdr={}).status_code == 403


def test_sheet_has_only_people_who_said_yes_and_no_private_text(api):
    references.save({**ANN, "name": "Pat Friend", "kind": "personal", "status": "confirmed", "phone": ""})
    references.save({**ANN, "status": "confirmed"})
    for s in ("not_asked", "asked", "declined"):
        references.save({**ANN, "name": f"Hidden {s}", "status": s})
    text = api().json()["sheet"]
    assert text == ("Professional references\n\nAnn Example\nCTO, Acme\nMy manager\nann@example.com | 555-0100\n\n"
                    "Personal references\n\nPat Friend\nCTO, Acme\nMy manager\nann@example.com")
