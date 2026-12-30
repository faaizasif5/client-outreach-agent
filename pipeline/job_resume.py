"""A resume built for one job at runtime (spec section 11a). In the drafting call Claude says whether
the standard resume is good enough or picks projects, bullet IDs, a summary and skills to list first.
Code does the rest: only your own or approved bullets, your layout, always one page. On any failure
the standard PDF is attached instead.

- Projects come from the job's base resume, or are borrowed from your other resumes' templates.
- A project keeps one version: its heading and bullets from the same resume, plus approved extras
  (candidate/extra_bullets.yaml).
- Too long: the least relevant bullet goes first, a section always keeps one, then a project."""
import json
import logging
import re
from pathlib import Path

from pipeline import resume_builder as rb
from pipeline import stack

log = logging.getLogger(__name__)
MIN_PROJECTS = 2
MAX_COMPILES = 10
EXTRA_BULLETS = 2          # how many more bullets than the base resume to try before trimming
MARKER = re.compile(r"%%BULLETS:(\w+)%%")
LIST_END = r"\resumeItemListEnd"
EMPTY_SECTION = re.compile(r"\\section\{[^}]*\}\s*\\resumeSubHeadingListStart(?:\s|%[^\n]*\n)*\\resumeSubHeadingListEnd")
REFERS_BACK = re.compile(r"^\w+ it\b", re.I)          # "Hardened it for production": can't come first
US_CLAIM = re.compile(r"authori[sz]|citizen|green card|permanent resident|\bvisa\b|\b(US|U\.S\.|USA)[- ]based\b|"
                      r"(based|located|living|residing) in the (US|U\.S\.|USA|United States)\b", re.I)


# ---------------------------------------------------------------- what the resumes offer

def _load(key: str, latex_dir: Path) -> tuple[str, dict]:
    return ((latex_dir / f"{key}.tex.tmpl").read_text(encoding="utf-8"),
            json.loads((latex_dir / f"{key}.meta.json").read_text(encoding="utf-8")))


def _blocks(template: str) -> tuple[list[str], dict[str, str]]:
    """(employer sections, {project: its LaTeX from the heading to the end of its bullet list})."""
    sections, projects = [], {}
    pos = template.find(r"\begin{document}")
    for m in MARKER.finditer(template):
        heads = [h for h in rb.HEADING.finditer(template, pos, m.start())]
        end = template.find(LIST_END, m.end()) + len(LIST_END)
        if heads and not heads[-1].group(1).lower().endswith("subheading"):
            projects[m.group(1)] = template[heads[-1].start():end]
        else:
            sections.append(m.group(1))
        pos = end
    return sections, projects


def _portable(block: str, source: str, target: str) -> str | None:
    """A project from another resume in this one's commands, or None if it needs one this lacks."""
    for name, value in re.findall(r"\\newcommand\{\\([A-Za-z]+)\}\{([^{}#]*)\}", source):
        block = re.sub(rf"\\{name}(?![A-Za-z])", lambda _: value, block)
    if r"\newcommand{\resumeClientProject}" not in target:
        block = block.replace(r"\resumeClientProject", r"\resumeProjectHeading")
    needed = set(re.findall(r"\\(resume[A-Za-z]+)", block))
    return block if all(f"\\newcommand{{\\{c}}}" in target for c in needed) else None


def layout(key: str, latex_dir: Path | None = None) -> dict:
    """{'key', 'template', 'meta', 'sections': {sid: [own ids]}, 'projects' and 'more':
    {sid: {'latex', 'source', 'ids'}}}; 'more' holds the projects only your other resumes have."""
    latex_dir = latex_dir or rb.LATEX_DIR
    template, meta = _load(key, latex_dir)
    sections, own = _blocks(template)
    projects = {sid: {"latex": tex, "source": key, "ids": meta["defaults"].get(sid, [])} for sid, tex in own.items()}
    more = {}
    for path in sorted(latex_dir.glob("*.tex.tmpl")) if projects else []:
        other = path.name[:-len(".tex.tmpl")]
        if other == key or not rb.available(other, latex_dir):
            continue
        source, other_meta = _load(other, latex_dir)
        for sid, tex in _blocks(source)[1].items():
            block = _portable(tex, source, template)
            if sid not in projects and sid not in more and sid not in sections and block:
                more[sid] = {"latex": block, "source": other, "ids": other_meta["defaults"].get(sid, [])}
    return {"key": key, "template": template, "meta": meta, "projects": projects, "more": more,
            "sections": {sid: meta["defaults"].get(sid, []) for sid in sections}}


