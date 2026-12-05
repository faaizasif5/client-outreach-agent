# client-outreach-agent

A job-search agent for software engineers based outside the US. It finds fresh, remote-friendly
startup jobs, keeps only the ones you can really apply to from where you live, and prepares the
outreach for you to review and send yourself.

Every 24 hours it:
1. Reads HN "Who is hiring", RemoteOK, We Work Remotely and YC startup jobs.
2. Drops stale, onsite, region-locked and otherwise ineligible jobs (plain rules, no AI), based on
   the country and time zone in your profile.
3. Scores the rest with Claude and picks the right resume.
4. Prepares Gmail drafts, portal application kits (Google Sheet) and LinkedIn messages.
5. Emails you a digest with the full report and pings your phone.

Nothing is ever sent, submitted or applied automatically, each company is contacted at most once,
and outreach never claims a skill, fact or work authorization you don't have.

## Set up

```
py -3 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m playwright install chromium
.venv\Scripts\python -m pytest
```

1. Copy `candidate/profile.example.yaml` to `candidate/profile.yaml` and fill it in with your own
   details. Set `country` and `utc_offset_hours` to where you live: the eligibility rules, the
   honest "based in ..." line in drafts and the daily schedule all use them. If your region isn't
   covered, edit `eligibility.home_region_ok` in `config.yaml`.
2. Put your resume PDFs in `candidate/resumes/`.
3. Create a Google Cloud OAuth desktop client, save it as `credentials.json`, then run
   `main.py setup-google`. Publish the OAuth app (or add yourself as a test user); in "Testing"
   mode Google expires the sign-in every 7 days.
4. Log in to the Claude CLI (`claude auth login`) and, for YC jobs, run `main.py yc-login`.

## Run

```
.venv\Scripts\python main.py --dry-run   # local only: reports/<date>.md
.venv\Scripts\python main.py             # live: Gmail drafts + tracker sheet + digest
```

Schedule: `scripts\install_task.ps1 -Live` registers a Windows task. It checks hourly (and on logon,
unlock and wake) and runs 24 hours after the last successful run. Pause or resume it with
`main.py scheduler off` / `on` (`status` to check).

## Docs

- `docs/COMMANDS.md`: every command (runs, scheduler on/off, setup, tests).
- `docs/SPEC.md`: full spec and the decisions made while building it (section 0).
- `CLAUDE.md`: rules and conventions for working on this repo with Claude Code.

Public repo: it ships fake example data only (`candidate/profile.example.yaml`). Your real profile,
resumes and contact details stay in gitignored files (`candidate/profile.yaml`, `candidate/resumes/`, `.env`).
