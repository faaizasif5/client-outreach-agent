import json
from datetime import timedelta

import pytest

from outputs import notify
from pipeline import schedule
from tests.conftest import NOW


@pytest.mark.parametrize("counts,message,priority", [
    ({"drafts_created": 6, "kits_created": 2, "uncertain": 3},
     "6 drafts ready + 2 new portal jobs in the tracker. 3 jobs to review.", "default"),
    ({}, "No new matches today.", "low"),
    ({"replies": 1}, "New reply on 1 outreach email.", "high"),
    ({"failed_attempts": 3, "error_type": "ClaudeError"}, "Job agent failed today: ClaudeError.", "high"),
])
def test_messages(counts, message, priority):
    note = notify.compose(counts)
    assert (note["message"], note["priority"]) == (message, priority)


def test_body_never_contains_job_details():
    counts = {"drafts_created": 2, "kits_created": 1, "uncertain": 0, "company": "Acme", "title": "Backend"}
    note = notify.compose(counts)
    assert "Acme" not in json.dumps(note) and "Backend" not in json.dumps(note)


class Resp:
    def __init__(self, ok=True):
        self.ok = ok

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError("500")


def test_send_headers_and_failure_never_raises():
    calls = []

    def post(url, data, headers, timeout):
        calls.append((url, data, headers))
        return Resp()
    assert notify.send({"drafts_created": 1, "kits_created": 1}, topic="t123", enabled=True,
                       server="https://ntfy.sh", sheet_url="https://docs.google.com/x", post=post)
    url, data, headers = calls[0]
    assert url == "https://ntfy.sh/t123" and headers["Click"] == notify.GMAIL_DRAFTS
    assert headers["Actions"] == "view, Open tracker, https://docs.google.com/x"

    def down(*a, **k):
        raise ConnectionError("ntfy down")
    assert notify.send({}, topic="t", enabled=True, server="https://ntfy.sh", post=down) is False
    assert notify.send({}, topic="t", enabled=False, server="https://ntfy.sh", post=post) is False


def _run(conn, at, status):
    conn.execute("INSERT INTO runs (run_id, started_at, status) VALUES (?,?,?)",
                 (at.isoformat(), at.strftime("%Y-%m-%dT%H:%M:%SZ"), status))


def test_next_run_is_24_hours_after_the_last_successful_one(conn):
    assert schedule.guard_reason(conn, NOW, 3) is None
    _run(conn, NOW, "success")                                       # 11:00 local (UTC+5)
    assert schedule.guard_reason(conn, NOW + timedelta(hours=3), 3) == "last successful run was 3h ago (next after 24h)"
    # local midnight no longer starts a new run (NOW is 11:00 local; +14h is 01:00 next day)
    assert schedule.guard_reason(conn, NOW + timedelta(hours=14), 3) == "last successful run was 14h ago (next after 24h)"
    assert schedule.guard_reason(conn, NOW + timedelta(hours=23, minutes=45), 3) is not None
    assert schedule.guard_reason(conn, NOW + timedelta(hours=24), 3) is None
    assert schedule.guard_reason(conn, NOW + timedelta(hours=6), 3, gap_hours=6) is None


def test_failed_runs_retry_until_max_attempts(conn):
    for i in range(2):
        _run(conn, NOW + timedelta(minutes=i), "failed")
    assert schedule.guard_reason(conn, NOW + timedelta(hours=1), 3) is None
    _run(conn, NOW + timedelta(minutes=5), "failed")
    assert schedule.guard_reason(conn, NOW + timedelta(hours=1), 3) == "3 failed attempts in the last 24h"
    # midnight doesn't reset the count; the oldest failure dropping out of the 24h window does
    assert schedule.guard_reason(conn, NOW + timedelta(hours=14), 3) == "3 failed attempts in the last 24h"
    assert schedule.guard_reason(conn, NOW + timedelta(hours=24, minutes=1), 3) is None


def test_failures_before_the_last_success_do_not_count(conn):
    for i in range(3):
        _run(conn, NOW + timedelta(minutes=i), "failed")
    _run(conn, NOW + timedelta(hours=1), "success")
    assert schedule.failed_attempts(conn, NOW + timedelta(hours=2)) == 0
    assert schedule.guard_reason(conn, NOW + timedelta(hours=25), 3) is None


def test_lock(tmp_path):
    lock = tmp_path / "run.lock"
    with schedule.run_lock(lock, 60) as held:
        assert held
        with schedule.run_lock(lock, 60) as second:
            assert not second
    assert not lock.exists()


