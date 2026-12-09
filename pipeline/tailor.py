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

import yaml
from datetime import datetime, timezone
from pathlib import Path

from pipeline import claude_cli
from pipeline import projects_library as plib
from pipeline import resume_builder as rb
from pipeline import stack, studio_usage
from schemas.ai_output import StudioPick, StudioRevision

ROOT = Path(__file__).resolve().parent.parent
MANUAL_DIR = ROOT / "applications" / "manual"
TAILOR_PROMPT = ROOT / "prompts" / "tailor.md"
REVISE_PROMPT = ROOT / "prompts" / "revise.md"
# Bullets you save from the studio. Kept apart from candidate/bullets.yaml on purpose: the automatic
# pipeline offers that bank to the outreach drafter as pre-approved, and studio text is never checked.
STUDIO_BULLETS = ROOT / "candidate" / "studio_bullets.yaml"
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


def section_titles(template: str) -> dict[str, dict]:
    """{sid: {'title', 'subtitle'}} for the editor, from the heading command above each bullet list."""
    out, pos = {}, 0
    for m in re.finditer(r"%%BULLETS:(\w+)%%", template):
        head = rb.heading(template[pos:m.start()])
        out[m.group(1)] = head or {"title": m.group(1).capitalize(), "subtitle": ""}
        pos = m.end()
    return out


def skills_of(meta: dict) -> list[dict]:
    """The resume's skills lines as studio text: [{'name', 'items'}]."""
    return [{"name": rb.latex_to_markup(g["name"]).replace("**", ""), "items": [rb.latex_to_markup(x) for x in g["items"]]}
            for g in rb.skill_groups(meta)]


def flat_skills(skills: list[dict]) -> list[str]:
    return [x for g in skills for x in g["items"]]


def material(key: str, latex_dir: Path | None = None, bank: dict | None = None) -> dict:
    """What the editor can add for this base resume: each section's bank bullets, and the library."""
    st = studio_template(key, latex_dir)
    bank = bank if bank is not None else load_bank()
    titles = section_titles(st["template"])
    sections = [{"id": sid, **titles.get(sid, {"title": sid, "subtitle": ""}),
                 "bank": [{"bank_id": bid, "text": rb.latex_to_markup(b["text"]), "latex": b["text"]}
                          for bid, b in bank.items() if b["section"] == sid]}
                for sid in st["meta"]["defaults"] if sid not in st["project_sids"]]
    lib = plib.load()
    return {"sections": sections, "projects": lib, "labels": plib.labels(lib),
            "has_projects_section": st["section_head"] is not None}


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
    bank = bank if bank is not None else load_bank()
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
            "skills": skills_of(meta),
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
    return rb.fill_skills(tex, [[x for x in g["items"] if x.strip()] for g in draft.get("skills") or []])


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
        for sid, ids in meta["defaults"].items():
            if sid in st["project_sids"]:
                continue
            lines.append(f"  section {sid}: {len(ids)} bullet{'s' if len(ids) != 1 else ''} on the resume")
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
    """Code builds the draft from Claude's picks; anything outside your material is dropped.
    The base resume's structure is kept: the same sections, projects and skill lines, and each bullet
    list keeps its number of bullets. Claude only chooses which of your bullets fill those slots, the
    order, the summary and the skill order."""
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
    for sid, ids in picked.items():   # a section Claude touched: same number of bullets, its picks first
        slots = len(draft["sections"][sid])
        order = ids + [b for b in st["meta"]["defaults"].get(sid, []) if b not in ids]   # your own fill gaps
        rest = order[slots:] + [bid for bid, b in bank.items() if b["section"] == sid and bid not in order]
        draft["sections"][sid] = [_item(bank[b]["text"], True, b) for b in order[:slots]] + \
                                 [_item(bank[b]["text"], False, b) for b in rest]
    if pick.project_ids:   # projects stay as on the base resume; add or remove them yourself in the editor
        notes.append("kept the base resume's projects")
    allow_all = bool(cfg["studio"].get("allow_jd_additions"))
    first = []
    for s in pick.skills_first:
        if allow_all or _allowed_skill(s, material, cfg):
            first.append(s)
        else:
            notes.append(f"left out skill {s}: it isn't in your profile, resumes or projects")
    ordered = rb.order_skills([g["items"] for g in draft["skills"]], first)
    draft["skills"] = [{**g, "items": items} for g, items in zip(draft["skills"], ordered)]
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
    projects, bank = plib.load(), load_bank()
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


