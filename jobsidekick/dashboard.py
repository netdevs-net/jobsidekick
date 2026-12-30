"""Local web app over the tracker: browse, pick, run steps, see the funnel. Binds to 127.0.0.1 only; nothing leaves your machine."""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import answers, db, matcher, references, stats, usage
from . import config as C
from .runner import ACTIONS, RUNNER

STATUSES = ["new", "matched", "ready", "drafted", "applied", "interview", "offer", "rejected", "manual", "skipped", "closed", "failed"]
LIST_COLS = "id,source,title,company,location,salary,score,status,method,email,url,apply_url,reasons,gaps,notes,created,updated,resume_path,cv,CAST(COALESCE(picked,0) AS INTEGER) AS picked,cover_letter IS NOT NULL AS has_cover"
UI = Path(__file__).parent / "ui"
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml"}


def _rows(sql: str, args=()) -> list[dict]:
    return [dict(r) for r in db.conn().execute(sql, args).fetchall()]


def activity(span: str) -> dict:
    """Counts per time bucket for the timeline: found, scored, applied, replies."""
    now = time.time()
    n, step = {"day": (24, 3600), "week": (7, 86400), "month": (30, 86400), "year": (12, 30 * 86400)}.get(span, (7, 86400))
    start = now - n * step
    rows = {
        "Found": _rows("SELECT created t FROM jobs WHERE created >= ?", (start,)),
        "Scored": _rows("SELECT updated t FROM jobs WHERE score IS NOT NULL AND updated >= ?", (start,)),
        "Prepared": _rows("SELECT updated t FROM jobs WHERE status IN ('ready','drafted') AND updated >= ?", (start,)),
        "Applied": _rows("SELECT updated t FROM jobs WHERE status IN ('applied','drafted') AND updated >= ?", (start,)),
        "Replies": _rows("SELECT updated t FROM jobs WHERE status IN ('interview','offer','rejected') AND updated >= ?", (start,)),
    }
    out = {}
    for name, rs in rows.items():
        buckets = [0] * n
        for r in rs:
            buckets[min(n - 1, int((r["t"] - start) // step))] += 1
        out[name] = buckets
    return {"start": start, "step": step, "n": n, "rows": out}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, body: bytes, ctype="application/json", code=200):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(json.dumps(obj, default=str).encode(), code=code)

    def _body(self) -> dict:
        return json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0) or b"{}")

    def _is_remote(self) -> bool:
        """Did this come through a proxy such as `tailscale serve`, or under a name that is not this machine's own?"""
        host = re.sub(r":\d+$", "", self.headers.get("Host", ""))
        proxied = any(k.lower().startswith(("x-forwarded-", "tailscale-")) for k in self.headers)
        return proxied or host not in ("127.0.0.1", "localhost")

    def _allowed(self) -> bool:
        """Local requests are fine. Remote ones need Tailscale to vouch that they come from the owner; with no owner set, all are refused."""
        if not self._is_remote():
            return True
        owner = os.getenv("JOBSIDEKICK_TAILSCALE_USER", "").strip().lower()
        logins = self.headers.get_all("Tailscale-User-Login") or []
        return bool(owner) and [x.strip().lower() for x in logins] == [owner]

    def _same_site(self) -> bool:
        origin = self.headers.get("Origin", "")
        if not origin or re.match(r"^http://(127\.0\.0\.1|localhost)(:\d+)?$", origin):
            return True
        return self._is_remote() and origin == f"https://{self.headers.get('Host', '')}"

    @staticmethod
    def _jid(s: str) -> str:
        return s.replace("%3A", ":")

    def do_GET(self):
        if not self._allowed():
            return self._json({"error": "forbidden"}, 403)
        u = urlparse(self.path)
        path, q = u.path, parse_qs(u.query)
        if path == "/":
            return self._send((UI / "index.html").read_bytes(), TYPES[".html"])
        m = re.fullmatch(r"/ui/([\w.-]+)", path)
        if m and (UI / m[1]).is_file() and (UI / m[1]).suffix in TYPES:
            return self._send((UI / m[1]).read_bytes(), TYPES[(UI / m[1]).suffix])
        if path == "/api/version":  # lets a tab that was open during an update notice and reload
            return self._json({"v": hashlib.sha256(b"".join(p.read_bytes() for p in sorted(UI.iterdir()) if p.is_file())).hexdigest()[:12]})
        if path == "/api/jobs":
            st = q.get("status", [""])[0]
            sql = f"SELECT {LIST_COLS} FROM jobs" + (" WHERE status=?" if st else "") + " ORDER BY COALESCE(score,0) DESC, updated DESC LIMIT 3000"
            return self._json(_rows(sql, (st,) if st else ()))
        if path == "/api/stats":
            f = stats.funnel()
            return self._json({**f, "gaps": stats.top_gaps(12), "statuses": STATUSES, "by_source": stats.by_group("source"), "by_method": stats.by_group("method")})
        if path == "/api/profile":
            try:
                prof = C.load_profile(C.load())
            except SystemExit:
                prof = {}
            b, w, loc = prof.get("basics", {}), prof.get("work", {}), prof.get("location", {})
            return self._json({"name": b.get("full_name", "You"), "title": w.get("current_title", ""), "place": ", ".join(x for x in (loc.get("city"), loc.get("country")) if x)})
        if path == "/api/settings":
            try:
                cfg = C.load()
            except SystemExit:
                return self._json({})
            return self._json({"mode": cfg.apply.mode, "provider": cfg.llm.provider, "models": cfg.models.model_dump(), "min_score": cfg.search.min_score, "email_via": cfg.email.via,
                               "titles": cfg.search.titles, "resume": cfg.resume.enabled, "max_per_run": cfg.apply.max_per_run, "sources_on": [k for k, v in cfg.sources.model_dump().items() if v is True]})
        if path == "/api/leads":
            return self._json(_rows("SELECT * FROM leads ORDER BY relevant DESC, open_jobs DESC, published DESC LIMIT 200"))
        if path == "/api/usage":
            return self._json(usage.summary(time.time() - 30 * 86400))
        if path == "/api/activity":
            return self._json(activity(q.get("span", ["week"])[0]))
        if path == "/api/answers":
            return self._json([{"question": a, "answer": b} for a, b in answers.all_saved()])
        if path == "/api/references":
            rows = references.all_saved()
            return self._json({"people": rows, "sheet": references.sheet(rows), "kinds": references.KINDS, "statuses": references.STATUSES})
        if path == "/api/run":
            return self._json(RUNNER.get(q.get("id", [None])[0]) or {})
        m = re.fullmatch(r"/api/job/([^/]+)", path)
        if m:
            rows = _rows("SELECT * FROM jobs WHERE id=?", (self._jid(m[1]),))
            return self._json(rows[0] if rows else {}, 200 if rows else 404)
        m = re.fullmatch(r"/resume/([^/]+)", path)
        if m:
            r = _rows("SELECT resume_path FROM jobs WHERE id=?", (self._jid(m[1]),))
            p = Path(r[0]["resume_path"]) if r and r[0]["resume_path"] else None
            if p and p.exists():
                return self._send(p.read_bytes(), "application/pdf")
        self._send(b"{}", code=404)

    def do_POST(self):
        # A web page on another site must not be able to change your tracker or start jobs: require our header and a local Origin.
        if not self._allowed() or self.headers.get("X-Sidekick") != "1" or not self._same_site():
            return self._json({"error": "forbidden"}, 403)
        path, body = urlparse(self.path).path, self._body()
        if path == "/api/run":
            if body.get("action") not in ACTIONS:
                return self._json({"error": "unknown action"}, 400)
            try:
                return self._json(RUNNER.start(body["action"], str(body.get("query", ""))[:200], str(body.get("url", ""))[:1000]))
            except RuntimeError as e:
                return self._json({"error": str(e)}, 409)
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
        if path == "/api/answers":
            if body.get("question") and body.get("answer"):
                answers.remember(str(body["question"])[:300], str(body["answer"])[:2000])
            return self._json({"ok": True})
        if path == "/api/references":
            try:
                return self._json({"ok": True, "person": references.save(body, body.get("id"), body.get("updated"))})
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            except KeyError:
                return self._json({"error": "That person is no longer in your list."}, 404)
            except references.Changed:
                return self._json({"error": "This person was changed somewhere else. Copy your edits, then reopen them."}, 409)
        m = re.fullmatch(r"/api/references/(\d+)/delete", path)
        if m:
            return self._json({"ok": True}) if references.delete(int(m[1])) else self._json({"error": "That person is no longer in your list."}, 404)
        m = re.fullmatch(r"/api/job/([^/]+)/pick", path)
        if m:
            db.update(self._jid(m[1]), picked=1 if body.get("picked") else 0)
            return self._json({"ok": True})
        m = re.fullmatch(r"/api/job/([^/]+)/letter", path)
        if m:
            text = str(body.get("text") or "").replace("\r\n", "\n").strip()
            if not text or len(text) > 20_000:
                return self._json({"error": "The letter is empty." if not text else "The letter is too long."}, 400)
            rows = _rows("SELECT cover_letter, status FROM jobs WHERE id=?", (self._jid(m[1]),))
            if not rows:
                return self._json({"error": "That job is no longer in your list."}, 404)
            if (body.get("was") or "") != (rows[0]["cover_letter"] or ""):  # edited in another tab, or redrafted, since this page loaded it
                return self._json({"error": "This letter was changed somewhere else. Copy your edits, then reopen the job."}, 409)
            ready = {"status": "ready"} if rows[0]["status"] == "matched" else {}  # same step as `draft`: it now has a letter
            db.update(self._jid(m[1]), cover_letter=text, **ready)
            return self._json({"ok": True, "text": text})
        m = re.fullmatch(r"/api/job/([^/]+)/revise", path)
        if m:  # returns a suggestion only; nothing is stored until you press Save
            text, feedback = str(body.get("text") or "").strip(), str(body.get("feedback") or "").strip()
            if not text or not feedback or len(text) > 20_000 or len(feedback) > 4_000:
                return self._json({"error": "Write a letter and a comment first (comments up to 4,000 characters)."}, 400)
            rows = _rows("SELECT * FROM jobs WHERE id=?", (self._jid(m[1]),))
            if not rows:
                return self._json({"error": "That job is no longer in your list."}, 404)
            try:
                cfg = C.load()
                new, note = matcher.revise_letter(rows[0], cfg, C.cv_text(cfg, rows[0]), C.load_profile(cfg), text, feedback)
            except (Exception, SystemExit) as e:
                return self._json({"error": f"The AI could not update the letter: {str(e)[:200]}"}, 502)
            return self._json({"ok": True, "text": new, "note": note})
        m = re.fullmatch(r"/api/job/([^/]+)/status", path)
        if m:
            if body.get("status") not in STATUSES:
                return self._json({"error": "bad status"}, 400)
            db.update(self._jid(m[1]), status=body["status"])
            return self._json({"ok": True})
        self._json({}, 404)


def serve(port: int = 8765, open_browser: bool = True) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    if open_browser:
        import webbrowser

        webbrowser.open(f"http://127.0.0.1:{srv.server_port}")
    return srv
