"""Phase 3 end to end on fixtures: tailored resumes in the drafting stage, YC as a source."""
import json
import re
import shutil

import pytest

import main
from fetchers import yc_scraper
from pipeline import resume_builder as rb
from tests.conftest import FIXTURES, NOW, ROOT
from tests.test_phase2_pipeline import env, live_google, run  # noqa: F401  (fixtures/helpers)
from tests.test_pipeline import FakeClaude, fixture_fetchers


@pytest.fixture
def templates(env, tmp_path, profile, monkeypatch):
    d = tmp_path / "latex"
    d.mkdir()
    shutil.copy(FIXTURES / "resume_fixture.tex", d / "fullstack.tex")
    monkeypatch.setattr(rb, "LATEX_DIR", d)
    monkeypatch.setattr(rb, "BULLETS", tmp_path / "bullets.yaml")
    rb.build_templates(profile=profile)
    profile["resumes"]["fde"].pop("file")          # as in real life: forward deployed jobs start from fullstack
    return d


def fake_compiler(monkeypatch, pages=1):
    monkeypatch.setattr(rb, "compiler_path", lambda cfg: "fake")

    def compile_fn(tex, out_dir, compiler, filename, timeout=300):
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "resume.tex").write_text(tex, encoding="utf-8")
        pdf = out_dir / filename
        pdf.write_bytes(b"%PDF " + b"/Type /Page\n" * pages)
        return pdf, ""
    monkeypatch.setattr(rb, "compile_tex", compile_fn)


def portal_links(google):
    """{job_key: resume cell} of the Applications tab."""
    from outputs import sheets_tracker as st
    col = st.HEADERS[st.APPS].index("Resume")
    return {r[0]: r[col] for r in google["sheets"].tabs[st.APPS][1:]}


@pytest.mark.parametrize("fit", [85, 75])          # any fit that gets outreach, not only top matches
def test_built_resume_is_attached_and_linked(env, templates, monkeypatch, fit):
    conn = env[0]
    fake_compiler(monkeypatch)
    google = live_google()
    claude = FakeClaude(fit=fit)
    result = run(env, claude, live=True, google=google)
    prompt = claude.draft_prompts[0]
    assert re.search(r"^tailor: yes$", prompt, re.M) and "BULLET BANK" in prompt
    assert re.search(r"^angle: fde$", prompt, re.M)
    rows = conn.execute("SELECT * FROM tailored_resumes").fetchall()
    assert rows and all(r["status"] == "used" for r in rows), [r["problems"] for r in rows]
    paths = {r["job_key"]: r["pdf_path"] for r in rows}
    apps = conn.execute("SELECT * FROM applications").fetchall()
    assert {a["outreach_type"] for a in apps} == {"direct_email", "application_brief"}
    for app in apps:                                # the email draft carries the built PDF, not the standard one
        assert app["resume_pdf_path"] == paths[app["job_key"]] and app["resume_pdf_path"].endswith("Resume.pdf")
    kits = [a for a in apps if a["outreach_type"] == "application_brief"]
    assert len(google["sheets"].uploads) == len(kits)          # emails have it attached already
    assert set(google["sheets"].uploads) == {"Alex_Example_Resume.pdf"}    # the usual name, never the company's
    for key, cell in portal_links(google).items():
        assert "built for this job" in cell and "drive.test/built" in cell
    from outputs import digest
    notes = [c["item"]["resume_note"] for c in result["outreach"]["created"] if c["item"]["route"] != "network"]
    assert notes and all(n == "Resume built for this job: Leads with Django work" for n in notes)
    ctx = {"date": "2026-10-24", "live": True, "outreach": result["outreach"]}
    assert "Resume built for this job: Leads with Django work" in digest.render_digest(ctx)
    html = digest.render_digest_html(ctx)
    assert "Leads with Django work" in html and "https://drive.test/built" in html
    # a recreated tracker still links the built resume
    from outputs import sheets_tracker as st
    links = {r["resume_key"]: r["link"] for r in conn.execute("SELECT * FROM drive_files")}
    rebuilt = [row for tab, _, row in st.rebuild_rows(conn, links) if tab == st.APPS]
    assert rebuilt and all("drive.test/built" in row[st.HEADERS[st.APPS].index("Resume")] for row in rebuilt)
    # ...and update-resumes leaves it alone
    assert main.update_resumes(conn, env[2], google["sheets"], NOW) == "Updated on Drive: none."


