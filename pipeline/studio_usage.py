"""Resume studio Claude usage (spec section 11b): its own daily cap, separate from the pipeline's
~2 calls a day. Counted per local day (profile utc_offset_hours) in applications/manual/usage.json."""
import json
from datetime import datetime, timezone
from pathlib import Path

from pipeline import claude_cli, schedule

ROOT = Path(__file__).resolve().parent.parent
USAGE_FILE = ROOT / "applications" / "manual" / "usage.json"


class StudioLimit(Exception):
    """The studio's daily Claude cap is used up."""


def _load() -> dict:
    return json.loads(USAGE_FILE.read_text(encoding="utf-8")) if USAGE_FILE.exists() else {}


def _tokens(usage: dict) -> tuple[int, int]:
    """(input, output) tokens summed over every attempt of one call."""
    tin = tout = 0
    for call in usage.get("calls") or []:
        u = call.get("usage") or {}
        tin += sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens",
                                                 "cache_creation_input_tokens"))
        tout += int(u.get("output_tokens") or 0)
    return tin, tout


def today(now: datetime | None = None) -> dict:
    day = schedule.local_date(now or datetime.now(timezone.utc))
    return {"calls": 0, "input_tokens": 0, "output_tokens": 0, **_load().get(day, {})}


def record(usage: dict, now: datetime | None = None) -> None:
    day = schedule.local_date(now or datetime.now(timezone.utc))
    data = _load()
    entry = {"calls": 0, "input_tokens": 0, "output_tokens": 0, **data.get(day, {})}
    tin, tout = _tokens(usage)
    entry["calls"] += max(1, int(usage.get("attempts") or 1))
    entry["input_tokens"] += tin
    entry["output_tokens"] += tout
    data[day] = entry
    USAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
    USAGE_FILE.write_text(json.dumps(data, indent=1), encoding="utf-8")


def call(prompt: str, schema, cfg: dict, model_key: str = "model", effort_key: str | None = "effort",
         run=None, now: datetime | None = None):
    """One studio Claude call, under the daily cap. Returns (parsed, usage). Failed calls still count."""
    scfg = cfg["studio"]
    cap = int(scfg["max_claude_calls_per_day"])
    if today(now)["calls"] >= cap:
        raise StudioLimit(f"the studio's {cap} Claude calls for today are used up (studio.max_claude_calls_per_day)")
    run = run or claude_cli.run_claude
    try:
        parsed, usage = run(prompt, scfg[model_key], schema, retries=int(scfg.get("retries", 1)),
                            timeout=int(scfg.get("timeout_seconds", 600)),
                            effort=scfg.get(effort_key) if effort_key else None)
    except claude_cli.ClaudeError as e:
        record(getattr(e, "usage", None) or {"attempts": 1}, now)
        raise
    record(usage, now)
    return parsed, usage
