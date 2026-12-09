"""Resume studio server (spec section 11b): Python's built-in http.server on 127.0.0.1 only.

Any web page open in your browser can send requests to localhost, so every request must carry the
studio's key, the Host must be this server, and a request with an Origin header must come from this
server. The key is random, made once and kept in data/studio_key (delete the file for a new one), so it
stays the same across restarts. The printed link carries it once (?t=): the server swaps it for an
HttpOnly, SameSite=Strict cookie and sends the browser on to the plain address, which then works on
its own. Scripts and tests may send it as the X-Studio-Token header instead.

Routes (JSON unless noted):
  GET    /                                  the page (?t=<key> sets the cookie, then redirects to /)
  GET    /static/<file>                     app.css, app.js
  GET    /api/state                         resume options, Claude usage today, labels
  GET    /api/sessions                      list
  POST   /api/sessions                      {jd, company, title, resume_key} -> new session (Claude + compile)
  GET    /api/sessions/<id>                 one session
  POST   /api/sessions/<id>/compile         compile the current draft as the next version
  POST   /api/sessions/<id>/draft           {draft} -> save your edits (never checked, only their shape)
  POST   /api/sessions/<id>/base            {resume_key} -> start from another base resume
  POST   /api/sessions/<id>/restore         {n} -> the draft of version n becomes the current draft
  GET    /api/sessions/<id>/material        section titles + bank bullets, projects library
  GET    /api/sessions/<id>/changes         what this resume changes from its base resume (review)
  POST   /api/sessions/<id>/ask             {instruction} -> Claude's proposed changes (stored, not applied)
  POST   /api/sessions/<id>/proposal        {accept: [ids]} -> apply those (none: discard) and compile
  POST   /api/sessions/<id>/review|edit|approve   Draft -> In review -> Approved; edit goes back to Draft
  POST   /api/sessions/<id>/bank            {section, text} or {project, text} -> save a bullet you wrote
  DELETE /api/sessions/<id>                  discard the job: its folder is deleted for good
  GET    /api/sessions/<id>/file/<path>     vN/resume.pdf | vN/resume.tex | final/<name>.pdf (file)
  GET    /api/projects                      library + labels (imports from your .tex on first use)
  POST   /api/projects/polish               {notes, label_hint, link, dates, steer} -> polished entry (not saved)
  POST   /api/projects                      {entry, id?} -> saved id
  DELETE /api/projects/<id>"""
import json
import logging
import os
import re
import secrets
import socket
import threading
import traceback
import webbrowser
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from pipeline import claude_cli, studio_usage, tailor
from pipeline import projects_library as plib

STATIC = Path(__file__).resolve().parent / "static"
STATIC_FILES = {"app.css": "text/css; charset=utf-8", "app.js": "text/javascript; charset=utf-8"}
MAX_BODY = 1_000_000
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "frame-src 'self'; object-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'")
log = logging.getLogger("outreach_agent.studio")


COOKIE = "studio_key"