def test_drive_upload_failure_keeps_the_application(env, templates, monkeypatch):
    fake_compiler(monkeypatch)
    google = live_google()
    google["resume_links"] = {"fullstack": "https://drive.test/standard"}
    monkeypatch.setattr(google["sheets"], "upload_pdf", lambda *a: 1 / 0)
    result = run(env, FakeClaude(), live=True, google=google)
    assert result["outreach"]["kits_created"] and any("not uploaded to Drive" in e for e in result["outreach"]["errors"])
    for cell in portal_links(google).values():      # no link beats a link to the wrong resume
        assert "standard" not in cell and "built for this job" in cell


def test_standard_resume_when_claude_says_it_is_enough(env, templates, monkeypatch):
    fake_compiler(monkeypatch)
    claude = FakeClaude()
    claude.tailor_summary = None
    result = run(env, claude, live=True, google=live_google())
    assert env[0].execute("SELECT COUNT(*) FROM tailored_resumes").fetchone()[0] == 0
    assert all(c["item"]["resume_note"] == "Your fullstack resume: Already leads with Django work"
               for c in result["outreach"]["created"] if c["item"]["route"] != "network")


def test_two_page_resume_rejected_standard_pdf_used(env, templates, monkeypatch):
    fake_compiler(monkeypatch, pages=2)
    result = run(env, FakeClaude(), live=True, google=live_google())
    rows = env[0].execute("SELECT problems FROM tailored_resumes").fetchall()
    assert rows and all("2 pages" in r["problems"] for r in rows)
    standard = {a["resume_pdf_path"] for a in env[0].execute("SELECT resume_pdf_path FROM applications")}
    assert standard and not any("Resume.pdf" in (p or "") for p in standard)
    assert any("building one failed: 2 pages" in c["item"].get("resume_note", "") for c in result["outreach"]["created"])


def test_switched_off_in_config(env, templates, monkeypatch):
    env[1]["tailoring"]["enabled"] = False
    claude = FakeClaude()
    run(env, claude, live=True, google=live_google())
    assert not re.search(r"^tailor: yes$", claude.draft_prompts[0], re.M)
    assert env[0].execute("SELECT COUNT(*) FROM tailored_resumes").fetchone()[0] == 0


def test_forward_deployed_job_without_its_own_pdf_keeps_the_angle(profile, cfg, templates):
    from pipeline import drafter
    job = {"job_key": "k1", "outreach_type": "direct_email", "bucket": "eligible", "resume_key": "fullstack",
           "company": "Acme", "title": "Forward Deployed Engineer", "tailor": True, "angle": "fde"}
    prompt = drafter.build_prompt([job], profile, cfg)
    assert "\nangle: fde\n" in prompt and "[angle fde]\nFull-stack engineer who works directly with client teams." in prompt
    del job["angle"]
    assert "[angle fde]" not in drafter.build_prompt([job], profile, cfg)


def test_yc_jobs_flow_through_gate_and_founders_route_to_network(env, tmp_path, monkeypatch):
    conn, cfg, profile, reports = env
    monkeypatch.delenv("YC_ENABLED", raising=False)
    sel_path = tmp_path / "yc_selectors.yaml"
    shutil.copy(ROOT / "config" / "yc_selectors.yaml", sel_path)
    from tests.test_yc_scraper import Http, pages
    info_holder = {}

    def yc():
        def no_claude(*a, **k):
            raise AssertionError("the real Claude CLI must never be called in tests")
        raws, info = yc_scraper.fetch(conn, Http(), NOW, cfg=cfg, load_page=pages(), claude=no_claude,
                                      selectors_path=sel_path)
        info_holder["yc"] = info
        return raws
    result = main.run_pipeline(conn, cfg, profile, now=NOW, fetchers={"yc": yc}, claude=FakeClaude(),
                               http=None, report_dir=reports, check_claude=None, source_info=info_holder)
    assert result["counts"]["fetched_yc"] == 15
    assert info_holder["yc"]["status"] == "healthy"
    blue = conn.execute("SELECT * FROM jobs WHERE company_norm='bluecargo'").fetchone()
    # 24 days old -> stale even though the tool first saw it today
    assert (blue["eligibility"], blue["eligibility_reason"]) == ("ineligible", "stale")
    shortkit = conn.execute("SELECT * FROM jobs WHERE company_norm='shortkit'").fetchone()
    assert shortkit["eligibility"] == "ineligible" and shortkit["eligibility_reason"] == "stale"   # 23 days
    hy = conn.execute("SELECT * FROM jobs WHERE company_norm='hylight'").fetchone()
    assert (hy["eligibility"], hy["bucket"]) == ("stretch", "us_auth_stretch")   # 5 days, US visa only
    assert hy["route"] in ("network", "skipped")
