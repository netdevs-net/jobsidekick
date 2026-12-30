"""People who can vouch for you, whether each has said yes, and the message that asks them. JobSidekick never contacts them: you copy and send."""
from __future__ import annotations

import time

from . import db

KINDS = {"professional": "Professional references", "personal": "Personal references"}
STATUSES = {"not_asked": "Not asked", "asked": "Asked, waiting", "confirmed": "Said yes", "declined": "Said no"}
LIMITS = {"name": 200, "company": 300, "relationship": 500, "email": 200, "phone": 60, "notes": 2_000, "subject": 300, "message": 5_000}


class Changed(Exception):
    """The saved copy is newer than the one being edited."""


def _conn():
    c = db.conn()
    c.execute("""CREATE TABLE IF NOT EXISTS refs (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, status TEXT, name TEXT, company TEXT, relationship TEXT,
        email TEXT, phone TEXT, notes TEXT, subject TEXT, message TEXT, created REAL, updated REAL)""")
    return c


def all_saved() -> list[dict]:
    return [dict(r) for r in _conn().execute("SELECT * FROM refs ORDER BY kind DESC, id")]  # professional before personal


def save(data: dict, ref_id: int | None = None, was: float | None = None) -> dict:
    """Add a person, or update one. `was` is the `updated` time of the copy being edited. Raises ValueError, KeyError (gone) or Changed."""
    row = {k: str(data.get(k) or "").replace("\r\n", "\n").strip() for k in LIMITS}
    row["kind"], row["status"] = data.get("kind") or "professional", data.get("status") or "not_asked"
    if not row["name"]:
        raise ValueError("Add a name first.")
    if row["kind"] not in KINDS or row["status"] not in STATUSES:
        raise ValueError("Unknown type or status.")
    for k, n in LIMITS.items():
        if len(row[k]) > n:
            raise ValueError(f"The {k} is too long (up to {n:,} characters).")
    c, now = _conn(), time.time()
    if ref_id is None:
        cols = [*row, "created", "updated"]
        ref_id = c.execute(f"INSERT INTO refs ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", (*row.values(), now, now)).lastrowid
    else:
        n = c.execute(f"UPDATE refs SET {','.join(k + '=?' for k in row)}, updated=? WHERE id=? AND updated=?", (*row.values(), now, ref_id, was)).rowcount
        if not n:
            if c.execute("SELECT 1 FROM refs WHERE id=?", (ref_id,)).fetchone():
                raise Changed
            raise KeyError(ref_id)
    c.commit()
    return dict(c.execute("SELECT * FROM refs WHERE id=?", (ref_id,)).fetchone())


def delete(ref_id: int) -> bool:
    c = _conn()
    n = c.execute("DELETE FROM refs WHERE id=?", (ref_id,)).rowcount
    c.commit()
    return bool(n)


def sheet(rows: list[dict] | None = None) -> str:
    """The list to give an employer: only people who said yes, without your notes or messages."""
    yes = [r for r in (all_saved() if rows is None else rows) if r["status"] == "confirmed"]
    out = []
    for kind, title in KINDS.items():
        people = [r for r in yes if r["kind"] == kind]
        if people:
            out.append(title)
            out += ["\n".join(x for x in (r["name"], r["company"], r["relationship"], " | ".join(y for y in (r["email"], r["phone"]) if y)) if x) for r in people]
    return "\n\n".join(out)
