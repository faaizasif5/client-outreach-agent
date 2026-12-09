"""Resume studio server (spec 11b): key (cookie), Host and Origin checks, and the phase 2 routes.
Real HTTP on 127.0.0.1 with Claude and Tectonic faked."""
import http.client
import json
import threading

import pytest

from pipeline import projects_library as plib
from tests.test_studio import DOTNET, PICK, fake_compile, fake_run, latex  # noqa: F401  (latex is a fixture)
from webui import server as ws

TOKEN = "test-token-123"


@pytest.fixture
def studio(latex, cfg, profile):   # noqa: F811
    s = ws.Studio(cfg, profile, token=TOKEN, latex_dir=latex, run=fake_run(PICK), compile_fn=fake_compile())
    srv = ws.make_server(s, 0)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield s
    srv.shutdown()
    srv.server_close()


def call(s, method, path, body=None, token=TOKEN, host=None, origin="same", raw=False):
    conn = http.client.HTTPConnection("127.0.0.1", s.port, timeout=10)
    headers = {"Host": host or f"127.0.0.1:{s.port}"}
    if token:
        headers["X-Studio-Token"] = token
    if origin == "same":
        origin = f"http://127.0.0.1:{s.port}" if method != "GET" else None
    if origin:
        headers["Origin"] = origin
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=data, headers=headers)
    res = conn.getresponse()
    payload = res.read()
    conn.close()
    if raw:
        return res.status, payload, dict(res.getheaders())
    return res.status, json.loads(payload or b"{}")


def test_requests_without_the_key_are_refused(studio):
    assert call(studio, "GET", "/api/state", token=None)[0] == 401
    assert call(studio, "GET", "/api/state", token="wrong")[0] == 401
    status, body, headers = call(studio, "GET", "/", token="old-key", raw=True)
    assert status == 401 and b"Open the studio's link once" in body       # a page, not JSON
    assert TOKEN.encode() not in body and "style-src 'self'" in headers["Content-Security-Policy"]


def cookie_call(s, path, cookie):
    conn = http.client.HTTPConnection("127.0.0.1", s.port, timeout=10)
    conn.request("GET", path, headers={"Host": f"127.0.0.1:{s.port}", "Cookie": cookie})
    res = conn.getresponse()
    body = res.read()
    conn.close()
    return res.status, body, dict(res.getheaders())


def test_the_printed_link_leaves_the_key_in_a_cookie_and_a_plain_address(studio):
    status, body, headers = call(studio, "GET", f"/?t={TOKEN}", token=None, raw=True)
    assert status == 303 and headers["Location"] == "/"                       # key out of the address bar
    cookie = headers["Set-Cookie"]
    assert cookie.startswith(f"studio_key={TOKEN};")
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie and "Path=/" in cookie
    status, body, headers = cookie_call(studio, "/", f"studio_key={TOKEN}")
    assert status == 200 and b"Resume studio" in body and "script-src 'self'" in headers["Content-Security-Policy"]
    assert cookie_call(studio, "/api/state", f"other=1; studio_key={TOKEN}")[0] == 200
    assert cookie_call(studio, "/api/state", "studio_key=wrong")[0] == 401
    assert cookie_call(studio, "/api/state", "studio_key")[0] == 401           # malformed cookie header
    status, body, headers = call(studio, "GET", "/?t=wrong", token=None, raw=True)
    assert status == 401 and "Set-Cookie" not in headers                       # no cookie for a wrong key


def test_the_key_is_made_once_and_kept(tmp_path):
    path = tmp_path / "data" / "studio_key"
    key = ws.studio_key(path)
    assert len(key) >= 32 and ws.studio_key(path) == key                      # same after a restart
    path.write_text("short", encoding="utf-8")
    assert ws.studio_key(path) not in ("short", key)                          # too short: a new one


def test_other_sites_and_hosts_are_refused(studio):
    assert call(studio, "GET", "/api/state", host="evil.test")[0] == 403            # DNS rebinding
    assert call(studio, "POST", "/api/projects", {"entry": DOTNET}, origin="http://evil.test")[0] == 403
    assert call(studio, "POST", "/api/projects", {"entry": DOTNET}, origin=None)[0] == 403
    assert call(studio, "GET", "/api/state", origin="http://evil.test")[0] == 403


def test_static_files_need_no_token_but_only_known_names(studio):
    status, body, headers = call(studio, "GET", "/static/app.js", token=None, raw=True)
    assert status == 200 and headers["Content-Type"].startswith("text/javascript")
    assert call(studio, "GET", "/static/../server.py", token=None)[0] == 404          # not a static name
    assert call(studio, "GET", "/static/server.py")[0] == 404


