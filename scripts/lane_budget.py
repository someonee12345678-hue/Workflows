"""Lane budget: pick a factory lane by what is left, before a limit is hit.

Owner, 11 Dec 2026: "Running software factory [through a] free service without knowing
the limits is stupid." Every lane's limits are in factory/limits.json (sources in
factory/LIMITS.md). Before each job this module says which lanes still have room; after
each job it records what the job used. A lane is skipped when the next job would take it
past the margin (80% by default) of a daily limit, while Codex's own 5-hour or weekly
window is nearly used, or while a lane is cooling down after it reported a limit.

Inputs: the limits file, a ledger file (kept between runs in the Actions cache), Codex's
    own session files (which carry the 5-hour and weekly percentages Codex reads from
    OpenAI), and the text a lane printed when it stopped.
Outputs: JSON on stdout for "plan"; an updated ledger for "record", "codex", "rest" (rest a
    lane for a reason such as a missing sign-in) and "clear" (end that rest); one plain
    line for "report".
Errors: a missing or broken ledger starts a fresh one; nothing here raises on bad input
    from a lane. Nothing here calls a model or prints a secret.
"""

import argparse
import datetime
import json
import pathlib
import re
import sys

UTC = datetime.timezone.utc
HISTORY_DAYS = 8
DEFAULT_COOLDOWN_MINUTES = 60
MINUTE_COOLDOWN_MINUTES = 2
LANE_NAMES = ("codex", "nvidia", "groq", "gemini", "zen")
SHORT_NAMES = {"codex": "Codex", "nvidia": "NVIDIA", "groq": "Groq", "gemini": "Gemini", "zen": "Zen"}


def now_utc():
    """Inputs: none. Outputs: the current time in UTC. Errors: none."""
    return datetime.datetime.now(UTC)


def iso(moment):
    """Inputs: an aware datetime. Outputs: ISO text to the second, in UTC. Errors: none."""
    return moment.astimezone(UTC).replace(microsecond=0).isoformat()


def parse_time(value):
    """Read a time from ISO text or Unix seconds.

    Inputs: text, a number or None. Outputs: an aware datetime, or None.
    Errors: none; unreadable values give None.
    """
    if value is None or value == "":
        return None
    try:
        if isinstance(value, (int, float)) or re.fullmatch(r"\d{9,11}(\.\d+)?", str(value)):
            return datetime.datetime.fromtimestamp(float(value), UTC)
        moment = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return moment if moment.tzinfo else moment.replace(tzinfo=UTC)
    except (ValueError, OverflowError, OSError):
        return None


def lane_name(command):
    """Name the lane a repair command or model id belongs to.

    Inputs: a command line or model id, e.g. "opencode run -m groq/openai/gpt-oss-120b".
    Outputs: one of LANE_NAMES, or "" when it is none of them. Errors: none.
    """
    text = str(command)
    model = re.search(r"-m\s+([A-Za-z0-9_-]+)/", text)
    if model:
        first = {"google": "gemini", "opencode": "zen"}.get(model.group(1), model.group(1))
    else:
        first = text.strip().split(" ")[0]
    return first if first in LANE_NAMES else ""


def load_json(path, default):
    """Inputs: a path and a default value. Outputs: the parsed JSON, or the default.
    Errors: none; a missing or broken file gives the default."""
    try:
        value = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
        return value if isinstance(value, type(default)) else default
    except (OSError, ValueError):
        return default


def save_json(path, value):
    """Inputs: a path and a JSON value. Outputs: the file, written whole. Errors: OSError."""
    target = pathlib.Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=1, sort_keys=True), encoding="utf-8")
    temporary.replace(target)


def day_of(moment):
    """Inputs: an aware datetime. Outputs: its UTC day as YYYY-MM-DD. Errors: none."""
    return moment.astimezone(UTC).strftime("%Y-%m-%d")


def lane_today(ledger, lane, moment):
    """Get a lane's counters for the day of `moment`, starting the day when it is new.

    Inputs: ledger dict, lane name, time. Outputs: the counters dict (changed in place).
    Errors: none.
    """
    days = ledger.setdefault("days", {})
    today = days.setdefault(day_of(moment), {})
    for old in sorted(days)[:-HISTORY_DAYS]:
        del days[old]
    return today.setdefault(lane, {"jobs": 0, "requests": 0, "tokens": 0, "measured_tokens": 0,
                                    "skipped": 0, "down": 0})


