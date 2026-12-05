# Commands

Run from the repo root in PowerShell or cmd.

## Daily runs

| Command | What it does |
|---|---|
| `.venv\Scripts\python main.py` | Live run: Gmail drafts, tracker sheet, digest email, phone push. Runs once every 24 hours (24 h after the last successful run). |
| `.venv\Scripts\python main.py --force` | Live run even if today already ran. |
| `.venv\Scripts\python main.py --dry-run` | Everything local only: `reports/<date>.md` and `reports/dry-run/`. No Google calls. |
| `.venv\Scripts\python main.py --sources hn,wwr` | Limit to some sources (`hn,remoteok,wwr,yc`). |
| `.venv\Scripts\python main.py --rescore` | Re-score already scored fresh jobs (uses a Claude call). |
| `.venv\Scripts\python main.py label` | Read your labels from `reports/*.md` and print calibration. |

## Daily scheduler (Windows task `ClientOutreachAgent`)

| Command | What it does |
|---|---|
| `.venv\Scripts\python main.py scheduler status` | Show the task's state (`Ready`, `Disabled`, `not installed`). |
| `.venv\Scripts\python main.py scheduler off` | Pause the daily task (stays registered). Manual runs still work. |
| `.venv\Scripts\python main.py scheduler on` | Resume it. |
| `powershell -ExecutionPolicy Bypass -File scripts\install_task.ps1 -Live` | Register (or re-register) the task in live mode. |
| `powershell -ExecutionPolicy Bypass -File scripts\install_task.ps1` | Register it in dry-run mode. |
| `schtasks /Delete /TN ClientOutreachAgent /F` | Remove the task completely. |

The task fires on logon, unlock, wake and hourly; the run guard decides whether it runs (24 h after the last successful run).

## Where to look after a run

| File | What's in it |
|---|---|
| `logs/<date>.log` | Each run's start (live or dry-run, scheduled or manual, `--force`), one line per step (fetch per source, gate, scoring, outreach, sync, sheet, digest), errors, and the end with duration. Skipped triggers say why. Kept 30 days (`logging.keep_days`). |
| `reports/<date>.md` | The full report: every scored job and its reason, drafts, uncertain list. Label it for calibration. |
| `runs` table in `data/jobs.db` | One row per run: times, status, all counts, Claude usage, errors. |

## When something stops

| Symptom | Fix |
|---|---|
| Push "Google sign-in expired. A browser window opened" | Sign in in that browser window within 15 minutes; the run carries on by itself. |
| Push "Google sign-in wasn't renewed" / log says `NeedsSetup` | `.venv\Scripts\python main.py setup-google` (sign in again in the browser), then `main.py --force`. To stop it lapsing every 7 days, publish the OAuth app: Google Cloud console, OAuth consent screen, "Publish app". |
| Push "Claude login expired" or "Claude CLI is logged out" / log says `OAuth session expired` or `claude CLI not logged in` | Run `claude auth login` in a terminal (or `claude`, then `/login`), then `.venv\Scripts\python main.py` to redo today's run. |
| Digest says the YC session expired | `.venv\Scripts\python main.py yc-login` |
| Log says `run crashed` | Read the traceback under it in `logs/<date>.log`. After 3 failed attempts in a day the run stops until tomorrow, and you get a push. |

## One-time setup

| Command | What it does |
|---|---|
| `py -3 -m venv .venv` | Create the virtual environment. |
| `.venv\Scripts\python -m pip install -r requirements.txt` | Install dependencies. |
| `.venv\Scripts\python -m playwright install chromium` | Browser for the YC pages. |
| `.venv\Scripts\python main.py setup-google` | Google OAuth, create the tracker sheet, upload resumes to Drive. |
| `.venv\Scripts\python main.py yc-login` | Log in to Work at a Startup yourself; only the session is saved. Rerun when it expires. |

## Tests

| Command | What it does |
|---|---|
| `.venv\Scripts\python -m pytest` | All tests (fixtures only, no network, no real Claude or schtasks calls). |