def _offered(lay: dict, bank: dict) -> dict[str, list[str]]:
    source = {**{sid: lay["key"] for sid in lay["sections"]},
              **{sid: p["source"] for sid, p in {**lay["projects"], **lay["more"]}.items()}}
    return {sid: [bid for bid, b in bank.items() if b["section"] == sid and (not b["from"] or key in b["from"])]
            for sid, key in source.items()}


def offered(key: str, bank: dict, latex_dir: Path | None = None) -> dict[str, list[str]]:
    """The bullets a job may use, per section: this resume's version of each project + approved extras."""
    return _offered(layout(key, latex_dir), bank)


def bank_for_prompt(key: str, latex_dir: Path | None = None, bank: dict | None = None) -> str:
    bank = bank if bank is not None else rb.load_bank()
    lay = layout(key, latex_dir)
    lines = [f"projects on it: {', '.join(lay['projects']) or 'none'}; can be added: {', '.join(lay['more']) or 'none'}",
             f"summary length: at most {len(rb.to_plain(lay['meta']['summary']))} characters; "
             f"bullets that fit: about {sum(len(v) for v in lay['meta']['defaults'].values())}"]
    for sid, ids in _offered(lay, bank).items():
        lines += [f"  {bid} [{sid}]: {bank[bid]['plain']}" for bid in ids]
    return "\n".join(lines)


# ---------------------------------------------------------------- choosing and checking

def choose(spec, lay: dict, bank: dict) -> dict:
    """{'projects', 'bullets': {sid: [ids]}, 'rank': [ids, most relevant first], 'notes', 'known'}.
    A section with fewer picks than on your resume is topped up with its own bullets, ranked last."""
    known = {**lay["projects"], **lay["more"]}
    notes = [f"left out unknown project {p}" for p in spec.projects if p not in known]
    wanted = list(dict.fromkeys(p for p in spec.projects if p in known))
    if len(wanted) < MIN_PROJECTS:
        wanted = list(lay["projects"])
    projects = [p for p in known if p in wanted]                       # your order, not Claude's
    slots = {**lay["sections"], **{p: known[p]["ids"] for p in projects}}
    can = _offered(lay, bank)
    rank = []
    for bid in dict.fromkeys(spec.bullet_ids):
        section = bank.get(bid, {}).get("section")
        if bid not in can.get(section, []):
            notes.append(f"left out unknown bullet {bid}")
        elif section in slots:
            twin = next((b for b in rank if bank[b]["section"] == section and _repeats(bank[bid], bank[b])), None)
            if twin:
                notes.append(f"left out {bid}: repeats {twin}")
            else:
                rank.append(bid)
    known_picks = bool(rank)
    for sid, own in slots.items():
        have = [b for b in rank if bank[b]["section"] == sid]
        for b in own:
            if len(have) < len(own) and b in bank and b not in have and not any(_repeats(bank[b], bank[h]) for h in have):
                have.append(b)
                rank.append(b)
    chosen = {"projects": projects, "rank": rank, "notes": notes, "known": known_picks}
    _arrange(chosen, slots, bank)
    limit = sum(len(v) for v in lay["meta"]["defaults"].values()) + EXTRA_BULLETS
    while len(chosen["rank"]) > limit and trim(chosen, bank):
        pass
    return chosen


def _repeats(a: dict, b: dict) -> bool:
    """One bullet says (most of) what the other does."""
    x, y = (set(re.findall(r"[a-z0-9@%]{4,}", i["plain"].lower())) for i in (a, b))
    return bool(x and y) and len(x & y) / min(len(x), len(y)) >= 0.7