def next_midnight(moment, zone_name):
    """Inputs: time and a zone name (or None for UTC). Outputs: the next midnight there.
    Errors: none; an unknown zone falls back to UTC."""
    zone = UTC
    if zone_name:
        try:
            import zoneinfo
            zone = zoneinfo.ZoneInfo(zone_name)
        except Exception:  # noqa: BLE001 - any zone problem means UTC
            zone = UTC
    local = moment.astimezone(zone)
    midnight = (local + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.astimezone(UTC)


def cooldown_from_text(text, limits, moment):
    """Work out how long a lane must rest from the text it printed when it stopped.

    Inputs: the lane's output text, that lane's limits dict, the current time.
    Outputs: (resume time, reason in a few fixed words).
    Errors: none.
    """
    text = text or ""
    found = re.search(r"try again in\s*(?:(\d+)h)?\s*(?:(\d+)m(?!s))?\s*(?:(\d+(?:\.\d+)?)s)?", text, re.I)
    if found and any(found.groups()):
        hours, minutes, seconds = (float(part or 0) for part in found.groups())
        wait = datetime.timedelta(hours=hours, minutes=minutes, seconds=seconds + 5)
        return moment + wait, "limit, provider gave the wait"
    retry = re.search(r"retry[-_ ]after\D{0,5}(\d{1,6})", text, re.I)
    if retry:
        return moment + datetime.timedelta(seconds=int(retry.group(1)) + 5), "limit, provider gave the wait"
    if re.search(r"per.?day|\bRPD\b|\bTPD\b|daily|PerDay", text, re.I):
        return next_midnight(moment, limits.get("reset_zone")), "daily limit"
    if re.search(r"per.?minute|\bRPM\b|\bTPM\b|PerMinute", text, re.I):
        return moment + datetime.timedelta(minutes=MINUTE_COOLDOWN_MINUTES), "per-minute limit"
    return moment + datetime.timedelta(minutes=DEFAULT_COOLDOWN_MINUTES), "limit, no wait given"


def codex_windows(codex_home):
    """Read Codex's own 5-hour and weekly usage from its newest session file.

    Codex writes a token_count event with rate_limits (primary = the 5-hour window,
    secondary = the weekly window), each with used_percent, window_minutes and a reset
    time, taken from OpenAI's reply. Nothing else in the file is read.
    Inputs: the CODEX_HOME folder. Outputs: dict {"primary", "secondary", "read_at"} or None.
    Errors: none; missing or odd files give None.
    """
    files = sorted(pathlib.Path(codex_home).glob("sessions/**/*.jsonl"),
                   key=lambda path: path.stat().st_mtime)
    for path in reversed(files[-20:]):
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            if "rate_limits" not in line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            payload = event.get("payload") if isinstance(event.get("payload"), dict) else event
            limits = payload.get("rate_limits") if isinstance(payload, dict) else None
            if not isinstance(limits, dict):
                continue
            result = {"read_at": iso(now_utc())}
            for key in ("primary", "secondary"):
                window = limits.get(key)
                if not isinstance(window, dict) or not isinstance(window.get("used_percent"), (int, float)):
                    continue
                reset = parse_time(window.get("resets_at"))
                if reset is None and isinstance(window.get("resets_in_seconds"), (int, float)):
                    reset = now_utc() + datetime.timedelta(seconds=window["resets_in_seconds"])
                result[key] = {"used_percent": round(float(window["used_percent"]), 1),
                               "window_minutes": window.get("window_minutes"),
                               "resets_at": iso(reset) if reset else None}
            if "primary" in result or "secondary" in result:
                return result
    return None


def check_lane(lane, limits, ledger, moment, margin):
    """Decide whether a lane has room for one more job.

    Inputs: lane name, the whole limits dict, ledger, current time, margin (0 to 1).
    Outputs: (True, "") when it has room, else (False, reason in plain words). Errors: none.
    """
    spec = (limits.get("lanes") or {}).get(lane) or {}
    state = (ledger.get("lanes") or {}).get(lane) or {}
    until = parse_time(state.get("cooldown_until"))
    if until and until > moment:
        return False, "resting (" + str(state.get("last_down") or "a limit") + "), resets " + iso(until)
    if lane == "codex":
        windows = ledger.get("codex") or {}
        for key, stop_key, name in (("primary", "five_hour_stop_percent", "5-hour"),
                                    ("secondary", "weekly_stop_percent", "weekly")):
            window = windows.get(key) or {}
            reset = parse_time(window.get("resets_at"))
            stop = spec.get(stop_key)
            if (stop is not None and isinstance(window.get("used_percent"), (int, float))
                    and window["used_percent"] >= stop and (reset is None or reset > moment)):
                return False, (name + " window " + str(window["used_percent"]) + "% used"
                               + (", resets " + iso(reset) if reset else ""))
        return True, ""
    today = lane_today(ledger, lane, moment)
    for used_key, limit_key, job_key, name in (("requests", "rpd", "per_job_requests", "requests"),
                                               ("tokens", "tpd", "per_job_tokens", "tokens")):
        limit = spec.get(limit_key)
        if not limit:
            continue
        if today[used_key] + (spec.get(job_key) or 0) > margin * limit:
            return False, ("next job would pass " + str(int(margin * 100)) + "% of " + str(limit)
                           + " " + name + " a day (" + str(today[used_key]) + " used)")
    return True, ""


def plan(limits, ledger, lanes, moment):
    """Inputs: limits, ledger, lane names in order of preference, time.
    Outputs: {"ok": [lanes with room], "skipped": {lane: reason}}; skips are counted.
    Errors: none."""
    margin = float(limits.get("margin", 0.8))
    ok, skipped = [], {}
    for lane in lanes:
        room, reason = check_lane(lane, limits, ledger, moment, margin)
        if room:
            ok.append(lane)
        else:
            skipped[lane] = reason
            lane_today(ledger, lane, moment)["skipped"] += 1
    return {"ok": ok, "skipped": skipped}


def record(limits, ledger, lane, moment, jobs=1, requests=None, tokens=None, down_text=None):
    """Add one job's use to a lane, and start a rest when the lane reported a limit.

    Inputs: limits, ledger, lane, time, number of jobs or repair rounds, measured requests
        and tokens (None means use the per-job estimate), and the lane's output text when
        it stopped on a limit (None when it did not).
    Outputs: the ledger, changed in place. Errors: none.
    """
    spec = (limits.get("lanes") or {}).get(lane) or {}
    today = lane_today(ledger, lane, moment)
    today["jobs"] += jobs
    today["requests"] += requests if requests is not None else jobs * (spec.get("per_job_requests") or 0)
    if tokens is not None:
        today["tokens"] += tokens
        today["measured_tokens"] += tokens
    else:
        today["tokens"] += jobs * (spec.get("per_job_tokens") or 0)
    if down_text is not None:
        until, reason = cooldown_from_text(down_text, spec, moment)
        if lane == "codex":
            reset = parse_time(((ledger.get("codex") or {}).get("primary") or {}).get("resets_at"))
            if reset and reset > moment:
                until, reason = reset, "5-hour window used"
        today["down"] += 1
        ledger.setdefault("lanes", {})[lane] = {"cooldown_until": iso(until), "last_down": reason}
    return ledger


def rest(ledger, lane, moment, minutes, reason):
    """Rest a lane for a while for a reason that is not a provider limit.

    Used when Codex is signed out (apccs #428): the lane rests so the plan sends jobs to
    the next lane, and a later run with a good sign-in clears the rest at once.
    Inputs: ledger, lane, time, minutes to rest, reason in a few plain words.
    Outputs: the ledger, changed in place. Errors: none.
    """
    until = moment + datetime.timedelta(minutes=max(int(minutes), 1))
    lane_today(ledger, lane, moment)["down"] += 1
    ledger.setdefault("lanes", {})[lane] = {"cooldown_until": iso(until), "last_down": reason,
                                            "since": iso(moment)}
    return ledger


def clear(ledger, lane, reason, changed_at=None):
    """End a lane's rest, only when it was resting for `reason` and the cause has changed.

    Inputs: ledger, lane, the reason given to rest(), and when the cause last changed (for
        a sign-in: when the CODEX_AUTH_JSON secret was last saved), or None when unknown.
    Outputs: True when a rest ended. An unknown change time ends the rest: the budget
        never stops a job on a guess. Errors: none.
    """
    state = (ledger.get("lanes") or {}).get(lane) or {}
    if state.get("last_down") != reason:
        return False
    changed, since = parse_time(changed_at), parse_time(state.get("since"))
    if changed and since and changed <= since:
        return False
    del ledger["lanes"][lane]
    return True


def short_time(value):
    """Inputs: ISO text. Outputs: e.g. "Dec 12 02:10 UTC", or "" when unreadable. Errors: none."""
    moment = parse_time(value)
    return moment.strftime("%b %d %H:%M UTC") if moment else ""


def report(limits, ledger, day):
    """One plain line on what each lane used on `day` and where Codex stands now.

    Inputs: limits, ledger, a UTC day (YYYY-MM-DD). Outputs: the line. Errors: none.
    """
    parts = []
    windows = ledger.get("codex") or {}
    codex = []
    for key, name in (("primary", "5-hour"), ("secondary", "week")):
        window = windows.get(key) or {}
        if isinstance(window.get("used_percent"), (int, float)):
            codex.append(name + " " + str(window["used_percent"]) + "% used"
                         + (" (resets " + short_time(window.get("resets_at")) + ")" if window.get("resets_at") else ""))
    counts = (ledger.get("days") or {}).get(day) or {}
    for lane in LANE_NAMES:
        spec = (limits.get("lanes") or {}).get(lane) or {}
        used = counts.get(lane) or {}
        bits = [str(used.get("jobs", 0)) + " job" + ("" if used.get("jobs", 0) == 1 else "s")]
        if spec.get("tpd"):
            estimated = used.get("tokens", 0) - used.get("measured_tokens", 0)
            bits.append("~" + format(used.get("tokens", 0), ",") + " of " + format(spec["tpd"], ",")
                        + " tokens" + (" (estimated)" if estimated else ""))
        if spec.get("rpd"):
            bits.append("~" + format(used.get("requests", 0), ",") + " of " + format(spec["rpd"], ",") + " requests")
        if used.get("skipped"):
            bits.append("skipped " + str(used["skipped"]) + "x before a limit")
        if used.get("down"):
            bits.append("hit a limit " + str(used["down"]) + "x")
        if lane == "codex" and codex:
            bits.append("now " + ", ".join(codex))
        parts.append(SHORT_NAMES[lane] + ": " + ", ".join(bits))
    return "Factory usage " + day + " (UTC): " + " · ".join(parts)


def main(argv=None):
    """Command line. Outputs: see the module docstring. Errors: exit 2 on bad arguments."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("plan", "record", "codex", "report", "rest", "clear"))
    parser.add_argument("--limits", required=True)
    parser.add_argument("--ledger", required=True)
    parser.add_argument("--lanes", default=",".join(LANE_NAMES))
    parser.add_argument("--lane", default="")
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--requests", type=int)
    parser.add_argument("--tokens", type=int)
    parser.add_argument("--down-file", help="text the lane printed when it stopped on a limit")
    parser.add_argument("--codex-home", default="")
    parser.add_argument("--day", default="")
    parser.add_argument("--minutes", type=int, default=180, help="for rest: how long the lane rests")
    parser.add_argument("--reason", default="", help="for rest and clear: why the lane rests")
    parser.add_argument("--changed-at", default="", help="for clear: when the cause last changed (ISO time)")
    args = parser.parse_args(argv)
    limits = load_json(args.limits, {})
    ledger = load_json(args.ledger, {})
    moment = now_utc()
    if args.command == "plan":
        lanes = [lane for lane in args.lanes.split(",") if lane]
        print(json.dumps(plan(limits, ledger, lanes, moment)))
    elif args.command == "record":
        lane = lane_name(args.lane) or args.lane
        if lane not in LANE_NAMES:
            return 0
        down = None
        if args.down_file:
            try:
                down = pathlib.Path(args.down_file).read_text(encoding="utf-8", errors="replace")[-20000:]
            except OSError:
                down = ""
        record(limits, ledger, lane, moment, max(args.jobs, 0), args.requests, args.tokens, down)
    elif args.command in ("rest", "clear"):
        lane = lane_name(args.lane) or args.lane
        if lane not in LANE_NAMES or not args.reason:
            return 0
        if args.command == "rest":
            rest(ledger, lane, moment, args.minutes, args.reason)
        elif not clear(ledger, lane, args.reason, args.changed_at or None):
            return 0
    elif args.command == "codex":
        windows = codex_windows(args.codex_home) if args.codex_home else None
        if windows:
            ledger["codex"] = windows
    else:
        day = args.day or day_of(moment - datetime.timedelta(days=1))
        print(report(limits, ledger, day))
        return 0
    save_json(args.ledger, ledger)
    return 0


def until_refused_limits(limits, moment):
    """Lift Codex's stop lines to 100% while a run-until-refused window is open.

    Micah, 16 Dec 2026: "Keep running it until you can't." factory/limits.json may give
    the codex lane a "run_until_refused" entry with "from" and "until" times.
    Inputs: the whole limits dict and the current time.
    Outputs: the limits dict itself when no window covers the time, otherwise a copy whose
        codex five_hour_stop_percent and weekly_stop_percent are 100.
    Errors: none; an entry with an unreadable time is ignored.
    """
    spec = (limits.get("lanes") or {}).get("codex") or {}
    window = spec.get("run_until_refused")
    if not isinstance(window, dict):
        return limits
    start, end = parse_time(window.get("from")), parse_time(window.get("until"))
    if start is None or end is None or not start <= moment < end:
        return limits
    lifted = dict(spec, five_hour_stop_percent=100, weekly_stop_percent=100)
    return dict(limits, lanes=dict(limits.get("lanes") or {}, codex=lifted))


_before_until_refused_check_lane = check_lane


def check_lane(lane, limits, ledger, moment, margin):
    """Inputs, Outputs, Errors: as before (kept as _before_until_refused_check_lane), with
    Codex's stop lines at 100% while a run-until-refused window is open."""
    return _before_until_refused_check_lane(lane, until_refused_limits(limits, moment),
                                            ledger, moment, margin)


if __name__ == "__main__":
    sys.exit(main())
