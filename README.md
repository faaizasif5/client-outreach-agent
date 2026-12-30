# client-outreach-agent

A job-search agent for software engineers based outside the US. It finds fresh, remote-friendly
startup jobs, keeps only the ones you can really apply to from where you live, and prepares the
outreach for you to review and send yourself. A separate resume studio tailors your resume to a
job description you paste in.

Every 24 hours it:
1. Reads HN "Who is hiring", RemoteOK, We Work Remotely and YC startup jobs.
2. Drops stale, onsite, region-locked and otherwise ineligible jobs (plain rules, no AI), based on
   the country and time zone in your profile.
3. Scores the rest with Claude and picks the right resume, or builds one for the job from your approved bullets.
4. Prepares Gmail drafts, portal application kits (Google Sheet) and LinkedIn messages, up to a
   daily limit (by default 6 emails, 2 portal kits and 3 LinkedIn requests; `caps` in `config.yaml`).
5. Emails you a digest with the full report and pings your phone.

Cold emails are short and warm: they open with what the company builds, in your own words, say who
you are by what you build, give one fact from your profile that fits the job, and attach your resume.
Code checks every draft before it's saved (no invented skills or numbers, no template phrasing).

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
   covered, edit `eligibility.home_region_ok` in `config.yaml`. List every fact, project and skill
   you want used: drafts and built resumes are checked against this file.
2. Put your resume PDFs in `candidate/resumes/` and list them under `resumes:` in the profile. The
   first one listed is your main resume (the studio starts from it).
3. For resumes built per job and the studio: put each resume's LaTeX source in `candidate/latex/<key>.tex`
   (the same keys as in the profile), put the [Tectonic](https://tectonic-typesetting.github.io/)
   executable at `tools/tectonic/tectonic.exe` (or set `tailoring.compiler` in `config.yaml`), then run
   `main.py build-templates` (builds the templates and the bullet bank).
   Optional: more bullets for the daily run to choose from go in `candidate/extra_bullets.yaml`, a list of
   `{id, section, text, approved}`; it only uses the ones you mark `approved: true`.
4. Create a Google Cloud OAuth desktop client, save it as `credentials.json`, then run
   `main.py setup-google` (tracker sheet, resumes uploaded to Drive). Publish the OAuth app (or add
   yourself as a test user); in "Testing" mode Google expires the sign-in every 7 days.
5. Log in to the Claude CLI (`claude auth login`) and, for YC jobs, run `main.py yc-login`.
6. Phone alerts: install the [ntfy](https://ntfy.sh) app, subscribe to a long random topic name and
   put it in `.env` as `NTFY_TOPIC=...` (anyone who guesses the name can read it). `.env` also holds
   `GMAIL_ADDRESS` (where the digest goes; defaults to the email in your profile) and
   `TRACKER_SHEET_ID` (written by `setup-google`). Set `NTFY_ENABLED=false` to turn alerts off.

## Run

```
.venv\Scripts\python main.py --dry-run   # local only: reports/<date>.md + reports/dry-run/
.venv\Scripts\python main.py             # live: Gmail drafts + tracker sheet + digest
```

Start with dry runs and read the reports. Live runs only work after you set
`outreach.live_enabled: true` in `config.yaml`; until then `main.py` stops and says so.

Schedule: `scripts\install_task.ps1 -Live` registers a Windows task. It checks hourly (and on logon,
unlock and wake) and runs 24 hours after the last successful run. Pause or resume it with
`main.py scheduler off` / `on` (`status` to check).

Changed a resume? Replace the PDF in `candidate/resumes/` (and the `.tex` in `candidate/latex/`), run
`main.py build-templates`, then `main.py update-resumes`: it replaces the Drive
copies, so the links in your tracker sheet show the new PDF.

## Resume studio

A manual tool, separate from the daily run:

```
.venv\Scripts\python main.py studio
```

It opens a local page. Paste a job description and Claude drafts a resume from your own material.
Your resume's layout stays as it is (sections, projects, skill lines and the number of bullets): Claude
only rewrites the summary, picks which of your bullets fill each slot and reorders your skills.
Anything it suggests that isn't in your material is dropped. Then you:

- edit everything yourself, with a live PDF next to it (your own edits are never checked);
- ask Claude for changes and accept or reject each one;
- send the resume to review, approve it and download the final PDF;
- keep a projects library, and save bullets you write for later;
- discard a job you don't need (it's deleted for good, after a popup asks).

Open the link `main.py studio` prints once in your browser. After that, `http://127.0.0.1:8765/`
works on its own, even after a restart, so you can bookmark it. The page only answers your own
computer, and other websites can't use it. Details: SPEC section 11b.

## Docs

- `docs/COMMANDS.md`: every command (runs, studio, scheduler, setup, tests, fixes when something stops).
- `docs/SPEC.md`: full spec and the decisions made while building it (section 0).
- `CLAUDE.md`: rules and conventions for working on this repo with Claude Code.

Public repo: only fake example data is tracked (`candidate/profile.example.yaml`); your profile,
resumes, credentials and everything the tool writes stay in gitignored files.
