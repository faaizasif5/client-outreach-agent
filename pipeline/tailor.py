"""Resume studio core (spec section 11b): a manual tool. You paste a job description, Claude picks
a starting point from your own material, you edit, compile and approve. No outreach rows, caps,
one-company rule or Gmail: it only writes applications/manual/<session>/.

Your own text is never checked. Claude's picks are: unknown bullet or project IDs are dropped, and
a skill, technology or number that isn't in your material is dropped too (unless
studio.allow_jd_additions is on). Nothing Claude returns is final: a session becomes final only
when you approve a compiled version.

Session folder: session.json, v1/resume.tex + v1/resume.pdf, v2/..., final/<resume_filename>."""
import copy
import json
import re
import shutil
import threading
from datetime import datetime, timezone
from pathlib import Path

from pipeline import claude_cli
from pipeline import projects_library as plib
from pipeline import resume_builder as rb
from pipeline import stack, studio_usage
from schemas.ai_output import StudioPick

ROOT = Path(__file__).resolve().parent.parent
MANUAL_DIR = ROOT / "applications" / "manual"
TAILOR_PROMPT = ROOT / "prompts" / "tailor.md"
STATUSES = ("draft", "review", "approved")
_COMPILE_LOCK = threading.Lock()   # one Tectonic run at a time (the studio server is threaded)

DROP_HEADINGS = re.compile(r"^\W*(benefits|perks|what we offer|why (you'll love )?(join|work)|compensation|"
                           r"equal (employment )?opportunit|eeo|about (us|the company|the team)|who we are|"
                           r"our (values|culture|mission)|diversity)", re.I)
KEEP_HEADINGS = re.compile(r"^\W*(requirements|qualifications|responsibilities|what you('ll| will)|you (will|have|bring)|"
                           r"about (the|this) (role|job|position)|the role|nice to have|preferred|must have|skills|"
                           r"tech stack|our stack|what we're looking for|who you are)", re.I)
EEO_LINE = re.compile(r"equal opportunity|without regard to|protected veteran|reasonable accommodation", re.I)


class StudioError(Exception):
    pass


def _now(now: datetime | None) -> datetime:
    return now or datetime.now(timezone.utc)


# ---------------------------------------------------------------- job description

def trim_jd(text: str, limit: int) -> str:
    """Drop benefits / about-us / EEO sections; keep requirements and responsibilities."""
    kept, skipping = [], False
    for line in (text or "").splitlines():
        s = line.strip()
        is_heading = 0 < len(s) <= 70 and (s.endswith(":") or s.isupper() or s.startswith("#")
                                            or bool(DROP_HEADINGS.match(s)) or bool(KEEP_HEADINGS.match(s)))
        if is_heading:
            skipping = bool(DROP_HEADINGS.match(s.lstrip("#* ")))
        if skipping or EEO_LINE.search(s):
            continue
        kept.append(line.rstrip())
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
    return out[:limit]


# ---------------------------------------------------------------- templates

def resume_options(latex_dir: Path | None = None) -> list[str]:
    latex_dir = latex_dir or rb.LATEX_DIR
    return sorted(p.name[:-len(".tex.tmpl")] for p in latex_dir.glob("*.tex.tmpl") if rb.available(
        p.name[:-len(".tex.tmpl")], latex_dir))


def studio_template(key: str, latex_dir: Path | None = None) -> dict:
    """The pipeline's template with its projects section swapped for %%PROJECTS_SECTION%%.
    {'template', 'section_head', 'project_sids', 'meta'}; section_head is None without a projects section."""
    latex_dir = latex_dir or rb.LATEX_DIR
    if not rb.available(key, latex_dir):
        raise StudioError(f"no resume template '{key}' (run resume_builder.build_templates)")
    tmpl = (latex_dir / f"{key}.tex.tmpl").read_text(encoding="utf-8")
    meta = json.loads((latex_dir / f"{key}.meta.json").read_text(encoding="utf-8"))
    m = plib.PROJECT_SECTION.search(tmpl)
    if not m:
        return {"template": tmpl, "section_head": None, "project_sids": [], "meta": meta}
    end = tmpl.find(r"\resumeSubHeadingListEnd", m.end())
    if end == -1:
        raise StudioError(f"{key}: projects section has no \\resumeSubHeadingListEnd")
    inner = tmpl[m.end():end]
    head = tmpl[m.start():m.end() - len(r"\resumeSubHeadingListStart")].rstrip()
    out = tmpl[:m.start()] + "%%PROJECTS_SECTION%%" + tmpl[end + len(r"\resumeSubHeadingListEnd"):]
    return {"template": out, "section_head": head, "project_sids": re.findall(r"%%BULLETS:(\w+)%%", inner),
            "meta": meta}