def discard_session(session_id: str, base: Path | None = None) -> None:
    """Delete a job for good: its draft, every compiled version and the approved PDF."""
    d = session_dir(session_id, base)
    if not (d / "session.json").exists():
        raise StudioError(f"no session {session_id}")
    shutil.rmtree(d)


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
    session["draft"] = clean_draft(draft)
    save_session(session, base, now)
    return session


def _clean_item(i) -> dict:
    if not isinstance(i, dict) or not isinstance(i.get("text", ""), str):
        raise StudioError("each bullet needs a text")
    out = {"text": i.get("text", ""), "included": bool(i.get("included", True))}
    for k in ("latex", "bank_id"):
        if isinstance(i.get(k), str) and i[k]:
            out[k] = i[k]
    return out


def clean_draft(draft) -> dict:
    """The draft's shape (not its content): your text is never checked, only that it can be rendered."""
    if not isinstance(draft, dict):
        raise StudioError("draft must be an object")
    for key in ("resume_key", "summary", "skills", "sections", "projects"):
        if key not in draft:
            raise StudioError(f"draft is missing '{key}'")
    if not isinstance(draft["resume_key"], str) or not isinstance(draft["sections"], dict) \
            or not isinstance(draft["skills"], list) or not isinstance(draft["projects"], list):
        raise StudioError("draft has the wrong shape")
    projects = []
    for p in draft["projects"]:
        if not isinstance(p, dict) or not isinstance(p.get("id"), str) or not isinstance(p.get("bullets", []), list):
            raise StudioError("each project needs an id and a bullet list")
        projects.append({"id": p["id"], "included": bool(p.get("included", True)),
                         "bullets": [_clean_item(b) for b in p.get("bullets", [])]})
    return {"resume_key": draft["resume_key"],
            "summary": _clean_item(draft["summary"]),
            "skills": _clean_skills(draft["skills"]),
            "sections": {str(sid): [_clean_item(i) for i in items] for sid, items in draft["sections"].items()
                         if isinstance(items, list)},
            "projects": projects}


def _clean_skills(skills) -> list[dict]:
    """[{'name', 'items'}]; a plain list (drafts from before skill lines) is one line."""
    if skills and all(isinstance(x, str) for x in skills):
        skills = [{"name": "", "items": skills}]
    out = []
    for g in skills:
        if not isinstance(g, dict) or not isinstance(g.get("items", []), list):
            raise StudioError("each skills line needs a name and items")
        out.append({"name": str(g.get("name", "")),
                    "items": [str(x).strip() for x in g.get("items", []) if str(x).strip()]})
    return out


def switch_base(session: dict, key: str, latex_dir: Path | None = None, base: Path | None = None,
                now: datetime | None = None) -> dict:
    """Start from another base resume: your summary stays, and so does your skill order where that
    resume has the same skills; bullets, projects and skills lines become that resume's own."""
    if key not in resume_options(latex_dir):
        raise StudioError(f"no resume template '{key}'")
    fresh = default_draft(key, latex_dir)
    fresh["summary"] = session["draft"]["summary"]
    mine = [x for g in session["draft"]["skills"] for x in g["items"]]
    for g in fresh["skills"]:   # your order first, for the skills this line has
        have = {x.lower() for x in g["items"]}
        g["items"] = rb.order_skills([g["items"]], [m for m in mine if m.lower() in have])[0]
    return update_draft(session, fresh, base, now)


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


# ---------------------------------------------------------------- your bullets (studio only)

def load_studio_bank(path: Path | None = None) -> dict:
    path = path or STUDIO_BULLETS
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.exists() else {}