def studio_key(path: Path) -> str:
    """The studio's key, made once: the same key after a restart means your bookmark keeps working."""
    try:
        key = path.read_text(encoding="utf-8").strip()
        if len(key) >= 32:
            return key
    except OSError:
        pass
    key = secrets.token_urlsafe(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(key, encoding="utf-8")
    return key


class Studio:
    """What the handler needs. Tests inject run (Claude) and compile_fn (Tectonic)."""

    def __init__(self, cfg: dict, profile: dict, token: str | None = None, latex_dir=None, run=None,
                 compile_fn=None):
        self.cfg, self.profile = cfg, profile
        self.token = token or secrets.token_urlsafe(24)
        self.latex_dir, self.run, self.compile_fn = latex_dir, run, compile_fn
        self.port = 0
        self.lock = threading.Lock()   # session.json read-modify-write

    def allowed_hosts(self) -> set[str]:
        return {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class Handler(BaseHTTPRequestHandler):
    server_version = "ResumeStudio"
    sys_version = ""

    @property
    def studio(self) -> Studio:
        return self.server.studio

    def log_message(self, fmt, *args):   # no URLs (they carry the token) in the console
        log.debug("%s %s", self.command, urlsplit(self.path).path)

    # ------------------------------------------------------------ checks

    def _guard(self) -> None:
        if self.headers.get("Host", "") not in self.studio.allowed_hosts():
            raise ApiError(403, "wrong host")
        origin = self.headers.get("Origin")
        if origin and origin.removeprefix("http://") not in self.studio.allowed_hosts():
            raise ApiError(403, "requests from other sites are refused")
        if self.command != "GET" and not origin:
            raise ApiError(403, "missing Origin")
        if self.command == "GET" and urlsplit(self.path).path.startswith("/static/"):
            return   # the page's own CSS and JS: nothing private in them
        if not self._key_ok():
            raise ApiError(401, "missing or wrong key: open the link main.py studio printed")

    def _given_keys(self) -> list[str]:
        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get("Cookie") or "")
        except CookieError:
            pass
        query = parse_qs(urlsplit(self.path).query)
        return [k for k in (self.headers.get("X-Studio-Token"), (query.get("t") or [""])[0],
                            cookies[COOKIE].value if COOKIE in cookies else "") if k]

    def _key_ok(self) -> bool:
        want = self.studio.token.encode()
        return any(secrets.compare_digest(k.encode(), want) for k in self._given_keys())

    def _keep_key_and_go_home(self) -> None:
        """The printed link: keep the key in a cookie, then reload without it in the address bar."""
        self.send_response(303)
        self.send_header("Location", "/")   # the browser keeps any #/... part of the link
        self.send_header("Set-Cookie", f"{COOKIE}={self.studio.token}; Path=/; HttpOnly; SameSite=Strict; "
                                       f"Max-Age={400 * 24 * 3600}")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise ApiError(413, "request too large")
        if not length:
            return {}
        if "application/json" not in self.headers.get("Content-Type", ""):
            raise ApiError(415, "send JSON")
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ApiError(400, "invalid JSON")
        if not isinstance(data, dict):
            raise ApiError(400, "send a JSON object")
        return data

    # ------------------------------------------------------------ responses

    def _headers(self, status: int, ctype: str, length: int, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if ctype.startswith("text/html"):   # not on PDFs: a CSP can stop the browser's PDF viewer
            self.send_header("Content-Security-Policy", CSP)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def _json(self, data, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._headers(status, "application/json; charset=utf-8", len(body))
        self.wfile.write(body)

    def _stale_link(self) -> None:
        body = ("<!DOCTYPE html><html lang='en'><meta charset='utf-8'><title>Resume studio</title>"
                "<link rel='stylesheet' href='/static/app.css'>"
                "<body><main class='stale-link'>"
                "<h1>Open the studio's link once</h1>"
                "<p>This browser doesn't have the studio's key yet, or the key was changed. Open the "
                "link that <code>main.py studio</code> printed (the one with <code>?t=</code>). After "
                "that, this plain address works on its own, also after a restart.</p>"
                "</main></body></html>").encode("utf-8")
        self._headers(401, "text/html; charset=utf-8", len(body))
        self.wfile.write(body)

    def _file(self, path: Path, ctype: str, download_name: str | None = None) -> None:
        data = path.read_bytes()
        extra = {"Content-Disposition": f'attachment; filename="{download_name}"'} if download_name else None
        self._headers(200, ctype, len(data), extra)
        self.wfile.write(data)

    # ------------------------------------------------------------ dispatch

    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def do_DELETE(self):
        self._handle()

    def _handle(self) -> None:
        try:
            self._guard()
            self._route(urlsplit(self.path).path)
        except ApiError as e:
            if e.status == 401 and self.command == "GET" and urlsplit(self.path).path == "/":
                return self._stale_link()   # a browser without the key: say what to do, in words
            self._json({"error": str(e)}, e.status)
        except studio_usage.StudioLimit as e:
            self._json({"error": str(e)}, 429)
        except claude_cli.ClaudeAuthError as e:
            self._json({"error": f"Claude isn't logged in: {e}"}, 503)
        except claude_cli.ClaudeError as e:
            self._json({"error": f"Claude didn't return a usable answer: {e}"[:600]}, 502)
        except (tailor.StudioError, ValueError) as e:
            self._json({"error": str(e)}, 400)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            log.error("studio request failed: %s\n%s", e, traceback.format_exc())
            self._json({"error": f"{type(e).__name__}: {e}"[:400]}, 500)

    def _route(self, path: str) -> None:
        m, s = self.command, self.studio
        if m == "GET" and path == "/":
            if parse_qs(urlsplit(self.path).query).get("t"):
                return self._keep_key_and_go_home()
            return self._file(STATIC / "index.html", "text/html; charset=utf-8")
        if m == "GET" and path.startswith("/static/"):
            name = path.removeprefix("/static/")
            if name not in STATIC_FILES:
                raise ApiError(404, "not found")
            return self._file(STATIC / name, STATIC_FILES[name])
        if m == "GET" and path == "/api/state":
            return self._json(self._state())

        if path == "/api/sessions":
            if m == "GET":
                return self._json(tailor.list_sessions())
            if m == "POST":
                b = self._body()
                session = tailor.new_session(str(b.get("jd", "")), s.cfg, s.profile, company=str(b.get("company", "")),
                                             title=str(b.get("title", "")),
                                             resume_key=str(b.get("resume_key") or "auto"),
                                             latex_dir=s.latex_dir, run=s.run, compile_fn=s.compile_fn)
                return self._json(session, 201)
        sm = re.fullmatch(r"/api/sessions/([a-z0-9-]+)(/compile|/draft|/base|/restore|/material|/changes|/ask|/proposal|/review|/edit|/approve|/bank|/file/(.+))?", path)
        if sm:
            sid, action = sm.group(1), sm.group(2)
            if m == "GET" and not action:
                return self._json(tailor.load_session(sid))
            if m == "DELETE" and not action:
                with s.lock:
                    tailor.discard_session(sid)
                return self._json({"discarded": sid})
            if m == "GET" and action == "/material":
                return self._json(tailor.material(tailor.load_session(sid)["draft"]["resume_key"], s.latex_dir))
            if m == "GET" and action == "/changes":
                return self._json(tailor.changes_from_base(tailor.load_session(sid), s.latex_dir))
            if m == "POST" and action == "/ask":   # the Claude call runs outside the lock: edits keep saving
                b = self._body()
                proposal = tailor.revise(tailor.load_session(sid), str(b.get("instruction", "")), s.cfg, s.profile,
                                         s.latex_dir, run=s.run, save=False)
                with s.lock:
                    session = tailor.load_session(sid)
                    if session["status"] != "draft":
                        raise ApiError(409, "this resume left editing while Claude was working")
                    session["proposal"] = proposal
                    tailor.save_session(session)
                return self._json(session)
            if m == "POST" and action == "/bank":
                b = self._body()
                if isinstance(b.get("project"), str):
                    return self._json({"project": tailor.save_project_bullet(b["project"], str(b.get("text", "")))})
                return self._json({"bank_id": tailor.save_to_bank(str(b.get("section", "")), str(b.get("text", "")))})
            if m == "POST" and action in ("/proposal", "/review", "/edit", "/approve"):
                b = self._body()
                with s.lock:
                    session = tailor.load_session(sid)
                    if action == "/proposal":
                        accept = b.get("accept", [])
                        if not isinstance(accept, list) or not all(isinstance(a, int) for a in accept):
                            raise ApiError(400, "send the accepted change ids as 'accept'")
                        skipped = tailor.apply_proposal(session, accept)
                        version = (tailor.compile_version(session, s.cfg, s.latex_dir, compile_fn=s.compile_fn)
                                   if accept else None)
                        return self._json({"session": session, "skipped": skipped, "version": version})
                    if action == "/review":
                        tailor.to_review(session)
                    elif action == "/edit":
                        tailor.back_to_draft(session)
                    else:
                        tailor.approve(session, s.cfg)
                return self._json(session)
            if m == "POST" and action in ("/compile", "/draft", "/base", "/restore"):
                b = self._body()
                with s.lock:
                    session = tailor.load_session(sid)
                    if action == "/compile":
                        version = tailor.compile_version(session, s.cfg, s.latex_dir, compile_fn=s.compile_fn)
                        return self._json({"session": session, "version": version})
                    if action == "/draft":
                        tailor.update_draft(session, b.get("draft"))
                    elif action == "/base":
                        tailor.switch_base(session, str(b.get("resume_key", "")), s.latex_dir)
                    else:
                        n = b.get("n")
                        if not isinstance(n, int):
                            raise ApiError(400, "send the version number as 'n'")
                        tailor.restore_version(session, n)
                return self._json(session)
            if m == "GET" and sm.group(3):
                return self._session_file(sid, unquote(sm.group(3)))

        if path == "/api/projects":
            if m == "GET":
                if not plib.PROJECTS.exists():
                    plib.seed_from_templates(s.latex_dir)
                lib = plib.load()
                return self._json({"projects": lib, "labels": plib.labels(lib)})
            if m == "POST":
                b = self._body()
                entry = b.get("entry")
                if not isinstance(entry, dict):
                    raise ApiError(400, "send the project as 'entry'")
                pid = b.get("id") or None
                if pid is not None and (not isinstance(pid, str) or pid not in plib.load()):
                    raise ApiError(404, "no such project")
                return self._json({"id": plib.save_project(entry, project_id=pid)}, 201)
        if m == "POST" and path == "/api/projects/polish":
            b = self._body()
            return self._json(plib.polish(str(b.get("notes", "")), s.cfg, label_hint=str(b.get("label_hint", "")),
                                          link=str(b.get("link", "")), dates=str(b.get("dates", "")),
                                          steer=str(b.get("steer", "")), run=s.run))
        pm = re.fullmatch(r"/api/projects/([a-z0-9-]+)", path)
        if pm and m == "DELETE":
            if not plib.delete_project(pm.group(1)):
                raise ApiError(404, "no such project")
            return self._json({"deleted": pm.group(1)})
        raise ApiError(404, "not found")

    def _state(self) -> dict:
        s = self.studio
        usage = studio_usage.today()
        lib = plib.load()
        options = tailor.resume_options(s.latex_dir)
        # "Start from" begins on your first resume in profile.yaml, so its layout is kept unless you pick another
        first = next((k for k in (s.profile.get("resumes") or {}) if k in options), options[0] if options else "auto")
        return {"resume_options": options, "default_resume": first,
                "usage": {**usage, "cap": int(s.cfg["studio"]["max_claude_calls_per_day"])},
                "labels": plib.labels(lib),
                "resume_filename": s.cfg["outreach"]["attachment_filename"],
                "allow_jd_additions": bool(s.cfg["studio"].get("allow_jd_additions"))}

    def _session_file(self, sid: str, rel: str) -> None:
        base = tailor.session_dir(sid).resolve()
        target = (base / rel).resolve()
        if base not in target.parents or not target.is_file():
            raise ApiError(404, "no such file")
        if not re.fullmatch(r"(v\d+/resume\.(pdf|tex)|final/[^/]+\.pdf)", rel):
            raise ApiError(404, "no such file")
        if target.suffix == ".tex":
            return self._file(target, "application/x-tex; charset=utf-8", f"{sid}.tex")
        self._file(target, "application/pdf")


class StudioServer(ThreadingHTTPServer):
    """A port in use stays in use. On Windows SO_REUSEADDR (http.server's default) lets a second studio
    bind the same port, so links would reach whichever one answers; ask for the port exclusively."""
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def make_server(studio: Studio, port: int = 0) -> ThreadingHTTPServer:
    server = StudioServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    server.studio = studio
    studio.port = server.server_address[1]
    return server


def serve(studio: Studio, port: int = 8765, open_browser: bool = True) -> None:
    try:
        server = make_server(studio, port)
    except OSError:   # the port is taken: any free one
        server = make_server(studio, 0)
    home = f"http://127.0.0.1:{studio.port}/"
    keyed = f"{home}?t={studio.token}"
    print(f"Resume studio: {home}\n"
          f"First time in this browser: open {keyed}\n"
          f"(it remembers the key, so after that the plain address works, also after a restart)\n"
          f"Keep this window open; Ctrl+C stops it.", flush=True)
    if open_browser:
        webbrowser.open(keyed)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
