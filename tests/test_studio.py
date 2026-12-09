"""Resume studio core (spec 11b): projects library, polishing, drafts, sessions, approval.
Fake data only; Claude and Tectonic are faked unless Tectonic is installed (last test)."""
import re
import shutil

import pytest

from pipeline import claude_cli, studio_usage, tailor
from pipeline import projects_library as plib
from pipeline import resume_builder as rb
from schemas.ai_output import PolishedProject, StudioPick
from tests.conftest import FIXTURES, NOW


@pytest.fixture
def latex(tmp_path, profile, monkeypatch):
    d = tmp_path / "latex"
    d.mkdir()
    shutil.copy(FIXTURES / "resume_fixture.tex", d / "fullstack.tex")
    bullets = tmp_path / "bullets.yaml"
    rb.build_templates(d, bullets, profile)
    monkeypatch.setattr(rb, "LATEX_DIR", d)
    monkeypatch.setattr(rb, "BULLETS", bullets)
    return d


def fake_run(*answers):
    """Claude stand-in: returns the given answers in order and records each prompt."""
    calls = []

    def run(prompt, model, schema, retries=1, timeout=600, effort=None):
        calls.append({"prompt": prompt, "model": model, "effort": effort})
        answer = answers[min(len(calls), len(answers)) - 1]
        return schema.model_validate(answer), {"model": model, "attempts": 1,
                                               "calls": [{"usage": {"input_tokens": 1000, "output_tokens": 200}}]}
    run.calls = calls
    return run


def fake_compile(pages=1):
    def compile_fn(tex, out_dir, compiler, filename):
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "resume.tex").write_text(tex, encoding="utf-8")
        pdf = out_dir / filename
        pdf.write_bytes(b"%PDF " + b"/Type /Page\n" * pages + b"/Type /Pages")
        return pdf, ""
    return compile_fn


DOTNET = {"name": "Inventory API", "label": ".NET", "role": "Backend Developer",
          "stack": ["C#", "ASP.NET Core", "Azure"], "bullets": ["Built an **ASP.NET Core** API for stock levels."]}


# ---------------------------------------------------------------- LaTeX helpers

def test_markup_to_latex_escapes_and_bolds():
    assert rb.markup_to_latex("C# & **Redis** at 100%_x") == r"C\# \& \textbf{Redis} at 100\%\_x"
    assert rb.markup_to_latex("a **b") == "a **b"                 # unmatched ** stays literal


def test_latex_to_markup_round_trips_your_bullets():
    assert rb.latex_to_markup(r"Cut \textbf{latency} by 30\% with \href{https://x.test}{Redis}") == \
        "Cut **latency** by 30% with Redis"


# ---------------------------------------------------------------- library

def test_seed_imports_projects_from_your_tex(latex):
    added = plib.seed_from_templates(latex)
    lib = plib.load()
    assert added == ["bookingapp"]
    p = lib["bookingapp"]
    assert p["link"] == "https://example.com/" and p["role"] == "Full Stack"
    assert p["stack"] == ["Vue.js", "Django"]
    assert p["bullets"][1] == {"text": "Cut API latency by 30% with Redis caching.",
                               "latex": r"Cut API latency by 30\% with Redis caching."}
    assert p["imported_from"] == ["fullstack"]
    assert plib.seed_from_templates(latex) == []                  # second run adds nothing


def test_each_resume_keeps_its_own_version_of_a_project(latex, profile):
    text = (FIXTURES / "resume_fixture.tex").read_text(encoding="utf-8")
    other = text.replace(r"Full Stack | Vue.js, Django", r"Backend | .NET, C\#") \
                .replace(r"\section{Experience}", "\\section{Experience}\n\\resumeSubHeadingListStart\n"
                         "  \\resumeProjectHeading{\\textbf{ClientPortal} $|$ \\emph{Work}}{}\n"
                         "\\resumeSubHeadingListEnd")
    (latex / "dotnet.tex").write_text(other, encoding="utf-8")
    (latex / "same.tex").write_text(text, encoding="utf-8")
    rb.build_templates(latex, rb.BULLETS, profile)
    # files are read alphabetically: dotnet.tex's version gets the plain id
    assert plib.seed_from_templates(latex) == ["bookingapp", "bookingapp-fullstack"]
    lib = plib.load()
    assert "clientportal" not in lib                               # only the projects section is imported
    assert lib["bookingapp"]["stack"] == [".NET", "C#"]
    assert lib["bookingapp-fullstack"]["imported_from"] == ["fullstack", "same"]
    assert [p["id"] for p in tailor.default_draft("dotnet")["projects"]] == ["bookingapp"]
    assert [p["id"] for p in tailor.default_draft("same")["projects"]] == ["bookingapp-fullstack"]


