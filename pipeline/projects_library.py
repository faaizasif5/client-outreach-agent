"""Resume studio projects library (spec section 11b): candidate/projects.yaml (gitignored).

Each project: name, one_liner, label (e.g. ".NET"), role, stack chips, bullets, link, dates, and
your rough notes. You write rough notes; Claude polishes them; code drops any technology your
notes don't name and turns numbers your notes don't contain into [?] placeholders. Nothing is
stored until you save, and a project with a [?] left in it can't be saved.

The studio only: the automatic pipeline never reads this file."""
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

import yaml

from pipeline import resume_builder as rb
from pipeline import stack, studio_usage
from schemas.ai_output import PolishedProject

ROOT = Path(__file__).resolve().parent.parent
PROJECTS = ROOT / "candidate" / "projects.yaml"
POLISH_PROMPT = ROOT / "prompts" / "polish_project.md"
PLACEHOLDER = re.compile(r"\[\?[^\]]*\]")
NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
FIELDS = ("name", "one_liner", "label", "role", "stack", "bullets", "link", "link_text", "dates", "notes", "polished_at",
          "imported_from")
PROJECT_SECTION = re.compile(r"\\section\{[^}]*Project[^}]*\}\s*\\resumeSubHeadingListStart", re.I)


# ---------------------------------------------------------------- storage

