from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator

# JOBSIDEKICK_HOME lets the tool keep your config, CV and data in one folder when installed as a plugin or package
ROOT = Path(os.environ.get("JOBSIDEKICK_HOME") or Path(__file__).resolve().parent.parent).expanduser()
DB_PATH = ROOT / "data" / "jobs.db"
CV_CHARS = 20_000  # how much of a CV goes into a prompt; a full two-page CV is about 10,000 characters


class LLM(BaseModel):
    provider: str = "anthropic"  # anthropic | openai | gemini | ollama | custom (OpenAI-compatible)
    base_url: str = ""
    api_key_env: str = ""  # name of the env var holding the key, if not the default for the provider


class Models(BaseModel):
    match: str = "claude-haiku-5-5"
    write: str = "claude-sonnet-5-5"
    browser: str = "claude-sonnet-5-5"


Level = Literal["junior", "mid", "unlevelled", "senior", "lead", "manager", "staff", "executive"]


class Search(BaseModel):
    titles: list[str] = Field(default_factory=list)
    exclude_title_words: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    remote_only: bool = True
    locations_ok: list[str] = Field(default_factory=lambda: ["worldwide", "anywhere", "global"])
    # Places you would rather work than anywhere else — commuting distance, usually.
    # These are a subset of locations_ok: they do not let anything extra through the
    # filter, they only sort it to the top of `review`. A job in SF and a job you can
    # drive to both pass; only one of them is a Tuesday you would enjoy.
    locations_priority: list[str] = Field(default_factory=list)
    min_salary_usd: int | None = None  # per year; a preference for the AI score, not a hard filter
    min_hourly_usd: float | None = None  # same, for contract or hourly jobs
    min_score: int = 4
    blacklist_companies: list[str] = Field(default_factory=list)
    max_years_gap: int = 2  # skip jobs asking for more than (your years + this)
    # "Senior" at a 5,000-person company is a higher bar than at a 100-person one. List the
    # levels you want at each size; a job outside them scores 2 at most. Empty turns it off.
    large_company_size: int = 500  # more employees than this counts as large
    levels_small: list[Level] = Field(default_factory=list)
    levels_large: list[Level] = Field(default_factory=list)
    large_companies: list[str] = Field(default_factory=list)  # always count these as large
    small_companies: list[str] = Field(default_factory=list)  # always count these as small


class Sources(BaseModel):
    hn: bool = True
    starter_companies: bool = True  # poll the verified starter list of company boards
    remoteok: bool = True
    remotive: bool = True
    wwr: bool = True
    himalayas: bool = True
    jobicy: bool = True
    arbeitnow: bool = True
    adzuna: bool = False      # needs ADZUNA_APP_ID / ADZUNA_APP_KEY
    adzuna_country: str = "us"
    # Where to search, e.g. "Los Angeles". Empty keeps the remote-only behaviour.
    # Without this the query is hardcoded to "<title> remote", so a local job cannot
    # come back however the rest of the config is set.
    adzuna_where: str = ""
    adzuna_distance_km: int = 40
    workingnomads: bool = True
    themuse: bool = True
    nodesk: bool = True
    linkedin_guest: bool = False  # OPT-IN: LinkedIn's public logged-out search. No login, but against LinkedIn's terms and rate-limited. You apply by hand.
    linkedin_location: str = "Worldwide"
    boards: dict[str, list[str]] = Field(default_factory=dict)  # extra company boards by ATS: workable, smartrecruiters, recruitee, personio, breezy, workday
    jsearch: bool = False     # needs RAPIDAPI_KEY; covers LinkedIn/Indeed/Glassdoor listings
    serpapi: bool = False     # needs SERPAPI_KEY; Google Jobs
    jobspy: bool = False      # OPT-IN scraping of Indeed/LinkedIn/Glassdoor/ZipRecruiter/BDJobs via python-jobspy; against those sites' terms, your risk
    jobspy_sites: list[str] = Field(default_factory=lambda: ["indeed"])
    jobspy_country: str = "usa"
    greenhouse: list[str] = Field(default_factory=list)
    lever: list[str] = Field(default_factory=list)
    ashby: list[str] = Field(default_factory=list)


