"""Resumes built per job at runtime (spec 11a): project choice, approved bullets, one page. Fake data only."""
import json
import re
import shutil

import pytest

from pipeline import job_resume as jr
from pipeline import resume_builder as rb
from schemas.ai_output import TailoredResume
from tests.conftest import FIXTURES

SECOND = r"""
  \resumeClientProject{\textbf{PaperLens} $|$ \emph{FastAPI}}{\href{\lensDemo}{\underline{Live demo}}}
  \resumeItemListStart
    \resumeItem{Built document search with FastAPI.}
  \resumeItemListEnd
  \resumeProjectHeading{\textbf{Shelf} $|$ \emph{Django}}{}
  \resumeItemListStart
    \resumeItem{Built an inventory tool in Django.}
    \resumeItem{Added Redis caching to it.}
  \resumeItemListEnd
"""


@pytest.fixture
def latex(tmp_path, profile, monkeypatch):
    """Two resumes: 'fullstack' (BookingApp) and 'python_django' (BookingApp, PaperLens, Shelf)."""
    d = tmp_path / "latex"
    d.mkdir()
    base = (FIXTURES / "resume_fixture.tex").read_text(encoding="utf-8")
    (d / "fullstack.tex").write_text(base, encoding="utf-8")
    at = base.index(r"\resumeSubHeadingListEnd", base.index(r"\section{Notable Projects}"))
    other = base[:at] + SECOND + base[at:]
    other = other.replace("Built a room-booking flow in Vue.js.", "Built booking screens in Vue.js.")
    other = other.replace(r"\begin{document}", "\\newcommand{\\lensDemo}{https://lens.example.com/}\n"
                          "\\newcommand{\\resumeClientProject}[2]{\\resumeProjectHeading{#1}{#2}}\n\\begin{document}", 1)
    (d / "python_django.tex").write_text(other, encoding="utf-8")
    monkeypatch.setattr(rb, "LATEX_DIR", d)
    monkeypatch.setattr(rb, "BULLETS", tmp_path / "bullets.yaml")
    rb.build_templates(d, tmp_path / "bullets.yaml", profile)
    monkeypatch.setattr(rb, "compiler_path", lambda cfg: "fake")
    return d


def pick(**kw):
    base = {"resume_key": "fullstack", "summary": "Full-stack engineer with 3+ years building Vue.js and Django apps.",
            "bullet_ids": ["bookingapp-2", "bookingapp-1"], "skills_first": ["Django", "Redis"]}
    return TailoredResume.model_validate({**base, **kw})


def fits(limit, seen=None):
    """A compiler whose page holds `limit` bullets."""
    def compile_fn(tex, out_dir, compiler, filename):
        body = tex.split(r"\begin{document}")[1]
        n = body.count(r"\resumeItem{")
        if seen is not None:
            seen.append(body)
        out_dir.mkdir(parents=True, exist_ok=True)
        pdf = out_dir / filename
        pdf.write_bytes(b"%PDF " + b"/Type /Page\n" * (1 if n <= limit else 2))
        return pdf, ""
    return compile_fn


def build(spec, profile, cfg, out, limit=99, seen=None):
    return jr.build("k1", spec.resume_key.value, spec, profile, cfg, out, compile_fn=fits(limit, seen))


# ---------------------------------------------------------------- what Claude may choose from

def test_offers_this_resumes_own_version_and_projects_from_the_others(latex):
    lay = jr.layout("fullstack")
    assert list(lay["sections"]) == ["example"] and list(lay["projects"]) == ["bookingapp"]
    assert list(lay["more"]) == ["paperlens", "shelf"]
    offered = jr.offered("fullstack", rb.load_bank())
    texts = " ".join(rb.load_bank()[b]["plain"] for ids in offered.values() for b in ids)
    assert "room-booking flow" in texts and "booking screens" not in texts      # one version of a project only
    prompt = jr.bank_for_prompt("fullstack")
    assert "bookingapp-1 [bookingapp]" in prompt and "can be added: paperlens, shelf" in prompt


