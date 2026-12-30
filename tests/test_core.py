import httpx

from jobsidekick import db, sources
from jobsidekick.config import Config
from jobsidekick.db import Job


def J(**kw):
    base = dict(id="x:1", source="wwr", title="Backend Engineer", company="Acme", location="Remote", url="u", apply_url="u", description="python remote role")
    return Job(**{**base, **kw})


def cfg(**search):
    return Config(search={"titles": ["engineer"], "exclude_title_words": ["intern"], **search})


def test_prefilter_keeps_matching_remote():
    assert sources.prefilter([J()], cfg()) == [J()]


def test_prefilter_drops_excluded_and_offtopic():
    jobs = [J(title="Engineering Intern"), J(id="x:2", title="Chef", description="cook remote")]
    assert sources.prefilter(jobs, cfg()) == []


def test_prefilter_drops_onsite_when_remote_only():
    assert sources.prefilter([J(source="greenhouse", location="Berlin onsite", description="engineer in office")], cfg()) == []


def test_db_dedupes_across_sources(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    assert db.add_new([J(id="a:1", source="remoteok"), J(id="b:2", source="wwr")]) == 1  # same company+title
    assert db.add_new([J(id="a:1", source="remoteok", company="Other")]) == 0  # same id
    db.update("a:1", status="matched", score=5)
    assert db.counts() == {"matched": 1}


def test_wwr_parser():
    rss = """<rss><channel><item><title>Acme: Python Dev</title><guid>g1</guid><link>http://l</link>
    <region>Worldwide</region><skills>Python</skills><description>&lt;p&gt;Hi&lt;/p&gt;</description></item></channel></rss>"""
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=rss)))
    (job,) = sources.wwr(client)
    assert (job.company, job.title, job.location) == ("Acme", "Python Dev", "Worldwide")


def test_prefilter_keeps_onsite_in_allowed_location():
    """remote_only is about not relocating, so somewhere commutable still counts."""
    c = cfg(locations_ok=["california", "ca", "los angeles"])
    jobs = [J(source="greenhouse", location="San Pedro, CA", description="engineer in office")]
    assert sources.prefilter(jobs, c) == jobs


def test_location_allowed_matches_whole_words_only():
    terms = ["ca", "los angeles"]
    assert sources.location_allowed("San Pedro, CA", terms)
    assert sources.location_allowed("Los Angeles, United States", terms)
    # "ca" must not fire inside another word, or every Canadian posting arrives as local.
    assert not sources.location_allowed("Canada (Remote)", terms)
    assert not sources.location_allowed("Carlsbad", terms)
    assert not sources.location_allowed("Berlin", terms)


def test_location_tier_puts_commutable_first_then_remote():
    c = cfg(locations_ok=["california", "ca", "san francisco"], locations_priority=["san pedro", "long beach"])
    assert sources.location_tier("San Pedro, CA", c) == 0
    assert sources.location_tier("Remote - United States", c) == 1
    # In California, allowed, but a six-hour drive: ranked below a remote role.
    assert sources.location_tier("San Francisco, CA", c) == 2


def test_locations_priority_does_not_widen_the_filter():
    """Priority sorts; it must not admit a location that locations_ok excludes."""
    c = cfg(locations_ok=[], locations_priority=["san pedro"])
    assert sources.prefilter([J(source="greenhouse", location="San Pedro, CA", description="engineer onsite")], c) == []


def test_adzuna_searches_a_location_when_one_is_set(monkeypatch):
    """Without `where`, the query is '<title> remote' and a local job cannot come back."""
    import httpx as _httpx
    monkeypatch.setenv("ADZUNA_APP_ID", "id")
    monkeypatch.setenv("ADZUNA_APP_KEY", "key")
    seen = []

    class FakeResp:
        def json(self):
            return {"results": []}

    class FakeClient:
        def get(self, url, params=None, **kw):
            seen.append(params)
            return FakeResp()

    c = Config(search={"titles": ["ai engineer"]}, sources={"adzuna_where": "Los Angeles", "adzuna_distance_km": 40})
    sources.adzuna(FakeClient(), c)
    assert seen[0]["where"] == "Los Angeles"
    assert seen[0]["distance"] == 40
    assert seen[0]["what"] == "ai engineer"  # no forced " remote"

    seen.clear()
    sources.adzuna(FakeClient(), Config(search={"titles": ["ai engineer"]}))
    assert "where" not in seen[0]
    assert seen[0]["what"] == "ai engineer remote"


def _capture_anthropic(monkeypatch):
    """Capture what complete() would send to the Anthropic SDK."""
    from jobsidekick import llm
    sent = []

    class FakeMessages:
        def create(self, **kw):
            sent.append(kw)
            class B:
                type, text = "text", '{"score": 4}'
            class R:
                content, stop_reason = [B()], "end_turn"
            return R()

    class FakeClient:
        messages = FakeMessages()

    monkeypatch.setattr(llm, "_anthropic_client", lambda: FakeClient())
    return sent


def test_complete_marks_the_cache_prefix(monkeypatch):
    from jobsidekick import llm
    sent = _capture_anthropic(monkeypatch)
    llm.complete(Config(), "match", "JOB: ...", cache_prefix="CV AND PREFS")
    blocks = sent[0]["messages"][0]["content"]
    assert blocks[0]["text"] == "CV AND PREFS"
    assert blocks[0]["cache_control"] == {"type": "ephemeral"}
    assert blocks[1]["text"] == "JOB: ..."
    assert "cache_control" not in blocks[1]  # the volatile part must stay uncached


def test_complete_without_a_prefix_is_unchanged(monkeypatch):
    from jobsidekick import llm
    sent = _capture_anthropic(monkeypatch)
    llm.complete(Config(), "match", "hello")
    assert sent[0]["messages"][0]["content"] == "hello"


def test_scoring_prefix_is_byte_identical_across_jobs(monkeypatch):
    """A cache hit is a prefix match: one differing byte between jobs and it never hits."""
    from jobsidekick import llm, matcher
    sent = _capture_anthropic(monkeypatch)
    c, profile = cfg(), {"location": {"city": "San Pedro"}, "work": {"years_experience": 20}}
    for jid, title in (("a", "AI Engineer"), ("b", "Backend Engineer")):
        matcher.score(dict(J(id=jid, title=title)._asdict()) if hasattr(J(), "_asdict")
                      else {"title": title, "company": "Acme", "location": "Remote",
                            "salary": "", "description": "python"}, c, "MY CV TEXT", profile)
    first, second = sent[0]["messages"][0]["content"], sent[1]["messages"][0]["content"]
    assert first[0]["text"] == second[0]["text"]      # prefix identical -> cacheable
    assert first[1]["text"] != second[1]["text"]      # job differs -> after the breakpoint