def test_stale_lock_cleared(tmp_path):
    import os
    import time
    lock = tmp_path / "run.lock"
    lock.write_text("{}")
    old = time.time() - 2 * 3600
    os.utime(lock, (old, old))
    with schedule.run_lock(lock, 60) as held:
        assert held


class FakeSchtasks:
    """Stands in for schtasks.exe: tracks the task's state, never touches the real scheduler."""
    def __init__(self, installed=True):
        self.status, self.calls = ("Ready" if installed else None), []

    def __call__(self, *args):
        import subprocess
        self.calls.append(args)
        if self.status is None:
            return subprocess.CompletedProcess(args, 1, "", "ERROR: The system cannot find the file specified.")
        if args[0] == "/Change":
            self.status = "Ready" if "/ENABLE" in args else "Disabled"
            return subprocess.CompletedProcess(args, 0, "SUCCESS", "")
        return subprocess.CompletedProcess(args, 0, f'"\\ClientOutreachAgent","N/A","{self.status}"\n', "")


def test_scheduler_off_and_on(monkeypatch, capsys):
    import main
    fake = FakeSchtasks()
    monkeypatch.setattr(schedule, "_schtasks", fake)
    assert main.main(["scheduler", "off"]) == 0
    assert "ClientOutreachAgent: Disabled" in capsys.readouterr().out
    assert ("/Change", "/TN", "ClientOutreachAgent", "/DISABLE") in fake.calls
    assert main.main(["scheduler"]) == 0                      # status is the default
    assert "Disabled" in capsys.readouterr().out
    assert main.main(["scheduler", "on"]) == 0
    assert "ClientOutreachAgent: Ready" in capsys.readouterr().out


def test_scheduler_not_installed_and_bad_action(monkeypatch, capsys):
    import main
    monkeypatch.setattr(schedule, "_schtasks", FakeSchtasks(installed=False))
    assert main.main(["scheduler", "status"]) == 0
    assert "not installed" in capsys.readouterr().out
    assert main.main(["scheduler", "off"]) == 1
    assert "install_task.ps1" in capsys.readouterr().out
    assert main.main(["scheduler", "pause"]) == 2


def test_crash_is_recorded_and_expired_google_login_alerts_once(conn, cfg):
    import main
    from outputs.gmail_client import NeedsSetup
    sent = []
    alert = lambda message, **k: sent.append(message)              # noqa: E731
    for hour in range(3):
        main.record_crash(conn, cfg, NOW + timedelta(hours=hour), NeedsSetup("expired"), alert=alert)
    rows = conn.execute("SELECT status, errors FROM runs").fetchall()
    assert [r["status"] for r in rows] == ["failed"] * 3 and "NeedsSetup" in rows[0]["errors"]
    assert len(sent) == 1 and "setup-google" in sent[0]                # first failure only
    assert schedule.guard_reason(conn, NOW + timedelta(hours=4), 3) == "3 failed attempts in the last 24h"


def test_other_crash_alerts_on_last_attempt_and_updates_running_row(conn, cfg):
    import main
    run_id = NOW.astimezone(main.schedule.local_tz()).strftime("%Y%m%dT%H%M%S%z")
    conn.execute("INSERT INTO runs (run_id, started_at, status) VALUES (?, ?, 'running')", (run_id, NOW.isoformat()))
    sent = []
    for hour in range(3):
        main.record_crash(conn, cfg, NOW + timedelta(hours=hour), RuntimeError("boom"),
                          alert=lambda message, **k: sent.append(message))
    assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 3     # first one updated, not duplicated
    assert len(sent) == 1 and "crashed 3 times" in sent[0]


def test_expired_refresh_token_becomes_needs_setup(tmp_path, monkeypatch):
    from google.auth.exceptions import RefreshError
    from google.oauth2.credentials import Credentials
    from outputs import gmail_client
    token = tmp_path / "token.json"
    token.write_text('{"refresh_token": "r", "client_id": "c", "client_secret": "s", "token": "t", '
                     '"expiry": "2020-01-01T00:00:00Z"}')

    def refuse(self, request):
        raise RefreshError("invalid_grant: Token has been expired or revoked.")
    monkeypatch.setattr(Credentials, "refresh", refuse)
    with pytest.raises(gmail_client.NeedsSetup, match="setup-google"):
        gmail_client.load_credentials(tmp_path / "credentials.json", token)