def load_bank() -> dict:
    """The pipeline's bank plus the bullets you saved from the studio. Only the studio reads the
    second file: the automatic pipeline keeps using candidate/bullets.yaml alone."""
    return {**rb.load_bank(), **load_studio_bank()}


def save_to_bank(section: str, text: str, path: Path | None = None) -> str:
    """Save a bullet you wrote for a section, so later resumes can add it. Returns its bank id."""
    text = (text or "").strip()
    if not text:
        raise StudioError("an empty bullet can't be saved")
    if not re.fullmatch(r"\w+", section or ""):
        raise StudioError(f"bad section {section!r}")
    path = path or STUDIO_BULLETS
    mine = load_studio_bank(path)
    latex = rb.markup_to_latex(text)
    for bid, b in {**rb.load_bank(), **mine}.items():
        if b["section"] == section and b["text"] == latex:
            return bid
    n = 1
    while f"{section}-s{n}" in mine:
        n += 1
    bid = f"{section}-s{n}"
    mine[bid] = {"section": section, "text": latex, "plain": rb.to_plain(latex), "from": ["studio"]}
    path.parent.mkdir(parents=True, exist_ok=True)
    header = ("# Bullets you saved in the resume studio (main.py studio). Only the studio reads this file;\n"
              "# the automatic pipeline uses candidate/bullets.yaml alone. Edit freely.\n")
    path.write_text(header + yaml.safe_dump(mine, sort_keys=False, allow_unicode=True, width=120), encoding="utf-8")
    return bid


def save_project_bullet(pid: str, text: str) -> dict:
    """Add a bullet you reworded on a resume to that project in your library."""
    text = (text or "").strip()
    lib = plib.load()
    if pid not in lib:
        raise StudioError(f"no project {pid} in your library")
    if not text:
        raise StudioError("an empty bullet can't be saved")
    bullets = [plib._bullet(b) for b in lib[pid].get("bullets") or []]
    if all(b.get("text", "").strip() != text for b in bullets):
        bullets.append({"text": text})
    lib[pid]["bullets"] = bullets
    plib._write(lib, plib.PROJECTS)
    return lib[pid]


# ---------------------------------------------------------------- Ask Claude (proposed changes)

def _lines(draft: dict, projects: dict, titles: dict) -> dict[str, dict]:
    """Every line Claude may change: {target: {'label', 'text', 'hidden'}}; 'new' targets have text None."""
    out = {"summary": {"label": "Summary", "text": draft["summary"]["text"], "hidden": False},
           **{f"skills:{n + 1}": {"label": f"Skills: {g['name'] or 'line ' + str(n + 1)}", "text": ", ".join(g["items"]),
                                   "hidden": False} for n, g in enumerate(draft["skills"])}}
    for sid, items in draft["sections"].items():
        title = titles.get(sid, {}).get("title", sid)
        for i, it in enumerate(items, 1):
            out[f"b:{sid}:{i}"] = {"label": f"{title}, bullet {i}", "text": it["text"], "hidden": not it.get("included", True)}
        out[f"b:{sid}:new"] = {"label": f"{title}, new bullet", "text": None, "hidden": False}
    for ref in draft["projects"]:
        name = projects.get(ref["id"], {}).get("name", ref["id"])
        for j, b in enumerate(ref["bullets"], 1):
            out[f"p:{ref['id']}:{j}"] = {"label": f"{name}, bullet {j}", "text": b["text"],
                                         "hidden": not (ref.get("included", True) and b.get("included", True))}
        out[f"p:{ref['id']}:new"] = {"label": f"{name}, new bullet", "text": None, "hidden": False}
    return out