class Apply(BaseModel):
    mode: str = "review"  # review = fill form, ask you before Submit; auto = submit on its own
    max_per_run: int = 10
    headless: bool = False
    skip_domains: list[str] = Field(default_factory=lambda: ["linkedin.com"])


class Email(BaseModel):
    via: str = "auto"  # auto = Gmail drafts if credentials.json exists, else a mailto link; or gmail | mailto


class Resume(BaseModel):
    enabled: bool = True  # make a tailored one-job PDF resume (facts from your CV only)


class Notify(BaseModel):
    desktop: bool = True  # macOS banner; Telegram/Slack turn on when TELEGRAM_BOT_TOKEN+TELEGRAM_CHAT_ID / SLACK_WEBHOOK_URL are set
    followup_days: int = 7


class CV(BaseModel):
    name: str  # short label, e.g. "ai-ml"
    path: str
    use_for: str = ""  # the kind of job this version is for, in your own words


class Config(BaseModel):
    cv_path: str = "profile/cv.pdf"
    cvs: list[CV] = Field(default_factory=list)  # several versions of your CV; replaces cv_path. The first is the default.
    profile_path: str = "profile/profile.yaml"
    llm: LLM = LLM()
    models: Models = Models()
    search: Search = Search()
    sources: Sources = Sources()
    apply: Apply = Apply()
    email: Email = Email()
    resume: Resume = Resume()
    notify: Notify = Notify()

    @property
    def cv_file(self) -> Path:
        return self.cv_file_for(None)

    def cv_named(self, name: str | None) -> CV | None:
        key = (name or "").strip().lower()
        return next((c for c in self.cvs if c.name.lower() == key), None)

    def cv_file_for(self, job: dict | None) -> Path:
        """The CV chosen for this job, or your default one if none was chosen."""
        if not self.cvs:
            return ROOT / self.cv_path
        return ROOT / (self.cv_named((job or {}).get("cv")) or self.cvs[0]).path

    @model_validator(mode="after")
    def _unique_cv_names(self):
        names = [c.name.strip().lower() for c in self.cvs]
        if "" in names or len(set(names)) != len(names):
            raise ValueError("each entry in cvs needs its own name")
        return self


def load(path: str | Path | None = None) -> Config:
    p = Path(path) if path else ROOT / "config.yaml"
    if not p.exists():
        raise SystemExit(f"Missing {p.name}. Copy config.example.yaml to config.yaml and edit it.")
    return Config(**(yaml.safe_load(p.read_text()) or {}))


def load_profile(cfg: Config) -> dict:
    p = ROOT / cfg.profile_path
    if not p.exists():
        raise SystemExit(f"Missing {cfg.profile_path}. Copy profile/profile.example.yaml and fill it in.")
    return _clean(yaml.safe_load(p.read_text()) or {})


def _clean(x):
    """Template placeholders like 'FILL IN: ...' count as empty, so they are never used as an answer."""
    if isinstance(x, dict):
        return {k: _clean(v) for k, v in x.items()}
    return "" if isinstance(x, str) and "FILL IN" in x else x


def cv_text(cfg: Config, job: dict | None = None) -> str:
    """Text of the CV chosen for `job`; without a job, your default CV."""
    return _read_cv(cfg.cv_file_for(job))


def cv_texts(cfg: Config) -> dict[str, str]:
    """Every CV version by name. Empty unless there are at least two to choose between."""
    return {c.name: _read_cv(ROOT / c.path) for c in cfg.cvs} if len(cfg.cvs) > 1 else {}


def _read_cv(f: Path) -> str:
    if not f.exists():
        raise SystemExit(f"CV not found at {f}. Put your CV there (or change cv_path / cvs in config.yaml).")
    if f.suffix.lower() in (".docx", ".doc"):
        raise SystemExit(f"{f.name} is a Word file. Export it as a PDF and point config.yaml at that.")
    if f.suffix.lower() == ".pdf":
        from pypdf import PdfReader

        return "\n".join(pg.extract_text() or "" for pg in PdfReader(str(f)).pages)
    return f.read_text()