def test_unapproved_extra_bullets_are_never_offered(latex, tmp_path, monkeypatch):
    extra = tmp_path / "extra.yaml"
    extra.write_text("- {id: x-live, section: bookingapp, text: 'Fixed 100% of live R&D bugs.', approved: true}\n"
                     "- {id: x-no, section: bookingapp, text: Not yet., approved: false}\n"
                     "- {id: x-missing, section: bookingapp, text: Not yet either.}\n"
                     "- {id: x-word, section: bookingapp, text: Nor this., approved: 'no'}\n"
                     "- {id: bookingapp-1, section: bookingapp, text: Replaced!, approved: true}\n", encoding="utf-8")
    monkeypatch.setattr(rb, "EXTRA", extra)
    bank = rb.load_bank()
    assert bank["x-live"]["text"] == r"Fixed 100\% of live R\&D bugs."
    assert not {"x-no", "x-missing", "x-word"} & set(bank) and "Replaced" not in bank["bookingapp-1"]["plain"]
    assert "x-live" in jr.offered("fullstack", bank)["bookingapp"]
    extra.write_text("- just text\n- {id: [broken", encoding="utf-8")
    assert "bookingapp-1" in rb.load_bank()                                      # a broken file is ignored


# ---------------------------------------------------------------- building

def test_picks_projects_and_borrows_from_the_other_resume(latex, profile, cfg, tmp_path):
    seen = []
    spec = pick(projects=["paperlens", "shelf"], bullet_ids=["shelf-2", "paperlens-1"])
    out = build(spec, profile, cfg, tmp_path / "a", seen=seen)
    assert out["status"] == "used", out
    body = seen[-1]
    assert "BookingApp" not in body and "PaperLens" in body and "Shelf" in body
    assert r"\href{https://lens.example.com/}" in body and r"\lensDemo" not in body     # its shortcuts resolved
    assert r"\resumeClientProject" not in body                                   # a command this resume lacks
    assert "Built an inventory tool" in body                                     # topped up from your own bullets
    assert "%%" not in body
    saved = json.loads((tmp_path / "a" / "tailoring.json").read_text(encoding="utf-8"))
    assert saved["projects"] == ["paperlens", "shelf"] and saved["bullets"]["paperlens"] == ["paperlens-1"]


def test_fewer_than_two_or_unknown_projects_keep_the_resumes_own(latex, profile, cfg, tmp_path):
    seen = []
    out = build(pick(projects=["nope", "paperlens"]), profile, cfg, tmp_path / "a", seen=seen)
    assert out["status"] == "used" and "BookingApp" in seen[-1] and "PaperLens" not in seen[-1]
    assert any("nope" in n for n in out["notes"])


def test_too_long_drops_the_least_relevant_bullets_then_a_project(latex, profile, cfg, tmp_path):
    spec = pick(projects=["bookingapp", "paperlens", "shelf"],
                bullet_ids=["shelf-2", "bookingapp-2", "example-1", "paperlens-1", "shelf-1", "bookingapp-1"])
    seen = []
    out = build(spec, profile, cfg, tmp_path / "a", limit=5, seen=seen)          # 7 bullets -> 5
    assert out["status"] == "used" and len(seen) == 2                            # one goes before the first compile
    assert "room-booking flow" not in seen[-1]                                   # ranked last of the picks
    assert "Worked with Django" not in seen[-1]                                  # never picked: goes first
    assert "Built an inventory tool" in seen[-1]
    out = build(spec, profile, cfg, tmp_path / "b", limit=3, seen=seen)          # one bullet each, minus a project
    assert out["status"] == "used" and "PaperLens" not in seen[-1] and "Shelf" in seen[-1]
    out = build(spec, profile, cfg, tmp_path / "c", limit=1)                     # can't fit: standard PDF
    assert out["status"] == "rejected" and "2 pages" in out["problems"][0] and out["pdf"] is None


def test_a_section_left_without_projects_is_removed():
    tex = ("\\section{Personal Projects}\n\\resumeSubHeadingListStart\n  % Shelf (mine)\n\n"
           "\\resumeSubHeadingListEnd\n\\section{Skills}")
    assert jr.drop_empty_sections(tex).strip() == r"\section{Skills}"


def test_two_bullets_that_say_the_same_thing_are_never_both_used(latex):
    bank = rb.load_bank()
    text = "Built the room-booking flow in Vue.js with a teammate."
    bank["x-1"] = {"section": "bookingapp", "text": text, "plain": text, "from": []}
    chosen = jr.choose(pick(bullet_ids=["x-1", "bookingapp-1", "bookingapp-2"]), jr.layout("fullstack"), bank)
    assert chosen["bullets"]["bookingapp"] == ["x-1", "bookingapp-2"]
    assert "left out bookingapp-1: repeats x-1" in chosen["notes"]
    chosen = jr.choose(pick(bullet_ids=["x-1"]), jr.layout("fullstack"), bank)       # nor when topping up
    assert chosen["bullets"]["bookingapp"] == ["x-1", "bookingapp-2"]