def test_save_refuses_placeholders_and_keeps_a_backup(tmp_path):
    entry = dict(DOTNET, bullets=["Served [? users] a day."])
    with pytest.raises(ValueError, match=r"\[\? users\]"):
        plib.save_project(entry)
    pid = plib.save_project(DOTNET)
    assert pid == "inventory-api" and plib.load()[pid]["bullets"] == [{"text": DOTNET["bullets"][0]}]
    assert plib.save_project(DOTNET) == "inventory-api-2"          # same name: a new id, not an overwrite
    assert plib.PROJECTS.with_name("projects.yaml.bak").exists()
    assert plib.labels(plib.load()) == [".NET"]


def test_rank_puts_the_dotnet_project_first(cfg):
    projects = {"vue": {"name": "Booking", "stack": ["Vue.js", "Django"], "bullets": ["x"]},
                "inv": {"name": "Inventory API", "label": ".NET", "stack": ["C#", "ASP.NET Core", "Azure"],
                        "bullets": ["y"]}}
    ranked = plib.rank("Senior .NET engineer: C#, ASP.NET Core and Azure Functions.", projects, cfg)
    assert [r["id"] for r in ranked] == ["inv", "vue"]
    assert ranked[0]["score"] > 0 and "c#" in ranked[0]["matched"]


def test_project_heading_matches_your_template_style():
    out = plib.project_latex(dict(DOTNET, link="https://x.test/a#b", dates="2024"),
                             [{"text": "Built **it** for 5% of C#"}])
    assert out.splitlines()[0].strip() == (r"\resumeProjectHeading{\textbf{\href{https://x.test/a\#b}{Inventory API}}"
                                           r" $|$ \emph{Backend Developer | C\#, ASP.NET Core, Azure}}{2024}")
    assert r"\resumeItem{Built \textbf{it} for 5\% of C\#}" in out


# ---------------------------------------------------------------- polishing

NOTES = "built inventory api in dotnet core with sql server for a warehouse, cut stock checks from 2 days"


def test_polish_drops_unmentioned_stack_and_unknown_numbers(cfg):
    run = fake_run({"name": "Warehouse Inventory API", "one_liner": "Stock API.", "label": ".NET",
                    "role": "Backend Developer", "stack": ["ASP.NET Core", "SQL Server", "Kubernetes"],
                    "bullets": ["Built an ASP.NET Core API on SQL Server.",
                                "Cut stock checks from 2 days to 40% less time."]})
    out = plib.polish(NOTES, cfg, link="https://x.test", run=run, now=NOW)
    p = out["project"]
    assert p["stack"] == ["ASP.NET Core", "SQL Server"]
    assert p["bullets"][1]["text"] == "Cut stock checks from 2 days to [?]% less time."
    assert any("Kubernetes" in n for n in out["notes"]) and any("40" in n for n in out["notes"])
    assert p["notes"] == NOTES and p["link"] == "https://x.test" and p["polished_at"] == "2026-10-24"
    assert run.calls[0]["model"] == "haiku" and run.calls[0]["effort"] is None
    assert "<notes>\n" + NOTES in run.calls[0]["prompt"]
    with pytest.raises(ValueError, match="placeholders"):
        plib.save_project(p)                                       # [?] left: can't be stored


def test_polish_retries_once_when_bullets_name_new_technology(cfg):
    bad = {"name": "Inventory API", "stack": ["ASP.NET Core"], "bullets": ["Built it on Kubernetes.", "Used SQL Server."]}
    good = {"name": "Inventory API", "stack": ["ASP.NET Core"], "bullets": ["Built it in ASP.NET Core."]}
    run = fake_run(bad, good)
    out = plib.polish(NOTES, cfg, run=run, now=NOW)
    assert len(run.calls) == 2 and "kubernetes" in run.calls[1]["prompt"].lower()
    assert out["project"]["bullets"] == [{"text": "Built it in ASP.NET Core."}]

    run = fake_run(bad, bad)                                        # still wrong: that bullet is removed
    out = plib.polish(NOTES, cfg, run=run, now=NOW)
    assert out["project"]["bullets"] == [{"text": "Used SQL Server."}]


# ---------------------------------------------------------------- drafts