def revise(session: dict, instruction: str, cfg: dict, profile: dict, latex_dir: Path | None = None,
           base: Path | None = None, run=None, now: datetime | None = None, save: bool = True) -> dict:
    """One Claude call: proposed changes for your request. Code checks them (numbers and technologies
    must be in your material, or in your own current text); nothing is applied until you accept it.
    save=False leaves storing session['proposal'] to the caller (the server, under its lock)."""
    if session["status"] != "draft":
        raise StudioError("this resume is in review or approved: go back to editing first")
    instruction = (instruction or "").strip()
    if not instruction:
        raise StudioError("write what you'd like changed")
    draft = session["draft"]
    projects, bank = plib.load(), load_bank()
    titles = section_titles(studio_template(draft["resume_key"], latex_dir)["template"])
    lines = _lines(draft, projects, titles)
    on_resume = {r["id"]: projects[r["id"]] for r in draft["projects"] if r["id"] in projects}
    meta = studio_template(draft["resume_key"], latex_dir)["meta"]
    material = _material_text(profile, projects, bank, [meta]) + " " + " ".join(
        v["text"] for v in lines.values() if v["text"])
    resume_text = "\n".join(f"  {t}{' [hidden]' if v['hidden'] else ''}: {v['text']}" if v["text"] is not None
                            else f"  {t}: (add a new bullet here)" for t, v in lines.items())
    mat_lines = [f"  skills ({tier}): {', '.join(v or [])}" for tier, v in (profile.get("skills") or {}).items()]
    mat_lines += [f"  project {p.get('name')}: {', '.join(p.get('stack') or [])}. {p.get('notes', '')}".rstrip()
                  for p in on_resume.values()]
    mat_lines += [f"  bullet [{b['section']}]: {b.get('plain', '')}" for b in bank.values()
                  if b["section"] in draft["sections"]]
    allow_all = bool(cfg["studio"].get("allow_jd_additions"))
    prompt = (REVISE_PROMPT.read_text(encoding="utf-8")
              .replace("%%ADDITIONS%%", "may" if allow_all else "must not")
              .replace("%%RESUME%%", resume_text)
              .replace("%%MATERIAL%%", "\n".join(mat_lines) or "  (none)")
              .replace("%%JOB%%", trim_jd(session["jd"], int(cfg["studio"]["jd_chars"])))
              .replace("%%REQUEST%%", instruction[:1000]))
    out, usage = studio_usage.call(prompt, StudioRevision, cfg, run=run, now=now)

    numbers = set(plib.NUMBER.findall(material))
    changes, dropped = [], []
    for c in out.changes:
        line = lines.get(c.target.strip())
        if not line:
            dropped.append(f"ignored a change to an unknown line ({c.target})")
            continue
        text = c.text.strip()
        if c.target.startswith("skills"):
            kept = []
            for s in (x.strip() for x in text.split(",")):
                if not s or s.lower() in (k.lower() for k in kept):
                    continue
                if allow_all or _allowed_skill(s, material, cfg):
                    kept.append(s)
                else:
                    dropped.append(f"left out skill {s}: it isn't in your material")
            text = ", ".join(kept)
        else:
            def fix(m):
                if m.group(0) in numbers:
                    return m.group(0)
                dropped.append(f"{line['label']}: replaced {m.group(0)} with [?], your material doesn't give that number")
                return "[?]"
            text = plib.NUMBER.sub(fix, text)
            extra = [t for t in stack.extract(text, cfg) if not plib.supported(t, material, cfg)]
            if extra and not allow_all:
                dropped.append(f"left out the change to {line['label']}: it names {', '.join(extra)}, "
                               "which isn't in your material")
                continue
        if not text or text == line["text"]:
            continue
        changes.append({"id": len(changes) + 1, "target": c.target.strip(), "label": line["label"],
                        "before": line["text"], "after": text, "why": c.why.strip()})
    session["proposal"] = {"instruction": instruction, "at": _now(now).isoformat(timespec="seconds"),
                           "note": out.note.strip(), "changes": changes, "dropped": dropped, "usage": usage}
    if save:
        save_session(session, base, now)
    return session["proposal"]


def _find(items: list[dict], n: str, before: str) -> dict | None:
    i = int(n) - 1 if n.isdigit() else -1
    if 0 <= i < len(items) and items[i]["text"] == before:
        return items[i]
    return next((it for it in items if it["text"] == before), None)   # you moved it since