def test_state_and_projects_library(studio):
    status, state = call(studio, "GET", "/api/state")
    assert status == 200 and state["resume_options"] == ["fullstack"]
    assert state["usage"]["cap"] == 20 and state["usage"]["calls"] == 0

    status, lib = call(studio, "GET", "/api/projects")                               # first use imports from .tex
    assert status == 200 and list(lib["projects"]) == ["bookingapp"]

    status, saved = call(studio, "POST", "/api/projects", {"entry": DOTNET})
    assert status == 201 and saved["id"] == "inventory-api"
    status, err = call(studio, "POST", "/api/projects", {"entry": dict(DOTNET, bullets=["[? users] served"])})
    assert status == 400 and "placeholders" in err["error"]
    assert call(studio, "POST", "/api/projects", {"entry": DOTNET, "id": "nope"})[0] == 404
    status, edited = call(studio, "POST", "/api/projects", {"entry": dict(DOTNET, role="Lead"), "id": "inventory-api"})
    assert status == 201 and plib.load()["inventory-api"]["role"] == "Lead"
    assert call(studio, "DELETE", "/api/projects/inventory-api")[0] == 200
    assert call(studio, "DELETE", "/api/projects/inventory-api")[0] == 404


def test_polish_returns_an_unsaved_entry(studio):
    studio.run = fake_run({"name": "Inventory API", "stack": ["ASP.NET Core", "Rust"],
                           "bullets": ["Built it in ASP.NET Core."]})
    status, out = call(studio, "POST", "/api/projects/polish", {"notes": "dotnet core api", "label_hint": ".NET"})
    assert status == 200 and out["project"]["stack"] == ["ASP.NET Core"] and out["project"]["label"] == ".NET"
    assert not plib.PROJECTS.exists() or "inventory-api" not in plib.load()
    assert call(studio, "POST", "/api/projects/polish", {"notes": "  "})[0] == 400


def test_new_session_files_and_recompile(studio):
    status, s = call(studio, "POST", "/api/sessions", {"jd": "Django and Vue", "company": "Acme", "title": "Engineer"})
    assert status == 201 and s["versions"][0]["pdf"] == "v1/resume.pdf"
    status, listed = call(studio, "GET", "/api/sessions")
    assert [x["id"] for x in listed] == [s["id"]]
    status, pdf, headers = call(studio, "GET", f"/api/sessions/{s['id']}/file/v1/resume.pdf", raw=True)
    assert status == 200 and pdf.startswith(b"%PDF") and headers["Content-Type"] == "application/pdf"
    assert "Content-Security-Policy" not in headers
    status, tex, headers = call(studio, "GET", f"/api/sessions/{s['id']}/file/v1/resume.tex", raw=True)
    assert status == 200 and "attachment" in headers["Content-Disposition"]
    assert call(studio, "GET", f"/api/sessions/{s['id']}/file/session.json")[0] == 404
    assert call(studio, "GET", f"/api/sessions/{s['id']}/file/..%2F..%2Fusage.json")[0] == 404

    status, r = call(studio, "POST", f"/api/sessions/{s['id']}/compile")
    assert status == 200 and r["version"]["n"] == 2 and len(r["session"]["versions"]) == 2
    assert call(studio, "GET", "/api/sessions/no-such")[0] == 400


def test_empty_job_description_and_daily_cap(studio, cfg):
    status, err = call(studio, "POST", "/api/sessions", {"jd": " "})
    assert status == 400 and "job description" in err["error"]
    studio.cfg["studio"]["max_claude_calls_per_day"] = 0
    status, err = call(studio, "POST", "/api/sessions", {"jd": "Django"})
    assert status == 429 and "used up" in err["error"]


def test_bad_bodies(studio):
    conn = http.client.HTTPConnection("127.0.0.1", studio.port, timeout=10)
    conn.request("POST", "/api/projects", body=b"not json",
                 headers={"Host": f"127.0.0.1:{studio.port}", "Origin": f"http://127.0.0.1:{studio.port}",
                          "X-Studio-Token": TOKEN, "Content-Type": "application/json"})
    assert conn.getresponse().status == 400
    conn.close()
    assert call(studio, "POST", "/api/projects", {"entry": "x"})[0] == 400