# ---------------------------------------------------------------- drafts

def _item(latex: str, included: bool = True, bank_id: str | None = None) -> dict:
    out = {"text": rb.latex_to_markup(latex), "latex": latex, "included": included}
    if bank_id:
        out["bank_id"] = bank_id
    return out


def default_draft(key: str, latex_dir: Path | None = None, bank: dict | None = None,
                  projects: dict | None = None) -> dict:
    """The base resume as it is: its summary, bullets, skills and the projects it already shows."""
    st = studio_template(key, latex_dir)
    bank = bank if bank is not None else rb.load_bank()
    projects = projects if projects is not None else plib.load()
    meta = st["meta"]
    sections = {sid: [_item(bank[b]["text"], True, b) for b in ids if b in bank]
                for sid, ids in meta["defaults"].items() if sid not in st["project_sids"]}
    shown = []   # template section ids are resume_builder._slug(project name); prefer this resume's own version
    for sid in st["project_sids"]:
        same = [pid for pid, p in projects.items() if rb._slug(p.get("name", "")) == sid]
        own = [pid for pid in same if key in (projects[pid].get("imported_from") or [])]
        if own or same:
            shown.append((own or same)[0])
    return {"resume_key": key,
            "summary": _item(meta["summary"]),
            "skills": [rb.latex_to_markup(s) for s in meta["core"]],
            "sections": sections,
            "projects": [project_ref(pid, projects) for pid in shown]}


def project_ref(pid: str, projects: dict) -> dict:
    """A project on this resume: its bullets are copied, so rewording them here doesn't change the library."""
    p = projects[pid]
    return {"id": pid, "included": True,
            "bullets": [{**plib._bullet(b), "included": True} for b in p.get("bullets") or []]}


def render_draft(draft: dict, latex_dir: Path | None = None, projects: dict | None = None) -> str:
    st = studio_template(draft["resume_key"], latex_dir)
    projects = projects if projects is not None else plib.load()
    tex = st["template"].replace("%%SUMMARY%%", plib.item_latex(draft["summary"]))
    for sid in re.findall(r"%%BULLETS:(\w+)%%", tex):
        items = [i for i in draft["sections"].get(sid, []) if i.get("included", True) and i.get("text", "").strip()]
        block = re.compile(r"\\resumeItemListStart\s*%%BULLETS:" + sid + r"%%\s*\\resumeItemListEnd")
        if items:
            body = "\\resumeItemListStart\n" + "\n".join(
                f"    \\resumeItem{{{plib.item_latex(i)}}}" for i in items) + "\n  \\resumeItemListEnd"
            tex = block.sub(lambda m: body, tex)
        else:   # an empty itemize doesn't compile: drop the list, keep the heading
            tex = block.sub("", tex)
    chosen = [r for r in draft.get("projects") or [] if r.get("included", True) and r["id"] in projects]
    if st["section_head"] and chosen:
        blocks = [plib.project_latex(projects[r["id"]], [b for b in r.get("bullets") or []
                                                         if b.get("included", True) and b.get("text", "").strip()])
                  for r in chosen]
        section = st["section_head"] + "\n\\resumeSubHeadingListStart\n" + "\n".join(blocks) + "\n\\resumeSubHeadingListEnd"
    else:
        section = ""
    tex = tex.replace("%%PROJECTS_SECTION%%", section)
    skills = [s for s in draft.get("skills") or [] if s.strip()]
    return tex.replace("%%SKILLS_CORE%%", ", ".join(rb.markup_to_latex(s) for s in skills))


# ---------------------------------------------------------------- Claude's starting point

def _material_text(profile: dict, projects: dict, bank: dict, metas: list[dict]) -> str:
    from pipeline.drafter import _profile_text
    parts = [_profile_text(profile)]
    parts += [p.get("notes", "") + " " + " ".join(p.get("stack") or []) + " " +
              " ".join(b.get("text", "") if isinstance(b, dict) else b for b in p.get("bullets") or [])
              for p in projects.values()]
    parts += [b.get("plain", "") for b in bank.values()]
    parts += [rb.latex_to_markup(m["summary"]) + " " + " ".join(m["core"]) for m in metas]
    return " ".join(parts)