def _arrange(chosen: dict, sections, bank: dict) -> None:
    chosen["bullets"] = {}
    for sid in sections:
        ids = [b for b in chosen["rank"] if bank[b]["section"] == sid]
        ids.sort(key=lambda b: bool(REFERS_BACK.search(bank[b]["plain"])))   # stable: only moves those back
        chosen["bullets"][sid] = ids


def trim(chosen: dict, bank: dict) -> str | None:
    """Drop the least relevant bullet (a section keeps at least one), else the least relevant
    project. Returns what went, or None when nothing more can go."""
    bullets = chosen["bullets"]
    for bid in reversed(chosen["rank"]):
        if len(bullets[bank[bid]["section"]]) > 1:
            chosen["rank"].remove(bid)
            bullets[bank[bid]["section"]].remove(bid)
            return bid
    if len(chosen["projects"]) <= MIN_PROJECTS:
        return None
    gone = next(bank[b]["section"] for b in reversed(chosen["rank"]) if bank[b]["section"] in chosen["projects"])
    chosen["projects"].remove(gone)
    chosen["rank"] = [b for b in chosen["rank"] if bank[b]["section"] != gone]
    del bullets[gone]
    return gone


def _words(text: str) -> set[str]:
    out = set()
    for w in re.findall(r"[A-Za-z.][\w.+#/-]*", text):
        w = w.lower().strip(".,;:")
        parts = {p.strip(".") for p in re.split(r"[/-]", w)}
        out |= {w} | parts | {p[:-3] for p in parts if p.endswith(".js")}      # "Vue" is "Vue.js"
    return out - {""}


def summary_problems(summary: str, profile: dict, meta: dict, cfg: dict, own_text: str = "") -> list[str]:
    from pipeline.drafter import _profile_text
    text = " ".join([_profile_text(profile), str(profile.get("location", "")), meta["summary"], " ".join(meta["core"]),
                     own_text] + [f"{e.get('company', '')} {e.get('title', '')}" for e in profile.get("experience") or []]
                    + [f"{k} {p.get('role', '')} {p.get('type', '')}" for k, p in (profile.get("projects") or {}).items()])
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", summary.strip()) if s]
    problems = [f"{len(sentences)} sentences (max 3)"] if len(sentences) > 3 else []
    if len(summary) > max(300, 1.25 * len(meta["summary"])):
        problems.append("too long")
    if US_CLAIM.search(summary):
        problems.append("mentions US work status or residence")
    numbers = set(re.findall(r"\d+", text))
    problems += [f"number not in profile: {n}" for n in re.findall(r"\d+", summary) if n not in numbers]
    words = _words(text) | rb.STOPWORDS
    for sentence in sentences:
        for i, w in enumerate(re.findall(r"[A-Za-z][\w.+#/-]*", sentence)):
            w = w.rstrip(".,;:")
            if (i > 0 and w[:1].isupper() or re.search(r"[.+#/]", w)) and not (
                    w.lower() in words or all(p.strip(".") in words for p in re.split(r"[/-]", w.lower()))):
                problems.append(f"not in the profile: {w}")
    have = set(stack.extract(text, cfg)) | set(stack.profile_stack(profile, cfg))
    problems += [f"not in the profile: {t}" for t in stack.extract(summary, cfg) if t not in have]
    return list(dict.fromkeys(problems))


# ---------------------------------------------------------------- the PDF

def own_skills(names: list[str], meta: dict) -> list[str]:
    """Claude's picks as your resume writes them ("django-rest-framework" -> "Django REST Framework").
    Skills your resume doesn't list are ignored: this only reorders its skills lines."""
    plain = lambda s: re.sub(r"[^a-z0-9+#]", "", s.lower())   # noqa: E731
    own = {plain(rb.latex_to_markup(s)): rb.latex_to_markup(s) for s in meta["core"]}
    return [own[plain(n)] for n in names if plain(n) in own]


def drop_empty_sections(tex: str) -> str:
    return EMPTY_SECTION.sub("", tex)