def test_bullet_that_refers_back_never_comes_first(latex, profile, cfg, tmp_path):
    bank = rb.load_bank()
    bank["bookingapp-2"].update(plain="Hardened it for production.", text="Hardened it for production.")
    lay = jr.layout("fullstack")
    chosen = jr.choose(pick(), lay, bank)
    assert chosen["bullets"]["bookingapp"] == ["bookingapp-1", "bookingapp-2"]


# ---------------------------------------------------------------- the summary

@pytest.mark.parametrize("summary", [
    "Engineer who cut costs by 65%.", "Engineer who worked at Google on Django.", "Engineer using kubernetes and Django.",
    "One. Two. Three. Four.", "US citizen building Django apps.", "Django engineer " * 30, "Engineer authorized to work in the US."])
def test_summary_outside_the_profile_is_replaced_by_your_own(latex, profile, cfg, tmp_path, summary):
    seen = []
    out = build(pick(summary=summary), profile, cfg, tmp_path / "a", seen=seen)
    assert out["status"] == "used" and summary not in seen[-1]
    assert "building Vue and Django apps for clients" in seen[-1]
    assert any("your own summary" in n for n in out["notes"])


@pytest.mark.parametrize("summary", ["Engineer using C#/.NET and Vue.js.", "Engineer building React/Vue front ends.", "Engineer who uses Claude Code daily.",
                                     "Engineer building Django/Redis back ends."])
def test_summary_with_joined_or_multiword_skills_passes(latex, profile, cfg, summary):
    profile["skills"]["production"] += ["c#", ".net", "claude-code", "redis", "react"]
    assert jr.summary_problems(summary, profile, jr.layout("fullstack")["meta"], cfg) == []


def test_skills_are_only_reordered_and_keep_your_spelling(latex, profile, cfg, tmp_path):
    seen = []
    build(pick(skills_first=["vue.js", "claude-code", "postgresql"]), profile, cfg, tmp_path / "a", seen=seen)
    assert "{: Vue.js, PostgreSQL, Python, TypeScript, Django, Redis}" in seen[-1]
    assert r"\emph{Full Stack --- Vue.js, Django}" in seen[-1]
    meta = {"core": ["Django REST Framework", r"C\#", "C++"]}
    assert jr.own_skills(["django-rest-framework", "c#", "c++", "c"], meta) == ["Django REST Framework", "C#", "C++"]


def test_unknown_bullets_and_skills_are_left_out(latex, profile, cfg, tmp_path):
    seen = []
    out = build(pick(bullet_ids=["bookingapp-9", "bookingapp-2"], skills_first=["Kubernetes", "Redis"]),
                profile, cfg, tmp_path / "a", seen=seen)
    assert out["status"] == "used" and "Kubernetes" not in seen[-1] and "{: Redis, Python" in seen[-1]
    assert any("bookingapp-9" in n for n in out["notes"])
    out = build(pick(bullet_ids=["bookingapp-9"]), profile, cfg, tmp_path / "b")
    assert out["status"] == "rejected" and "no known bullets" in out["problems"][0]


def test_escapes_the_summary_and_rejects_unknown_resume(latex, profile, cfg, tmp_path):
    lay = jr.layout("fullstack")
    chosen = {"projects": ["bookingapp"], "bullets": {"example": ["example-1"], "bookingapp": ["bookingapp-1"]}}
    out = jr.render(lay, chosen, "I like R&D at 100% & more_stuff", [], rb.load_bank())
    assert r"R\&D at 100\% \& more\_stuff" in out
    out = jr.build("k1", "dotnet", pick(), profile, cfg, tmp_path)
    assert out["status"] == "rejected" and "no template" in out["problems"][0]


def test_long_lists_from_claude_are_cut_not_refused():
    t = pick(bullet_ids=[f"b-{n}" for n in range(60)], skills_first=[f"s{n}" for n in range(30)],
             projects=[f"p{n}" for n in range(30)])
    assert len(t.bullet_ids) == 30 and len(t.skills_first) == 8 and len(t.projects) == 8


@pytest.mark.skipif(not rb.compiler_path({}), reason="tectonic not installed")
def test_real_compile_is_one_page(latex, profile, cfg, tmp_path, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(rb, "LATEX_DIR", latex)
    monkeypatch.setattr(rb, "BULLETS", tmp_path / "bullets.yaml")
    monkeypatch.setattr(rb, "EXTRA", tmp_path / "none.yaml")
    out = jr.build("k1", "fullstack", pick(projects=["paperlens", "shelf"], bullet_ids=["shelf-1"]), profile, cfg,
                   tmp_path / "real")
    assert out["status"] == "used", out["problems"]
    assert rb.count_pages(open(out["pdf"], "rb").read()) == 1
    assert re.search(r"Resume\.pdf$", out["pdf"])