def _allowed_skill(skill: str, material: str, cfg: dict) -> bool:
    return plib.supported(skill, material, cfg)


def summary_problems(summary: str, material: str, cfg: dict) -> list[str]:
    numbers = set(plib.NUMBER.findall(material))
    have = set(stack.extract(material, cfg))
    out = [f"number not in your material: {n}" for n in plib.NUMBER.findall(summary) if n not in numbers]
    out += [f"technology not in your material: {t}" for t in stack.extract(summary, cfg) if t not in have]
    return out


def build_prompt(jd: str, options: list[str], fixed_key: str | None, shortlist: list[dict], projects: dict,
                 bank: dict, profile: dict, cfg: dict, latex_dir: Path | None, feedback: str = "") -> str:
    lines = []
    for key in options:
        st = studio_template(key, latex_dir)
        meta = st["meta"]
        lines.append(f"[resume {key}]\n  summary: {rb.latex_to_markup(meta['summary'])}\n"
                     f"  skills: {', '.join(rb.latex_to_markup(s) for s in meta['core'])}")
        for sid in meta["defaults"]:
            if sid in st["project_sids"]:
                continue
            for bid, b in bank.items():
                if b["section"] == sid:
                    lines.append(f"  {bid} [{sid}]: {b['plain']}")
    proj = []
    for r in shortlist:
        p = projects[r["id"]]
        proj.append(f"  {r['id']} [{p.get('label') or 'no label'}] {p.get('name')}: {', '.join(p.get('stack') or [])}"
                    f" | matches the job on: {', '.join(r['matched']) or 'nothing specific'}\n"
                    + "\n".join(f"    - {b.get('text', '')}" for b in p.get("bullets") or []))
    skills = profile.get("skills") or {}
    skill_lines = "\n".join(f"  {tier}: {', '.join(v or [])}" for tier, v in skills.items())
    jd_stack = stack.match(jd, profile, cfg)
    choose = (f"Use resume_key \"{fixed_key}\"." if fixed_key
              else f"Pick resume_key from: {', '.join(options)}.")
    return (TAILOR_PROMPT.read_text(encoding="utf-8")
            .replace("%%CHOOSE%%", choose)
            .replace("%%RESUMES%%", "\n".join(lines))
            .replace("%%PROJECTS%%", "\n".join(proj) or "  (none)")
            .replace("%%SKILLS%%", skill_lines or "  (none)")
            .replace("%%ADDITIONS%%", "may" if cfg["studio"].get("allow_jd_additions") else "must not")
            .replace("%%STACK%%", jd_stack.summary() or "(none detected)")
            .replace("%%JOB%%", jd)
            .replace("%%FEEDBACK%%", feedback))


def draft_from_pick(pick: StudioPick, key: str, shortlist_ids: list[str], projects: dict, bank: dict,
                    material: str, cfg: dict, latex_dir: Path | None) -> tuple[dict, list[str]]:
    """Code builds the draft from Claude's picks; anything outside your material is dropped."""
    notes = []
    draft = default_draft(key, latex_dir, bank, projects)
    st = studio_template(key, latex_dir)
    picked: dict[str, list[str]] = {}
    for bid in pick.bullet_ids:
        b = bank.get(bid)
        if not b or b["section"] not in draft["sections"]:
            notes.append(f"ignored unknown bullet {bid}")
            continue
        if bid not in picked.setdefault(b["section"], []):
            picked[b["section"]].append(bid)
    for sid, ids in picked.items():   # a section Claude touched: its picks first, the rest greyed out
        rest = [b for b in st["meta"]["defaults"].get(sid, []) if b not in ids]
        rest += [bid for bid, b in bank.items() if b["section"] == sid and bid not in ids and bid not in rest]
        draft["sections"][sid] = [_item(bank[b]["text"], True, b) for b in ids] + \
                                 [_item(bank[b]["text"], False, b) for b in rest]
    chosen = [pid for pid in pick.project_ids if pid in shortlist_ids and pid in projects]
    notes += [f"ignored unknown project {pid}" for pid in pick.project_ids if pid not in chosen]
    if chosen:
        draft["projects"] = [project_ref(pid, projects) for pid in chosen[:int(cfg["studio"]["max_projects"])]]
    allow_all = bool(cfg["studio"].get("allow_jd_additions"))
    first = []
    for s in pick.skills_first:
        if allow_all or _allowed_skill(s, material, cfg):
            first.append(s)
        else:
            notes.append(f"left out skill {s}: it isn't in your profile, resumes or projects")
    rest = [s for s in draft["skills"] if plib._norm(s) not in {plib._norm(f) for f in first}]
    draft["skills"] = first + rest
    draft["summary"] = {"text": pick.summary.strip(), "included": True}
    return draft, notes