def render(lay: dict, chosen: dict, summary: str | None, skills_first: list[str], bank: dict) -> str:
    """summary None: your resume's own."""
    tex = lay["template"]
    last = max((tex.find(p["latex"]) + len(p["latex"]) for p in lay["projects"].values()), default=0)
    added = "".join(f"\n\n  {p['latex']}" for sid, p in lay["more"].items() if sid in chosen["projects"])
    tex = tex[:last] + added + tex[last:]
    for sid, p in lay["projects"].items():
        if sid not in chosen["projects"]:
            tex = tex.replace(p["latex"], "")
    tex = re.sub(r"(\\emph\{[^{}|]*?) \| ", r"\1 --- ", tex)         # role — stack, as in your saved PDFs
    for sid, ids in chosen["bullets"].items():
        tex = tex.replace(f"%%BULLETS:{sid}%%", "\n".join(f"    \\resumeItem{{{bank[b]['text']}}}" for b in ids))
    plain = [[rb.latex_to_markup(x) for x in g["items"]] for g in rb.skill_groups(lay["meta"])]
    tex = rb.fill_skills(drop_empty_sections(tex), rb.order_skills(plain, skills_first))
    return tex.replace("%%SUMMARY%%", rb.escape(summary) if summary else lay["meta"]["summary"])


def _rejected(*problems: str, notes=()) -> dict:
    return {"status": "rejected", "pdf": None, "problems": list(problems), "notes": list(notes)}


def build(job_key: str, resume_key: str, spec, profile: dict, cfg: dict, out_dir: Path,
          latex_dir: Path | None = None, bank: dict | None = None, compile_fn=None) -> dict:
    """{'status': 'used'|'rejected', 'pdf': path|None, 'problems': [...], 'notes': [...]}. Never raises."""
    try:
        return _build(job_key, resume_key, spec, profile, cfg, out_dir, latex_dir, bank, compile_fn or rb.compile_tex)
    except Exception as e:
        log.exception("building a resume for %s failed", job_key)
        return _rejected(f"{type(e).__name__}: {e}"[:300])


def _build(job_key, resume_key, spec, profile, cfg, out_dir, latex_dir, bank, compile_fn) -> dict:
    if not rb.available(resume_key, latex_dir):
        return _rejected(f"no template for {resume_key}")
    compiler = rb.compiler_path(cfg)
    if not compiler:
        return _rejected("no LaTeX compiler (tectonic) found")
    bank = bank if bank is not None else rb.load_bank()
    lay = layout(resume_key, latex_dir)
    chosen = choose(spec, lay, bank)
    notes = chosen["notes"]
    if not chosen["known"]:
        return _rejected("no known bullets picked", notes=notes)
    own_text = " ".join(bank[b]["plain"] for b in chosen["rank"])
    summary, bad = spec.summary.strip(), summary_problems(spec.summary, profile, lay["meta"], cfg, own_text)
    if bad:
        summary = None
        notes.append(f"kept your own summary ({'; '.join(bad)})")
    first = own_skills(spec.skills_first, lay["meta"])
    pages, trimmed = 0, []
    for _ in range(MAX_COMPILES):
        tex = render(lay, chosen, summary, first, bank)
        pdf, error = compile_fn(tex, out_dir, compiler, cfg["outreach"]["attachment_filename"])
        if not pdf:
            return _rejected(f"compile failed: {error}", notes=notes)
        pages = rb.count_pages(pdf.read_bytes())
        if pages == 1:
            break
        gone = trim(chosen, bank)
        if not gone:
            break
        trimmed.append(gone)
    if pages != 1:
        pdf.unlink(missing_ok=True)                       # never leave a two-page resume lying around
        return _rejected(f"{pages} pages (must be exactly 1)", notes=notes)
    if trimmed:
        notes.append(f"left out to fit one page: {', '.join(trimmed)}")
    (out_dir / "tailoring.json").write_text(json.dumps(
        {"job_key": job_key, "resume_key": resume_key, "summary": summary or rb.to_plain(lay["meta"]["summary"]),
         "projects": chosen["projects"], "bullets": chosen["bullets"], "skills_first": first, "notes": notes},
        indent=1), encoding="utf-8")
    return {"status": "used", "pdf": str(pdf), "problems": [], "notes": notes}
