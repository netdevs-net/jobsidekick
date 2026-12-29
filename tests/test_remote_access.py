import threading

import httpx
import pytest

from jobsidekick import dashboard, db

HOST = "ovh.example.ts.net:8443"
VIA = {"Host": HOST, "X-Forwarded-For": "100.1.1.1"}
ME = {**VIA, "Tailscale-User-Login": "me@example.com"}


@pytest.fixture
def url(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "data" / "t.db")
    monkeypatch.setenv("JOBSIDEKICK_TAILSCALE_USER", "Me@example.com")
    srv = dashboard.serve(0, open_browser=False)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()
    srv.server_close()


def test_local_and_owner_get_in(url):
    assert httpx.get(url + "/api/jobs").status_code == 200
    assert httpx.get(url + "/api/jobs", headers=ME).status_code == 200


@pytest.mark.parametrize("headers", [
    VIA,  # a tagged device: Tailscale sends no login
    {**VIA, "Tailscale-User-Login": "other@example.com"},
    {"Host": "127.0.0.1", "X-Forwarded-For": "100.1.1.1"},  # proxied, claiming to be local
    {"Host": "evil.example"},  # DNS rebinding
])
def test_everyone_else_is_refused(url, headers):
    assert httpx.get(url + "/api/jobs", headers=headers).status_code == 403
    assert httpx.post(url + "/api/answers", headers={**headers, "X-Sidekick": "1"}, json={}).status_code == 403


def test_no_owner_set_refuses_all_remote(url, monkeypatch):
    monkeypatch.delenv("JOBSIDEKICK_TAILSCALE_USER")
    assert httpx.get(url + "/api/jobs", headers=ME).status_code == 403
    assert httpx.get(url + "/api/jobs", headers={**VIA, "Tailscale-User-Login": ""}).status_code == 403


def test_owner_can_act_only_from_the_dashboard_itself(url):
    post = lambda origin: httpx.post(url + "/api/answers", headers={**ME, "X-Sidekick": "1", "Origin": origin}, json={}).status_code
    assert post(f"https://{HOST}") == 200
    assert post("https://evil.example") == 403