def test_studio_template_swaps_the_projects_section(latex):
    st = tailor.studio_template("fullstack")
    assert "%%PROJECTS_SECTION%%" in st["template"] and "BookingApp" not in st["template"]
    assert st["project_sids"] == ["bookingapp"] and st["section_head"] == r"\section{Notable Projects}"


def test_default_draft_renders_like_your_resume(latex):
    plib.seed_from_templates(latex)
    draft = tailor.default_draft("fullstack")
    assert [p["id"] for p in draft["projects"]] == ["bookingapp"]
    tex = tailor.render_draft(draft)
    assert r"\href{https://example.com/}{BookingApp}" in tex and r"Cut API latency by 30\% with Redis caching." in tex
    assert "Shipped features for 5 client projects." in tex and not re.search(r"%%[A-Z_]+(:w+)?%%", tex)
    assert "{: Python, TypeScript, Vue.js, Django, PostgreSQL, Redis}" in tex


def test_render_uses_your_edits_and_drops_empty_lists(latex):
    plib.seed_from_templates(latex)
    plib.save_project(DOTNET)
    draft = tailor.default_draft("fullstack")
    exp = draft["sections"]["example"]
    exp[0]["text"] = "Shipped **12** features & more"               # your edit: unchecked
    exp[1]["included"] = False
    draft["projects"] = [tailor.project_ref("inventory-api", plib.load())]
    draft["skills"] = ["C#", "Python"]
    tex = tailor.render_draft(draft)
    assert r"Shipped \textbf{12} features \& more" in tex and "Worked with Django" not in tex
    assert "Inventory API" in tex and "BookingApp" not in tex
    assert r"{: C\#, Python}" in tex

    for item in exp:
        item["included"] = False
    draft["projects"] = []
    tex = tailor.render_draft(draft)
    assert "Notable Projects" not in tex                             # no projects: no empty section
    assert r"\resumeItemListStart" not in tex.split(r"\begin{document}")[1].split("Technical Skills")[0]


# ---------------------------------------------------------------- Claude's starting point

PICK = {"resume_key": "fullstack", "summary": "Backend engineer building ASP.NET Core APIs and Django apps.",
        "skills_first": ["C#", "Django", "Kubernetes"], "bullet_ids": ["example-2", "nope-1"],
        "project_ids": ["inventory-api", "made-up"], "covered": ["ASP.NET Core"], "missing": ["Kubernetes"],
        "reason": "Backend role."}


def test_generate_keeps_claude_inside_your_material(latex, cfg, profile):
    plib.seed_from_templates(latex)
    plib.save_project(DOTNET)
    run = fake_run(PICK)
    out = tailor.generate("We need C# / ASP.NET Core and Kubernetes.\nBenefits:\nfree lunch", cfg, profile,
                          run=run, now=NOW)
    d = out["draft"]
    assert [i["bank_id"] for i in d["sections"]["example"]] == ["example-2", "example-1"]
    assert [i["included"] for i in d["sections"]["example"]] == [True, False]
    assert [p["id"] for p in d["projects"]] == ["inventory-api"]
    assert d["skills"][:2] == ["C#", "Django"] and "Kubernetes" not in d["skills"]
    assert d["summary"]["text"] == PICK["summary"]
    assert any("nope-1" in n for n in out["notes"]) and any("made-up" in n for n in out["notes"])
    assert out["match"]["missing"] == ["Kubernetes"]
    assert "free lunch" not in run.calls[0]["prompt"]                # benefits trimmed
    assert "inventory-api [.NET]" in run.calls[0]["prompt"]
    assert run.calls[0]["model"] == "sonnet" and run.calls[0]["effort"] == "medium"


def test_generate_with_jd_additions_on_keeps_their_skills(latex, cfg, profile):
    cfg["studio"]["allow_jd_additions"] = True
    plib.seed_from_templates(latex)
    plib.save_project(DOTNET)
    out = tailor.generate("C# and Kubernetes", cfg, profile, run=fake_run(PICK), now=NOW)
    assert "Kubernetes" in out["draft"]["skills"]


def test_invented_summary_is_retried_then_replaced_by_yours(latex, cfg, profile):
    plib.seed_from_templates(latex)
    bad = dict(PICK, summary="Engineer who cut costs by 65% with Kubernetes.")
    run = fake_run(bad, bad)
    out = tailor.generate("Kubernetes job", cfg, profile, run=run, now=NOW)
    assert len(run.calls) == 2 and "65" in run.calls[1]["prompt"]
    assert out["draft"]["summary"]["text"].startswith("Full-stack engineer with 3+ years")
    assert any("kept your own summary" in n for n in out["notes"])


