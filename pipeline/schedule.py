"""Run guard (spec section 19a). Triggers fire hourly; this decides whether to run."""
import csv
import io
import json
import os
import socket
import subprocess
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from db import repo

# The candidate's local time: day boundaries for caps, logs, reports and digests. A fixed UTC
# offset from the profile (utc_offset_hours), not a tz name, so there is no tzdata dependency on
# Windows. Default UTC+5 until main() reads the profile.
_LOCAL_TZ = timezone(timedelta(hours=5))


def set_utc_offset(hours: float) -> None:
    global _LOCAL_TZ
    _LOCAL_TZ = timezone(timedelta(hours=hours))


def local_tz() -> timezone:
    return _LOCAL_TZ


def local_date(dt: datetime) -> str:
    return dt.astimezone(_LOCAL_TZ).date().isoformat()


def runs_today(conn, now: datetime) -> list:
    today = local_date(now)
    return [r for r in conn.execute("SELECT run_id, started_at, status, errors FROM runs").fetchall()
            if r["started_at"] and local_date(repo.parse_iso(r["started_at"])) == today]


GRACE = timedelta(minutes=10)


def _runs_with_status(conn, status: str) -> list[datetime]:
    return [repo.parse_iso(r["started_at"]) for r in
            conn.execute("SELECT started_at FROM runs WHERE status=?", (status,)).fetchall() if r["started_at"]]


def last_success(conn) -> datetime | None:
    starts = _runs_with_status(conn, "success")
    return max(starts) if starts else None


def guard_reason(conn, now: datetime, max_attempts: int, gap_hours: float = 24) -> str | None:
    """Why this trigger should exit without running, or None to run. The next run is due gap_hours
    after the last successful run started (not at local midnight); failures only count inside
    that window, so after max_attempts failures it waits for the oldest one to age out.
    GRACE: the hourly trigger fires at :00 but a run records its start a few seconds later, so without
    it the run 24h on would miss by seconds and slip an hour every day."""
    last = last_success(conn)
    if last and now - last < timedelta(hours=gap_hours) - GRACE:
        return f"last successful run was {int((now - last).total_seconds() // 3600)}h ago (next after {gap_hours:g}h)"
    if failed_attempts(conn, now, gap_hours) >= max_attempts:
        return f"{max_attempts} failed attempts in the last {gap_hours:g}h"
    return None


def failed_attempts(conn, now: datetime, gap_hours: float = 24) -> int:
    """Failed runs since the last success, within the last gap_hours."""
    since = now - timedelta(hours=gap_hours)
    last = last_success(conn)
    if last and last > since:
        since = last
    return sum(1 for t in _runs_with_status(conn, "failed") if since < t <= now)


@contextmanager
def run_lock(path: Path, stale_minutes: int):
    """Yields True if we hold the lock, False if another run does. Stale locks are cleared."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and time.time() - path.stat().st_mtime > stale_minutes * 60:
        path.unlink(missing_ok=True)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        yield False
        return
    try:
        os.write(fd, json.dumps({"pid": os.getpid(), "at": time.time()}).encode())
        os.close(fd)
        yield True
    finally:
        path.unlink(missing_ok=True)


TASK_NAME = "ClientOutreachAgent"   # registered by scripts/install_task.ps1


def _schtasks(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["schtasks", *args], capture_output=True, text=True)


def task_status() -> str:
    """'Ready', 'Running', 'Disabled', ... as Task Scheduler reports it, or 'not installed'."""
    out = _schtasks("/Query", "/TN", TASK_NAME, "/FO", "CSV", "/NH")
    if out.returncode != 0:
        return "not installed"
    row = next(csv.reader(io.StringIO(out.stdout.strip().splitlines()[-1])))
    return row[-1]


def set_task_enabled(enabled: bool) -> str:
    """Turns the daily task on or off without unregistering it. Returns the new status."""
    if task_status() == "not installed":
        raise RuntimeError(f"{TASK_NAME} is not registered; run scripts\\install_task.ps1 first")
    out = _schtasks("/Change", "/TN", TASK_NAME, "/ENABLE" if enabled else "/DISABLE")
    if out.returncode != 0:
        raise RuntimeError((out.stderr or out.stdout).strip())
    return task_status()


def internet_ok(host: str = "hn.algolia.com", port: int = 443, timeout: float = 5) -> bool:
    try:
        socket.create_connection((host, port), timeout=timeout).close()
        return True
    except OSError:
        return False