def test_setup_google_signs_in_again_when_refresh_fails(tmp_path, monkeypatch):
    from google.auth.exceptions import RefreshError
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib import flow
    from outputs import gmail_client
    token = tmp_path / "token.json"
    token.write_text('{"refresh_token": "r", "client_id": "c", "client_secret": "s", "token": "t", '
                     '"expiry": "2020-01-01T00:00:00Z"}')
    (tmp_path / "credentials.json").write_text("{}")
    monkeypatch.setattr(Credentials, "refresh", lambda self, r: (_ for _ in ()).throw(RefreshError("expired")))
    fresh = Credentials(token="new", refresh_token="r2", client_id="c", client_secret="s")

    class Flow:
        def run_local_server(self, port, timeout_seconds=None):
            return fresh
    monkeypatch.setattr(flow.InstalledAppFlow, "from_client_secrets_file", lambda *a, **k: Flow())
    assert gmail_client.load_credentials(tmp_path / "credentials.json", token, interactive=True) is fresh
    assert '"new"' in token.read_text()


def test_expired_google_login_signs_in_again_and_run_continues(conn, cfg):
    import main
    from outputs.gmail_client import NeedsSetup
    calls, sent = [], []

    def context(conn, profile, interactive=False, timeout=None):
        calls.append((interactive, timeout))
        if not interactive:
            raise NeedsSetup("expired")
        return {"gmail": "ok"}
    ctx = main.connect_google(conn, cfg, {}, context=context, alert=lambda m, **k: sent.append(m))
    assert ctx == {"gmail": "ok"}
    assert calls == [(False, None), (True, cfg["google"]["reauth_timeout_seconds"])]
    assert len(sent) == 1 and "browser" in sent[0]


def test_failed_sign_in_again_still_crashes_as_needs_setup(conn, cfg):
    import main
    from outputs.gmail_client import NeedsSetup

    def context(conn, profile, interactive=False, timeout=None):
        raise NeedsSetup("expired")
    with pytest.raises(NeedsSetup):
        main.connect_google(conn, cfg, {}, context=context, alert=lambda m, **k: None)


def test_sign_in_timeout_becomes_needs_setup(tmp_path, monkeypatch):
    from google_auth_oauthlib import flow
    from outputs import gmail_client
    (tmp_path / "credentials.json").write_text("{}")
    seen = {}

    class Flow:
        def run_local_server(self, port, timeout_seconds=None):
            seen["timeout"] = timeout_seconds
            raise flow.WSGITimeoutError("Timed out waiting for response from authorization server")
    monkeypatch.setattr(flow.InstalledAppFlow, "from_client_secrets_file", lambda *a, **k: Flow())
    with pytest.raises(gmail_client.NeedsSetup, match="setup-google"):
        gmail_client.load_credentials(tmp_path / "credentials.json", tmp_path / "token.json",
                                      interactive=True, timeout=5)
    assert seen["timeout"] == 5


def test_logged_out_claude_cli_alerts_once_a_day(cfg, tmp_path):
    import main
    marker = tmp_path / "claude_login_alert.txt"
    sent = []
    alert = lambda m, **k: sent.append(m) or True                                  # noqa: E731
    problem = "claude CLI not logged in (run `claude auth login`)"
    assert main.alert_skipped_run(problem, cfg, NOW, marker=marker, alert=alert) is True
    assert main.alert_skipped_run(problem, cfg, NOW + timedelta(hours=2), marker=marker, alert=alert) is False
    assert len(sent) == 1 and "claude auth login" in sent[0]
    assert main.alert_skipped_run(problem, cfg, NOW + timedelta(days=1), marker=marker, alert=alert) is True


def test_skip_alert_retries_when_push_fails_and_ignores_other_problems(cfg, tmp_path):
    import main
    marker = tmp_path / "claude_login_alert.txt"
    problem = "claude CLI not logged in (run `claude auth login`)"
    assert main.alert_skipped_run(problem, cfg, NOW, marker=marker, alert=lambda m, **k: False) is False
    assert not marker.exists()                                                    # next trigger tries again
    sent = []
    for other in ("no internet", "claude CLI unavailable: timed out"):            # passing problems: no push
        assert main.alert_skipped_run(other, cfg, NOW, marker=marker, alert=lambda m, **k: sent.append(m)) is False
    assert sent == []


def test_hourly_trigger_does_not_drift_an_hour_a_day(conn):
    _run(conn, NOW + timedelta(seconds=8), "success")               # run logged its start 8 s after the trigger
    assert schedule.guard_reason(conn, NOW + timedelta(hours=24, seconds=2), 3) is None