def generate(jd: str, cfg: dict, profile: dict, resume_key: str = "auto", latex_dir: Path | None = None,
             run=None, now: datetime | None = None) -> dict:
    """One Claude call (a second one only if its summary names something outside your material).
    {'draft', 'match': {covered, missing, reason}, 'notes', 'usage', 'shortlist'}"""
    options = resume_options(latex_dir)
    if not options:
        raise StudioError("no resume templates: put your .tex files in candidate/latex/ and build them")
    fixed = None if resume_key in (None, "", "auto") else resume_key
    if fixed and fixed not in options:
        raise StudioError(f"no resume template '{fixed}' (have: {', '.join(options)})")
    if not plib.load():
        plib.seed_from_templates(latex_dir)
    projects, bank = plib.load(), rb.load_bank()
    scfg = cfg["studio"]
    jd_short = trim_jd(jd, int(scfg["jd_chars"]))
    shortlist = plib.rank(jd_short, projects, cfg, top=int(scfg["top_projects"]))
    metas = [studio_template(k, latex_dir)["meta"] for k in options]
    material = _material_text(profile, projects, bank, metas)
    usage, feedback, notes = [], "", []
    for attempt in range(2):
        prompt = build_prompt(jd_short, [fixed] if fixed else options, fixed, shortlist, projects, bank,
                              profile, cfg, latex_dir, feedback)
        pick, u = studio_usage.call(prompt, StudioPick, cfg, run=run, now=now)
        usage.append(u)
        problems = [] if scfg.get("allow_jd_additions") else summary_problems(pick.summary, material, cfg)
        if not problems:
            break
        feedback = ("\nYOUR LAST SUMMARY had problems: " + "; ".join(problems)
                    + ". Use only numbers and technologies from the candidate's material.\n")
    key = fixed or (pick.resume_key if pick.resume_key in options else options[0])
    if not fixed and pick.resume_key not in options:
        notes.append(f"Claude picked an unknown resume '{pick.resume_key}'; using {key}")
    draft, more = draft_from_pick(pick, key, [r["id"] for r in shortlist], projects, bank, material, cfg, latex_dir)
    notes += more
    if problems:
        draft["summary"] = default_draft(key, latex_dir, bank, projects)["summary"]
        notes.append("kept your own summary: Claude's named " + "; ".join(problems))
    return {"draft": draft, "notes": notes, "usage": usage, "shortlist": shortlist,
            "match": {"covered": pick.covered, "missing": pick.missing, "reason": pick.reason}}


# ---------------------------------------------------------------- sessions

def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:40] or "job"


def session_dir(session_id: str, base: Path | None = None) -> Path:
    if not re.fullmatch(r"[a-z0-9-]+", session_id or ""):
        raise StudioError(f"bad session id: {session_id!r}")
    return (base or MANUAL_DIR) / session_id