def load(path: Path | None = None) -> dict[str, dict]:
    path = path or PROJECTS
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _write(projects: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.copyfile(path, path.with_name(path.name + ".bak"))
    header = ("# Resume studio projects library (main.py studio). Your own projects; the automatic\n"
              "# pipeline never reads this file. Edit freely.\n")
    path.write_text(header + yaml.safe_dump(projects, sort_keys=False, allow_unicode=True, width=110),
                    encoding="utf-8")


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-") or "project"


def placeholders(entry: dict) -> list[str]:
    texts = [entry.get("name", ""), entry.get("one_liner", ""), entry.get("role", ""),
             *[b.get("text", "") if isinstance(b, dict) else b for b in entry.get("bullets") or []]]
    return [m.group(0) for t in texts for m in PLACEHOLDER.finditer(t or "")]


def _bullet(b) -> dict:
    """Bullets are {'text': studio text, 'latex': original LaTeX (projects imported from your .tex)}."""
    if isinstance(b, str):
        return {"text": b.strip()}
    out = {"text": str(b.get("text", "")).strip()}
    if b.get("latex"):
        out["latex"] = b["latex"]
    return out


def clean_entry(entry: dict) -> dict:
    out = {k: entry.get(k) for k in FIELDS if entry.get(k) not in (None, "", [])}
    out["name"] = str(entry.get("name", "")).strip()
    out["stack"] = [str(s).strip() for s in entry.get("stack") or [] if str(s).strip()]
    out["bullets"] = [b for b in (_bullet(b) for b in entry.get("bullets") or []) if b["text"]]
    return out


def save_project(entry: dict, path: Path | None = None, project_id: str | None = None) -> str:
    """Store (or replace) one project. Refuses [?] placeholders: fill them in or delete them."""
    path = path or PROJECTS
    entry = clean_entry(entry)
    if not entry["name"]:
        raise ValueError("a project needs a name")
    if not entry["bullets"]:
        raise ValueError("a project needs at least one bullet")
    left = placeholders(entry)
    if left:
        raise ValueError(f"fill in or delete the placeholders first: {', '.join(left)}")
    projects = load(path)
    pid = project_id or slug(entry["name"])
    if project_id is None:
        base, n = pid, 2
        while pid in projects:
            pid, n = f"{base}-{n}", n + 1
    projects[pid] = entry
    _write(projects, path)
    return pid


def delete_project(project_id: str, path: Path | None = None) -> bool:
    path = path or PROJECTS
    projects = load(path)
    if project_id not in projects:
        return False
    del projects[project_id]
    _write(projects, path)
    return True


def labels(projects: dict) -> list[str]:
    return sorted({p.get("label") for p in projects.values() if p.get("label")}, key=str.lower)


# ---------------------------------------------------------------- LaTeX

def _arg(s: str, pos: int) -> tuple[str, int]:
    """The brace group starting at or after pos: (content, index past it)."""
    start = s.index("{", pos)
    end = rb._balanced(s, start)
    return s[start + 1:end - 1], end


def _url(link: str) -> str:
    return link.replace("%", chr(92) + "%").replace("#", chr(92) + "#")


def heading_latex(p: dict) -> str:
    """The project's heading. With link_text the link goes on the right ("Live demo"), as some resumes
    lay it out; without it the project name is the link."""
    name = rb.escape(p.get("name", ""))
    link, link_text = p.get("link"), p.get("link_text")
    title = f"\\textbf{{\\href{{{_url(link)}}}{{{name}}}}}" if link and not link_text else f"\\textbf{{{name}}}"
    detail = " | ".join(x for x in (rb.escape(p.get("role", "")), rb.escape(", ".join(p.get("stack") or []))) if x)
    middle = f" $|$ \\emph{{{detail}}}" if detail else ""
    right = rb.escape(p.get("dates", ""))
    if link and link_text:
        demo = f"\\href{{{_url(link)}}}{{\\underline{{{rb.escape(link_text)}}}}}"
        right = f"\\small{{{right} $|$ {demo}}}" if right else f"\\small{demo}"
    return f"\\resumeProjectHeading{{{title}{middle}}}{{{right}}}"


def item_latex(item: dict) -> str:
    """Original LaTeX while the text is unchanged; your edited text otherwise."""
    if item.get("latex") and rb.latex_to_markup(item["latex"]) == item.get("text", "").strip():
        return item["latex"]
    return rb.markup_to_latex(item.get("text", ""))


def project_latex(p: dict, bullets: list[dict]) -> str:
    out = ["  " + heading_latex(p)]
    if bullets:
        out.append("  \\resumeItemListStart")
        out += [f"    \\resumeItem{{{item_latex(b)}}}" for b in bullets]
        out.append("  \\resumeItemListEnd")
    return "\n".join(out)


def parse_project_headings(tex: str, macros: dict | None = None) -> list[dict]:
    """Projects written in a .tex file: \\resumeProjectHeading{...}{dates or a link} + its bullet list.
    macros: your \\newcommand{\\x}{url} shortcuts, so a link written as \\href{\\x}{...} keeps its URL."""
    macros = macros or {}

    def expand(url: str) -> str:
        url = url.strip()
        return macros.get(url[1:], url) if url.startswith("\\") else url

    found, pos = [], 0
    while True:
        i = tex.find(r"\resumeProjectHeading", pos)
        if i == -1:
            return found
        head, after = _arg(tex, i + len(r"\resumeProjectHeading"))
        dates, after = _arg(tex, after)
        link_m = re.search(r"\\href\{([^}]*)\}\{([^}]*)\}", head)
        name = link_m.group(2) if link_m else (re.search(r"\\textbf\{([^{}]*)\}", head) or [None, ""])[1]
        detail_m = re.search(r"\\emph\{(.*)\}", head, re.S)
        detail = rb.latex_to_markup(detail_m.group(1)) if detail_m else ""
        role, _, stack_text = detail.partition("|") if "|" in detail else ("", "", detail)
        nxt = tex.find(r"\resumeProjectHeading", after)
        block = tex[after:nxt if nxt != -1 else len(tex)]
        lst = re.search(r"\\resumeItemListStart(.*?)\\resumeItemListEnd", block, re.S)
        bullets = [{"text": rb.latex_to_markup(b), "latex": b} for b in (rb._items(lst.group(1)) if lst else [])]
        link, link_text = (expand(link_m.group(1)) if link_m else ""), ""
        right_m = re.search(r"\\href\{([^}]*)\}\{((?:[^{}]|\{[^{}]*\})*)\}", dates)
        if right_m:          # a link on the right ("Live demo"), not on the name
            link, link_text = expand(right_m.group(1)), rb.latex_to_markup(right_m.group(2))
            dates = dates[:right_m.start()] + dates[right_m.end():]
        dates = re.sub(r"\\(small|footnotesize|scriptsize|normalsize)(?![A-Za-z])|\$\|\$", " ", dates)
        found.append({"name": rb.latex_to_markup(name), "role": role.strip(),
                      "stack": [s.strip() for s in stack_text.split(",") if s.strip()],
                      "link": link, "link_text": link_text, "dates": rb.latex_to_markup(dates),
                      "bullets": bullets})
        pos = after


def projects_section(tex: str) -> tuple[int, int] | None:
    """(start, end) of the projects list in a .tex or template; None without a projects section."""
    m = PROJECT_SECTION.search(tex)
    if not m:
        return None
    end = tex.find(r"\resumeSubHeadingListEnd", m.end())
    return (m.start(), end) if end != -1 else None


def _signature(p: dict) -> tuple:
    return (p.get("name", ""), p.get("role", ""), tuple(p.get("stack") or []),
            tuple(b["text"] if isinstance(b, dict) else b for b in p.get("bullets") or []))


def seed_from_templates(latex_dir: Path | None = None, path: Path | None = None) -> list[str]:
    """First run: import the projects in your .tex resumes' projects section, so the library isn't
    empty. A project your resumes describe differently is imported once per version, e.g.
    'shop' (from fullstack.tex) and 'shop-python-django' (from python_django.tex)."""
    latex_dir = latex_dir or rb.LATEX_DIR
    path = path or PROJECTS
    projects = load(path)
    added, changed = [], False
    for tex_file in sorted(latex_dir.glob("*.tex")):
        key = tex_file.stem
        tex = tex_file.read_text(encoding="utf-8")
        span = projects_section(tex)
        if not span:
            continue
        macros = dict(re.findall(r"\\newcommand\{\\([A-Za-z]+)\}\{([^{}#]*)\}", tex))
        for p in parse_project_headings(tex[span[0]:span[1]], macros):
            if not p["name"]:
                continue
            entry = clean_entry(p)
            same = next((pid for pid, e in projects.items() if _signature(e) == _signature(entry)), None)
            if same:
                if key not in projects[same].setdefault("imported_from", []):
                    projects[same]["imported_from"].append(key)
                    changed = True
                continue
            pid = slug(p["name"])
            if pid in projects:
                pid = f"{pid}-{slug(key)}"
                n = 2
                while pid in projects:
                    pid, n = f"{slug(p['name'])}-{slug(key)}-{n}", n + 1
            entry["imported_from"] = [key]
            projects[pid] = entry
            added.append(pid)
    if added or changed:
        _write(projects, path)
    return added


# ---------------------------------------------------------------- ranking

def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9+#]", "", (s or "").lower())


def _chip_in(chip: str, text: str) -> bool:
    return re.search(rf"(?<![\w]){re.escape(chip)}(?![\w])", text or "", re.I) is not None


def rank(jd: str, projects: dict, cfg: dict, top: int | None = None) -> list[dict]:
    """Projects ordered by how much of the job's stack they cover: [{id, score, matched}]."""
    asked = set(stack.extract(jd, cfg))
    out = []
    for pid, p in projects.items():
        chips = p.get("stack") or []
        chip_techs = set(stack.extract(", ".join(chips), cfg))
        body = " ".join(b.get("text", "") if isinstance(b, dict) else b for b in p.get("bullets") or [])
        body_techs = set(stack.extract(body, cfg)) - chip_techs
        literal = {c for c in chips if not stack.extract(c, cfg) and _chip_in(c, jd)}
        label_hit = bool(p.get("label")) and (bool(set(stack.extract(p["label"], cfg)) & asked)
                                               or _chip_in(p["label"], jd))
        matched = sorted(chip_techs & asked) + sorted(literal)
        score = 3 * len(chip_techs & asked) + 2 * len(literal) + len(body_techs & asked) + 2 * label_hit
        out.append({"id": pid, "score": score, "matched": matched})
    out.sort(key=lambda r: (-r["score"], projects[r["id"]].get("name", "").lower()))
    return out[:top] if top else out


# ---------------------------------------------------------------- polishing

def supported(chip: str, text: str, cfg: dict) -> bool:
    """Is this technology in the text: written the same way, the same stack-vocab technology, or a
    rough spelling from studio.stack_aliases ("dotnet core" supports "ASP.NET Core")?"""
    if _norm(chip) and _norm(chip) in _norm(text):
        return True
    for name, patterns in (cfg.get("studio", {}).get("stack_aliases") or {}).items():
        if _norm(name) == _norm(chip) and any(re.search(p, text or "", re.I) for p in patterns):
            return True
    techs = set(stack.extract(chip, cfg))
    return bool(techs) and techs <= set(stack.extract(text, cfg))


def check_polished(p: PolishedProject, notes: str, cfg: dict) -> tuple[dict, list[str], list[str]]:
    """(entry, notes for you, technologies the bullets name that your notes don't)."""
    shown, extra = [], []
    chips = []
    for chip in p.stack:
        if supported(chip, notes, cfg):
            chips.append(chip)
        else:
            shown.append(f"dropped {chip} from the stack: your notes don't mention it")
    note_numbers = set(NUMBER.findall(notes))
    bullets = []
    for b in p.bullets:
        def fix(m):
            if m.group(0) in note_numbers:
                return m.group(0)
            shown.append(f"replaced {m.group(0)} with [?]: your notes don't give that number")
            return "[?]"
        text = NUMBER.sub(fix, b)
        extra += [t for t in stack.extract(text, cfg) if t not in extra and not supported(t, notes, cfg)]
        bullets.append({"text": text})
    entry = {"name": p.name, "one_liner": p.one_liner, "label": p.label, "role": p.role,
             "stack": chips, "bullets": bullets}
    return entry, shown, extra


def polish_prompt(notes: str, existing_labels: list[str], label_hint: str = "", steer: str = "",
                  feedback: str = "") -> str:
    return (POLISH_PROMPT.read_text(encoding="utf-8")
            .replace("%%LABELS%%", ", ".join(existing_labels) or "(none yet)")
            .replace("%%LABEL_HINT%%", label_hint or "(none)")
            .replace("%%STEER%%", steer or "(none)")
            .replace("%%NOTES%%", notes.strip())
            .replace("%%FEEDBACK%%", feedback))


def polish(notes: str, cfg: dict, label_hint: str = "", link: str = "", dates: str = "", steer: str = "",
           path: Path | None = None, run=None, now: datetime | None = None) -> dict:
    """Rough notes -> a polished entry for you to review. Not saved. One retry if Claude names a
    technology your notes don't. Returns {'project': entry, 'notes': [...], 'usage': [...]}."""
    if not (notes or "").strip():
        raise ValueError("write some notes about the project first")
    existing = labels(load(path))
    usage, feedback = [], ""
    for attempt in range(2):
        parsed, u = studio_usage.call(polish_prompt(notes, existing, label_hint, steer, feedback),
                                      PolishedProject, cfg, model_key="polish_model", effort_key=None,
                                      run=run, now=now)
        usage.append(u)
        entry, shown, extra = check_polished(parsed, notes, cfg)
        if not extra:
            break
        feedback = ("\nYOUR LAST ANSWER named technologies the notes don't mention: " + ", ".join(extra)
                    + ". Remove them.\n")
    if extra:
        kept = [b for b in entry["bullets"] if not set(stack.extract(b["text"], cfg)) & set(extra)]
        if kept:
            entry["bullets"] = kept
            shown.append(f"removed bullets naming {', '.join(extra)}: your notes don't mention it")
        else:
            shown.append(f"the bullets name {', '.join(extra)}, which your notes don't mention: edit them before saving")
    entry.update({"notes": notes.strip(), "link": link.strip(), "dates": dates.strip(),
                  "polished_at": (now or datetime.now(timezone.utc)).date().isoformat()})
    if label_hint and not entry.get("label"):
        entry["label"] = label_hint
    return {"project": clean_entry(entry), "notes": shown, "usage": usage}
