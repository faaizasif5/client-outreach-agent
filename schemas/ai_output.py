"""Pydantic models for Claude output (spec section 10)."""
from enum import Enum
from typing import Annotated

from pydantic import BaseModel, Field, field_validator


class ResumeKey(str, Enum):
    fullstack = "fullstack"
    fde = "fde"
    react_next = "react_next"
    python_django = "python_django"
    dotnet = "dotnet"


class Confidence(str, Enum):
    high = "high"
    medium = "medium"
    low = "low"


class SkipReason(str, Enum):
    stack_mismatch = "stack_mismatch"
    too_senior = "too_senior"
    too_junior = "too_junior"
    domain_mismatch = "domain_mismatch"
    hidden_location_restriction = "hidden_location_restriction"
    insufficient_info = "insufficient_info"


class JobScore(BaseModel):
    job_key: str
    resume: ResumeKey
    fit_score: int = Field(ge=0, le=100)
    evidence: list[str] = Field(min_length=1, max_length=3)   # quotes/facts from listing + profile
    reason: str = Field(max_length=200)                       # why this resume
    confidence: Confidence
    skip: bool
    skip_reasons: list[SkipReason] = []


class ScoreBatch(BaseModel):
    results: list[JobScore]

    @field_validator("results")
    @classmethod
    def no_duplicate_jobs(cls, v):
        keys = [r.job_key for r in v]
        if len(keys) != len(set(keys)):   # spec uses assert; ValueError survives `python -O`
            raise ValueError("duplicate job_key")
        return v


# ---------------------------------------------------------------- Claude call #2 (spec section 11)

class OutreachType(str, Enum):
    direct_email = "direct_email"
    application_brief = "application_brief"
    network_pitch = "network_pitch"      # stretch job, no email, founder LinkedIn known: the note is the pitch


class FormAnswer(BaseModel):
    question: str = Field(max_length=300)
    answer: str = Field(max_length=1500)


class Kit(BaseModel):
    cover_note: str = Field(min_length=1, max_length=900)      # 3-5 lines
    form_answers: list[FormAnswer] = Field(default_factory=list, max_length=8)


class NetworkNote(BaseModel):
    connection_note: str | None = Field(default=None, max_length=200)   # unused: requests go without a note
    after_accept_message: str = Field(max_length=900)                   # the one message sent after they accept


class Draft(BaseModel):
    job_key: str
    outreach_type: OutreachType
    subject: str | None = Field(default=None, max_length=120)
    hook: str | None = Field(default=None, max_length=200)   # verbatim listing phrase the email opens on
    body: str = Field(default="", max_length=2000)
    kit: Kit | None = None
    network: NetworkNote | None = None
    resume_reason: str | None = None      # why the standard resume is enough, or what the built one leads with
    tailored: "TailoredResume | None" = None

    @field_validator("resume_reason", mode="before")
    @classmethod
    def short_reason(cls, v):
        return str(v)[:200] if v else None


class DraftBatch(BaseModel):
    results: list[Draft]

    @field_validator("results")
    @classmethod
    def no_duplicate_jobs(cls, v):
        keys = [r.job_key for r in v]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate job_key")
        return v


class TailoredResume(BaseModel):
    """Spec 11a: Claude picks, code renders. Never free-form LaTeX."""
    resume_key: ResumeKey
    summary: str = Field(min_length=1)                          # max 3 sentences (checked in code)
    projects: list[str] = Field(default_factory=list)           # which projects it shows
    bullet_ids: list[str] = Field(default_factory=list)         # most relevant first, from the bullet bank
    skills_first: list[str] = Field(default_factory=list)

    @field_validator("projects", "bullet_ids", "skills_first", mode="before")
    @classmethod
    def cut_long_lists(cls, v, info):   # one long list must not fail the whole drafting call
        return (v or [])[:30 if info.field_name == "bullet_ids" else 8] if isinstance(v, list | None) else v

Draft.model_rebuild()


# ---------------------------------------------------------------- resume studio (spec section 11b)

Short = Annotated[str, Field(min_length=1, max_length=120)]


class PolishedProject(BaseModel):
    """Your rough project notes, polished by Claude. Code drops anything your notes don't support."""
    name: str = Field(min_length=1, max_length=80)
    one_liner: str = Field(default="", max_length=200)
    label: str = Field(default="", max_length=40)
    role: str = Field(default="", max_length=60)
    stack: list[Annotated[str, Field(min_length=1, max_length=40)]] = Field(default_factory=list, max_length=15)
    bullets: list[Annotated[str, Field(min_length=1, max_length=320)]] = Field(min_length=1, max_length=4)


class StudioPick(BaseModel):
    """Claude's starting point for one job: it picks from your material, code builds the draft."""
    resume_key: str = Field(max_length=40)
    summary: str = Field(min_length=1, max_length=600)
    skills_first: list[Short] = Field(default_factory=list, max_length=8)
    bullet_ids: list[str] = Field(default_factory=list, max_length=40)
    project_ids: list[str] = Field(default_factory=list, max_length=4)
    covered: list[Short] = Field(default_factory=list, max_length=12)
    missing: list[Short] = Field(default_factory=list, max_length=12)
    reason: str = Field(default="", max_length=300)


class RevisionChange(BaseModel):
    """One proposed change: which line (a target code offered), its new text, and why."""
    target: str = Field(min_length=1, max_length=80)
    text: str = Field(min_length=1, max_length=600)
    why: str = Field(default="", max_length=200)


class StudioRevision(BaseModel):
    """Ask Claude: proposed changes to the draft. Code checks them; you accept or reject each one."""
    changes: list[RevisionChange] = Field(default_factory=list, max_length=8)
    note: str = Field(default="", max_length=300)