def save_session(session: dict, base: Path | None = None, now: datetime | None = None) -> None:
    session["updated_at"] = _now(now).isoformat(timespec="seconds")
    d = session_dir(session["id"], base)
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / "session.json.tmp"
    tmp.write_text(json.dumps(session, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(d / "session.json")


def load_session(session_id: str, base: Path | None = None) -> dict:
    path = session_dir(session_id, base) / "session.json"
    if not path.exists():
        raise StudioError(f"no session {session_id}")
    return json.loads(path.read_text(encoding="utf-8"))


def list_sessions(base: Path | None = None) -> list[dict]:
    base = base or MANUAL_DIR
    out = []
    for f in base.glob("*/session.json"):
        s = json.loads(f.read_text(encoding="utf-8"))
        out.append({k: s.get(k) for k in ("id", "company", "title", "status", "created_at", "updated_at")})
    return sorted(out, key=lambda s: s.get("updated_at") or "", reverse=True)


def new_session(jd: str, cfg: dict, profile: dict, company: str = "", title: str = "", resume_key: str = "auto",
                latex_dir: Path | None = None, base: Path | None = None, run=None, compile_fn=None,
                now: datetime | None = None) -> dict:
    """Paste a job description -> a session with v1 compiled as a draft for you to review."""
    if not (jd or "").strip():
        raise StudioError("paste the job description first")
    now = _now(now)
    base = base or MANUAL_DIR
    gen = generate(jd, cfg, profile, resume_key, latex_dir, run=run, now=now)
    sid = f"{now.date().isoformat()}-{_slug(company or title)}"
    n, unique = 2, sid
    while (base / unique).exists():
        unique, n = f"{sid}-{n}", n + 1
    session = {"id": unique, "company": company.strip(), "title": title.strip(), "jd": jd,
               "status": "draft", "created_at": now.isoformat(timespec="seconds"),
               "draft": gen["draft"], "match": gen["match"], "notes": gen["notes"],
               "shortlist": gen["shortlist"], "usage": gen["usage"], "versions": [], "approved": None}
    save_session(session, base, now)
    compile_version(session, cfg, latex_dir, base, compile_fn, now)
    return session


def update_draft(session: dict, draft: dict, base: Path | None = None, now: datetime | None = None) -> dict:
    """Your edits. Never checked; only refused once the session is in review or approved."""
    if session["status"] != "draft":
        raise StudioError("this resume is in review or approved: go back to editing (reopen) first")
    for key in ("resume_key", "summary", "skills", "sections", "projects"):
        if key not in draft:
            raise StudioError(f"draft is missing '{key}'")
    session["draft"] = draft
    save_session(session, base, now)
    return session


def compile_version(session: dict, cfg: dict, latex_dir: Path | None = None, base: Path | None = None,
                    compile_fn=None, now: datetime | None = None) -> dict:
    """Render the current draft and compile it as the next version. A failed compile is recorded with
    its error; the last good PDF stays the one to show."""
    n = len(session["versions"]) + 1
    vdir = session_dir(session["id"], base) / f"v{n}"
    version = {"n": n, "at": _now(now).isoformat(timespec="seconds"), "draft": copy.deepcopy(session["draft"]),
               "pdf": None, "pages": None, "error": None}
    try:
        tex = render_draft(session["draft"], latex_dir)
        compiler = rb.compiler_path(cfg) if compile_fn is None else "injected"
        if not compiler:
            raise StudioError("no LaTeX compiler (tectonic) found")
        with _COMPILE_LOCK:
            pdf, error = (compile_fn or rb.compile_tex)(tex, vdir, compiler, "resume.pdf")
        if pdf:
            version["pdf"] = f"v{n}/resume.pdf"
            version["pages"] = rb.count_pages(Path(pdf).read_bytes())
        else:
            version["error"] = error or "compile failed"
    except Exception as e:   # a bad character in your text must not lose the session
        version["error"] = f"{type(e).__name__}: {e}"[:400]
    session["versions"].append(version)
    save_session(session, base, now)
    return version


def latest_good(session: dict) -> dict | None:
    return next((v for v in reversed(session["versions"]) if v["pdf"]), None)


def restore_version(session: dict, n: int, base: Path | None = None, now: datetime | None = None) -> dict:
    v = next((v for v in session["versions"] if v["n"] == n), None)
    if not v:
        raise StudioError(f"no version {n}")
    return update_draft(session, copy.deepcopy(v["draft"]), base, now)


def to_review(session: dict, base: Path | None = None, now: datetime | None = None) -> dict:
    last = session["versions"][-1] if session["versions"] else None
    if session["status"] != "draft":
        raise StudioError(f"can't review from '{session['status']}'")
    if not last or not last["pdf"] or last["draft"] != session["draft"]:
        raise StudioError("recompile first: review always shows the current edits")
    session["status"] = "review"
    save_session(session, base, now)
    return session


def back_to_draft(session: dict, base: Path | None = None, now: datetime | None = None) -> dict:
    """From review (back to edit) or approved (reopen). An approved file stays until you approve again."""
    session["status"] = "draft"
    save_session(session, base, now)
    return session


def approve(session: dict, cfg: dict, base: Path | None = None, now: datetime | None = None) -> dict:
    """You approve the version in review: it's copied to final/<resume_filename> and locked."""
    if session["status"] != "review":
        raise StudioError("only a resume in review can be approved")
    v = session["versions"][-1]
    d = session_dir(session["id"], base)
    final = d / "final" / cfg["outreach"]["attachment_filename"]
    final.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(d / v["pdf"], final)
    session["status"] = "approved"
    session["approved"] = {"version": v["n"], "at": _now(now).isoformat(timespec="seconds"),
                           "pdf": f"final/{final.name}"}
    save_session(session, base, now)
    return session