def test_editor_routes_save_switch_restore_material(studio):
    status, s = call(studio, "POST", "/api/sessions", {"jd": "Django", "company": "Acme"})
    sid = s["id"]
    status, mat = call(studio, "GET", f"/api/sessions/{sid}/material")
    assert status == 200 and mat["sections"][0]["title"] == "Example Software House"

    draft = s["draft"]
    draft["summary"]["text"] = "Edited by me, with 99 numbers and Rust."
    status, saved = call(studio, "POST", f"/api/sessions/{sid}/draft", {"draft": draft})
    assert status == 200 and saved["draft"]["summary"]["text"] == draft["summary"]["text"]
    assert call(studio, "POST", f"/api/sessions/{sid}/draft", {"draft": {"resume_key": "x"}})[0] == 400

    status, r = call(studio, "POST", f"/api/sessions/{sid}/compile")
    assert r["version"]["n"] == 2
    status, back = call(studio, "POST", f"/api/sessions/{sid}/restore", {"n": 1})
    assert status == 200 and back["draft"] == back["versions"][0]["draft"]
    assert call(studio, "POST", f"/api/sessions/{sid}/restore", {"n": "1"})[0] == 400
    assert call(studio, "POST", f"/api/sessions/{sid}/base", {"resume_key": "nope"})[0] == 400
    status, switched = call(studio, "POST", f"/api/sessions/{sid}/base", {"resume_key": "fullstack"})
    assert status == 200 and switched["draft"]["resume_key"] == "fullstack"


def test_ask_claude_review_approve_and_bank_routes(studio, cfg):
    from tests.test_studio import REVISION
    status, s = call(studio, "POST", "/api/sessions", {"jd": "Django", "company": "Acme"})
    sid = s["id"]
    studio.run = fake_run(REVISION)
    status, s = call(studio, "POST", f"/api/sessions/{sid}/ask", {"instruction": "Lean on Django"})
    assert status == 200 and len(s["proposal"]["changes"]) == 3
    assert call(studio, "POST", f"/api/sessions/{sid}/proposal", {"accept": "all"})[0] == 400
    status, r = call(studio, "POST", f"/api/sessions/{sid}/proposal", {"accept": [2]})
    assert status == 200 and r["version"]["n"] == 2 and r["session"]["proposal"] is None
    assert "**Django**" in r["session"]["draft"]["sections"]["example"][1]["text"]

    status, b = call(studio, "POST", f"/api/sessions/{sid}/bank", {"section": "example", "text": "Mine."})
    assert status == 200 and b["bank_id"] == "example-s1"
    status, b = call(studio, "POST", f"/api/sessions/{sid}/bank", {"project": "bookingapp", "text": "Mine too."})
    assert status == 200 and b["project"]["bullets"][-1]["text"] == "Mine too."

    status, c = call(studio, "GET", f"/api/sessions/{sid}/changes")
    assert status == 200 and c["sections"][0]["added"]
    assert call(studio, "POST", f"/api/sessions/{sid}/approve")[0] == 400            # not in review yet
    assert call(studio, "POST", f"/api/sessions/{sid}/review")[1]["status"] == "review"
    assert call(studio, "POST", f"/api/sessions/{sid}/ask", {"instruction": "x"})[0] == 400
    status, s = call(studio, "POST", f"/api/sessions/{sid}/approve")
    assert status == 200 and s["status"] == "approved" and s["approved"]["version"] == 2
    status, pdf, _ = call(studio, "GET", f"/api/sessions/{sid}/file/{s['approved']['pdf']}", raw=True)
    assert status == 200 and pdf.startswith(b"%PDF")
    assert call(studio, "POST", f"/api/sessions/{sid}/edit")[1]["status"] == "draft"


def test_discard_moves_the_job_out_of_the_studio(studio, tmp_path):
    status, session = call(studio, "POST", "/api/sessions", {"jd": "Build APIs in Python.", "company": "Acme"})
    sid = session["id"]
    status, body = call(studio, "DELETE", f"/api/sessions/{sid}")
    assert status == 200 and body == {"discarded": sid}
    assert all(s["id"] != sid for s in call(studio, "GET", "/api/sessions")[1])
    assert call(studio, "GET", f"/api/sessions/{sid}")[0] == 400
    assert call(studio, "DELETE", f"/api/sessions/{sid}")[0] == 400   # already gone


def test_a_second_studio_gets_its_own_port(studio):
    port = studio.port
    with pytest.raises(OSError):
        ws.make_server(studio, port)   # taken: serve() then falls back to a free port
    other = ws.make_server(studio, 0)
    try:
        assert other.server_address[1] != port
    finally:
        other.server_close()
