from types import SimpleNamespace as NS

import pytest
from typer.testing import CliRunner

from jobsidekick import cli, db, llm, usage
from jobsidekick.config import Config


@pytest.fixture(autouse=True)
def tracker(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "data" / "t.db")


def claude(monkeypatch, text="ok"):
    u = NS(input_tokens=2000, output_tokens=1000, cache_creation_input_tokens=None, cache_read_input_tokens=12000)
    reply = NS(content=[NS(type="text", text=text)], stop_reason="end_turn", usage=u)
    monkeypatch.setattr(llm, "_anthropic_client", lambda: NS(messages=NS(create=lambda **k: reply)))


def test_a_claude_call_is_logged_with_its_task_and_cost(monkeypatch):
    claude(monkeypatch)
    assert llm.complete(Config(), "match", "hi", task="Score jobs") == "ok"
    s = usage.summary()
    assert [(r["task"], r["input"], r["cache_write"], r["cache_read"], r["output"]) for r in s["rows"]] == [("Score jobs", 2000, 0, 12000, 1000)]
    assert s["total"]["cost"] == pytest.approx((2000 * 0.10 + 12000 * 0.01 + 1000 * 0.50) / 1e6)


def test_an_empty_reply_is_still_logged(monkeypatch):
    claude(monkeypatch, text="")
    with pytest.raises(RuntimeError):
        llm.complete(Config(), "match", "hi")
    assert usage.summary()["total"]["calls"] == 1


def test_a_broken_log_does_not_lose_the_reply(monkeypatch):
    claude(monkeypatch)
    monkeypatch.setattr(usage, "_conn", lambda: (_ for _ in ()).throw(usage.sqlite3.OperationalError("locked")))
    assert llm.complete(Config(), "match", "hi") == "ok"


def test_other_providers_and_unknown_prices():
    usage.from_openai("Score jobs", "gpt-x", {"prompt_tokens": 100, "completion_tokens": 5, "prompt_tokens_details": {"cached_tokens": 40}})
    usage.from_openai("Score jobs", "local", None)  # a server that reports nothing
    r = usage.summary()["rows"]
    assert len(r) == 1 and (r[0]["input"], r[0]["cache_read"], r[0]["cost"], r[0]["unpriced"]) == (60, 40, None, 1)


def test_browser_steps_do_not_count_cache_reads_twice():
    u = NS(prompt_tokens=1000, prompt_cached_tokens=900, prompt_cache_creation_tokens=50, completion_tokens=10)
    usage.from_browser("Fill forms", [NS(model="claude-sonnet-5-5", usage=u)] * 2)
    t = usage.summary()["total"]
    assert (t["calls"], t["input"], t["cache_read"], t["cache_write"], t["output"]) == (2, 200, 1800, 100, 20)


def test_long_haiku_prompts_cost_more_and_old_calls_are_left_out():
    assert usage.cost("claude-haiku-5-5", 100_001, 0, 0, 0) == pytest.approx(100_001 * 0.50 / 1e6)
    usage.record("Score jobs", "claude-haiku-5-5", 10, 10)
    assert usage.summary(since=usage.time.time() + 1)["total"]["calls"] == 0


def test_the_command_prints_totals():
    run = lambda: CliRunner().invoke(cli.app, ["usage"])
    assert "No AI calls" in run().output
    usage.record("Score jobs", "claude-haiku-5-5", 2000, 1000)
    r = run()
    assert r.exit_code == 0 and "Total" in r.output