def apply_proposal(session: dict, accept: list[int], base: Path | None = None, now: datetime | None = None) -> list[str]:
    """Apply the changes you accepted (none: discard them all). Returns the labels that couldn't be
    applied because you changed or removed that line since."""
    if session["status"] != "draft":
        raise StudioError("this resume is in review or approved: go back to editing first")
    prop = session.get("proposal")
    if not prop:
        raise StudioError("there are no proposed changes")
    draft = copy.deepcopy(session["draft"])
    skipped = []
    for c in prop["changes"]:
        if c["id"] not in accept:
            continue
        t, after = c["target"], c["after"]
        if t == "summary":
            draft["summary"] = {"text": after, "included": True}
            continue
        if t.startswith("skills:"):
            n = int(t.split(":")[1]) - 1
            if 0 <= n < len(draft["skills"]):
                draft["skills"][n]["items"] = [x.strip() for x in after.split(",") if x.strip()]
            else:
                skipped.append(c["label"])
            continue
        kind, key, n = t.split(":", 2)
        if kind == "b":
            items = draft["sections"].get(key)
        else:
            ref = next((r for r in draft["projects"] if r["id"] == key), None)
            items = ref["bullets"] if ref else None
            if ref:
                ref["included"] = True
        if items is None:
            skipped.append(c["label"])
            continue
        if n == "new":
            items.append({"text": after, "included": True})
            continue
        item = _find(items, n, c["before"])
        if not item:
            skipped.append(c["label"])
            continue
        item.update(text=after, included=True)
        item.pop("latex", None)
    session["proposal"] = None
    update_draft(session, draft, base, now)
    return skipped


# ---------------------------------------------------------------- review

def changes_from_base(session: dict, latex_dir: Path | None = None) -> dict:
    """What this resume changes from its base resume, for the review screen."""
    d = session["draft"]
    base = default_draft(d["resume_key"], latex_dir)
    titles = section_titles(studio_template(d["resume_key"], latex_dir)["template"])
    lib = plib.load()

    def shown(items):
        return [i["text"] for i in items if i.get("included", True) and i.get("text", "").strip()]

    sections = []
    for sid in dict.fromkeys([*base["sections"], *d["sections"]]):
        before, now_ = shown(base["sections"].get(sid, [])), shown(d["sections"].get(sid, []))
        added = [t for t in now_ if t not in before]
        removed = [t for t in before if t not in now_]
        if added or removed or before != now_:
            sections.append({"id": sid, "title": titles.get(sid, {}).get("title", sid), "added": added,
                             "removed": removed, "reordered": not added and not removed})
    name = lambda pid: lib.get(pid, {}).get("name", pid)   # noqa: E731
    base_p = [r["id"] for r in base["projects"]]
    now_p = [r["id"] for r in d["projects"] if r.get("included", True)]
    reworded = [name(r["id"]) for r in d["projects"] if r.get("included", True) and r["id"] in lib
                and shown(r["bullets"]) != [plib._bullet(b)["text"] for b in lib[r["id"]].get("bullets") or []]]
    texts = [d["summary"]["text"], *(t for items in d["sections"].values() for t in shown(items)),
             *(t for r in d["projects"] if r.get("included", True) for t in shown(r["bullets"]))]
    return {"summary_changed": d["summary"]["text"].strip() != base["summary"]["text"].strip(),
            "skills": {"changed": base["skills"] != d["skills"],
                       "lines": [{"name": g["name"], "first": g["items"][:5]} for g, was in
                                 zip(d["skills"], base["skills"] + [None] * len(d["skills"])) if g != was]},
            "sections": sections,
            "projects": {"added": [name(p) for p in now_p if p not in base_p],
                         "removed": [name(p) for p in base_p if p not in now_p],
                         "reordered": [p for p in now_p if p in base_p] != [p for p in base_p if p in now_p],
                         "reworded": reworded},
            "placeholders": [t for t in texts if "[?]" in t]}
