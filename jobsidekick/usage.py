"""What each AI call used: tokens as the provider reported them, and an estimated cost. Kept in your tracker; no prompt or reply text is stored."""
from __future__ import annotations

import sqlite3
import time

from . import db

# USD per million tokens: input, cache write (5 minutes), cache read, output. Anthropic list prices, December 2026.
# A model that is not listed still has its tokens counted; its cost shows as unknown.
PRICES = {
    "claude-haiku-5-5": (0.10, 0.125, 0.01, 0.50),
    "claude-sonnet-5-5": (2.00, 2.50, 0.10, 10.00),
    "claude-sonnet-5-6": (2.00, 2.50, 0.10, 10.00),
    "claude-opus-5-5": (4.00, 5.00, 0.20, 20.00),
    "claude-opus-5-6": (4.00, 5.00, 0.20, 20.00),
}
LONG_PROMPT = {"claude-haiku-5-5": (100_000, 5)}  # prompts over this many tokens cost this many times more


def cost(model: str, input: int, cache_write: int, cache_read: int, output: int) -> float | None:
    if model not in PRICES:
        return None
    limit, times = LONG_PROMPT.get(model, (0, 1))
    n = (input, cache_write, cache_read, output)
    return sum(a * b for a, b in zip(n, PRICES[model])) / 1e6 * (times if limit and sum(n[:3]) > limit else 1)


def _conn():
    c = db.conn()
    c.execute("""CREATE TABLE IF NOT EXISTS usage (created REAL, task TEXT, model TEXT, input INTEGER, cache_write INTEGER, cache_read INTEGER,
        output INTEGER, cost REAL)""")
    return c


def record(task: str, model: str, input: int, output: int, cache_write: int = 0, cache_read: int = 0) -> None:
    """`input` is what was neither written to nor read from the cache. A failure here must never lose a reply you paid for."""
    n = [int(x or 0) for x in (input, cache_write, cache_read, output)]
    try:
        c = _conn()
        c.execute("INSERT INTO usage VALUES (?,?,?,?,?,?,?,?)", (time.time(), task or "Other", model, *n, cost(model, *n)))
        c.commit()
    except (sqlite3.Error, OSError):
        pass


def from_anthropic(task: str, model: str, u) -> None:
    if u is not None:
        record(task, model, u.input_tokens, u.output_tokens, u.cache_creation_input_tokens, u.cache_read_input_tokens)


def from_openai(task: str, model: str, u: dict | None) -> None:
    if u:
        cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
        record(task, model, (u.get("prompt_tokens") or 0) - cached, u.get("completion_tokens"), cache_read=cached)


def from_browser(task: str, entries) -> None:
    """Every step the browser agent took. Its prompt_tokens include cache reads but not cache writes."""
    for e in entries:
        cached = e.usage.prompt_cached_tokens or 0
        record(task, e.model, e.usage.prompt_tokens - cached, e.usage.completion_tokens, e.usage.prompt_cache_creation_tokens, cached)


def summary(since: float = 0) -> dict:
    """Per task and model, costliest first, with a total. `unpriced` is how many calls the total cost leaves out."""
    cols = ("COUNT(*) calls, COALESCE(SUM(input),0) input, COALESCE(SUM(cache_write),0) cache_write, COALESCE(SUM(cache_read),0) cache_read, "
            "COALESCE(SUM(output),0) output, SUM(cost) cost, COUNT(*) - COUNT(cost) unpriced")
    c = _conn()
    rows = [dict(r) for r in c.execute(f"SELECT task, model, {cols} FROM usage WHERE created >= ? GROUP BY task, model ORDER BY cost DESC, output DESC", (since,))]
    return {"rows": rows, "total": dict(c.execute(f"SELECT {cols} FROM usage WHERE created >= ?", (since,)).fetchone())}


def money(x: float | None) -> str:
    return "unknown" if x is None else f"${x:.2f}" if x >= 1 or not x else f"${x:.4f}"


def line(since: float) -> str:
    """One line for the end of a run, or '' if no AI was called."""
    t = summary(since)["total"]
    if not t["calls"]:
        return ""
    return (f"AI usage: {t['calls']} calls, {t['input'] + t['cache_write'] + t['cache_read']:,} tokens in ({t['cache_read']:,} from cache), "
            f"{t['output']:,} out, about {money(t['cost'])}")