def test_daily_cap_stops_claude_calls(latex, cfg, profile):
    cfg["studio"]["max_claude_calls_per_day"] = 1
    plib.seed_from_templates(latex)
    tailor.generate("Django job", cfg, profile, run=fake_run(PICK), now=NOW)
    assert studio_usage.today(NOW) == {"calls": 1, "input_tokens": 1000, "output_tokens": 200}
    with pytest.raises(studio_usage.StudioLimit):
        tailor.generate("Django job", cfg, profile, run=fake_run(PICK), now=NOW)


def test_failed_claude_call_still_counts(cfg):
    def failing(*a, **k):
        err = claude_cli.ClaudeError("boom")
        err.usage = {"attempts": 2, "calls": []}
        raise err
    with pytest.raises(claude_cli.ClaudeError):
        studio_usage.call("x", StudioPick, cfg, run=failing, now=NOW)
    assert studio_usage.today(NOW)["calls"] == 2


def test_trim_jd_drops_benefits_and_eeo():
    jd = ("Backend Engineer\nWe build logistics software.\nRequirements:\n- Python\n- PostgreSQL\n"
          "Benefits:\n- Free lunch\n- Gym\nResponsibilities:\n- Ship APIs\n"
          "We are an equal opportunity employer and hire without regard to race.")
    out = tailor.trim_jd(jd, 5000)
    assert "Python" in out and "Ship APIs" in out
    assert "lunch" not in out and "equal opportunity" not in out


# ---------------------------------------------------------------- sessions and approval

def test_session_flow_draft_review_approve_reopen(latex, cfg, profile):
    plib.seed_from_templates(latex)
    s = tailor.new_session("Django and Vue job", cfg, profile, company="Acme Co", title="Engineer",
                           run=fake_run(PICK), compile_fn=fake_compile(), now=NOW)
    assert s["id"] == "2026-10-24-acme-co" and s["status"] == "draft"
    assert s["versions"][0]["pdf"] == "v1/resume.pdf" and s["versions"][0]["pages"] == 1
    assert tailor.load_session(s["id"])["versions"][0]["n"] == 1

    draft = s["draft"]
    draft["summary"]["text"] = "My own words, 99 projects, Rust."    # unchecked
    tailor.update_draft(s, draft)
    with pytest.raises(tailor.StudioError, match="recompile"):
        tailor.to_review(s)
    tailor.compile_version(s, cfg, compile_fn=fake_compile())
    tailor.to_review(s)
    with pytest.raises(tailor.StudioError, match="reopen"):
        tailor.update_draft(s, draft)
    tailor.approve(s, cfg)
    final = tailor.session_dir(s["id"]) / "final" / cfg["outreach"]["attachment_filename"]
    assert final.exists() and s["approved"]["version"] == 2 and s["status"] == "approved"

    tailor.back_to_draft(s)                                           # reopen: the approved file stays
    assert s["status"] == "draft" and final.exists()
    tailor.restore_version(s, 1)
    assert s["draft"] == s["versions"][0]["draft"]

    again = tailor.new_session("x", cfg, profile, company="Acme Co", run=fake_run(PICK),
                               compile_fn=fake_compile(), now=NOW)
    assert again["id"] == "2026-10-24-acme-co-2"
    assert [x["id"] for x in tailor.list_sessions()][0] in {s["id"], again["id"]}


def test_compile_error_is_kept_and_last_good_pdf_stays(latex, cfg, profile):
    plib.seed_from_templates(latex)
    s = tailor.new_session("job", cfg, profile, company="A", run=fake_run(PICK), compile_fn=fake_compile(),
                           now=NOW)

    def broken(tex, out_dir, compiler, filename):
        return None, "! Undefined control sequence"
    v = tailor.compile_version(s, cfg, compile_fn=broken)
    assert v["error"] == "! Undefined control sequence" and tailor.latest_good(s)["n"] == 1
    with pytest.raises(tailor.StudioError):
        tailor.to_review(s)


def test_bad_session_id_is_refused():
    with pytest.raises(tailor.StudioError):
        tailor.session_dir("../../etc")


@pytest.mark.skipif(not rb.compiler_path({}), reason="tectonic not installed")
def test_real_compile_of_a_studio_draft(latex, cfg, profile):
    plib.seed_from_templates(latex)
    plib.save_project(DOTNET)
    s = tailor.new_session("C# and Django", cfg, profile, company="Real", run=fake_run(PICK), now=NOW)
    v = s["versions"][0]
    assert v["error"] is None and v["pages"] == 1, v
