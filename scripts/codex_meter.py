"""Codex usage meter: read how much of Codex's allowance is left, without spending any.

Owner, 12 Dec 2026: "Codex is used up. You haven't even determined to find a meter to check
it out." Before this, Codex CI only learned Codex's usage after it had run Codex (from the
session file) or after Codex refused a job. This meter asks the same usage page the Codex
CLI's /status uses (https://chatgpt.com/backend-api/wham/usage, read with the saved
CODEX_AUTH_JSON sign-in). Reading it uses no Codex allowance.

The page is OpenAI's own, but not a documented public API, so a changed or refused answer is
handled: the meter says "can't read" and Codex CI falls back to what it did before (Codex's
session file after a run, and the "usage limit" error text).

Inputs: the CODEX_AUTH_JSON text (from the environment, never printed), factory/limits.json,
    and the lane ledger kept by scripts/lane_budget.py.
Outputs: "read" writes the 5-hour and weekly windows into the ledger's "codex" entry (the
    same shape lane_budget.codex_windows gives) and the meter's own state into
    "codex_meter", and prints one plain line. "body" prints the Codex meter issue's text.
Errors: none raised for network or reply problems; they become a short fixed reason such
    as "sign-in too old (401)". The access token is never printed, logged or saved.
"""

import argparse
import datetime
import json
import pathlib
import sys
import urllib.error
import urllib.request

UTC = datetime.timezone.utc
USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
FIVE_HOURS, WEEK = 300, 10080
OWNER_ZONE = "America/Vancouver"
METER_TITLE_PREFIX = "Codex meter"
STATE_WORDS = {"room": "has room", "low": "low, skipped", "out": "OUT", "unknown": "can't read"}


def now_utc():
    """Inputs: none. Outputs: the current time in UTC. Errors: none."""
    return datetime.datetime.now(UTC)


def iso(moment):
    """Inputs: an aware datetime. Outputs: ISO text to the second, in UTC. Errors: none."""
    return moment.astimezone(UTC).replace(microsecond=0).isoformat()


def parse_time(value):
    """Inputs: ISO text, Unix seconds or None. Outputs: an aware datetime or None. Errors: none."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        if isinstance(value, (int, float)) or str(value).replace(".", "", 1).isdigit():
            return datetime.datetime.fromtimestamp(float(value), UTC)
        moment = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return moment if moment.tzinfo else moment.replace(tzinfo=UTC)
    except (ValueError, OverflowError, OSError):
        return None


def read_auth(raw):
    """Take the access token and account id out of the saved Codex sign-in.

    Inputs: the CODEX_AUTH_JSON text. Outputs: (token, account id or "") or None when the
        sign-in has no ChatGPT token (missing, broken, or an API-key sign-in).
    Errors: none.
    """
    try:
        value = json.loads(raw or "")
    except ValueError:
        return None
    tokens = value.get("tokens") if isinstance(value, dict) else None
    if not isinstance(tokens, dict):
        return None
    token = str(tokens.get("access_token") or "").strip()
    if not token:
        return None
    return token, str(tokens.get("account_id") or "").strip()


def fetch(token, account, opener=urllib.request.urlopen, timeout=30):
    """Ask the usage page for the current windows.

    Inputs: access token, account id ("" to leave out), an opener (a fake in tests).
    Outputs: (payload dict, "") on success, or (None, fixed reason) on failure.
    Errors: none; every failure becomes a reason that never contains the token.
    """
    headers = {"Authorization": "Bearer " + token, "User-Agent": "codex-cli",
               "OAI-Product-Sku": "codex", "Accept": "application/json"}
    if account:
        headers["ChatGPT-Account-Id"] = account
    request = urllib.request.Request(USAGE_URL, headers=headers)
    try:
        with opener(request, timeout=timeout) as answer:
            body = answer.read(200000)
    except urllib.error.HTTPError as error:
        if error.code == 401:
            return None, "sign-in too old (401); Codex CI renews it on its next Codex run"
        if error.code == 403:
            return None, "refused (403)"
        if error.code == 429:
            return None, "asked too often (429)"
        return None, "usage page answered HTTP " + str(int(error.code))
    except (urllib.error.URLError, OSError, ValueError):
        return None, "usage page could not be reached"
    try:
        payload = json.loads(body.decode("utf-8", errors="replace"))
    except ValueError:
        return None, "usage page gave an unexpected reply"
    if not isinstance(payload, dict):
        return None, "usage page gave an unexpected reply"
    return payload, ""


def _window(raw, moment):
    """Inputs: one window from the reply, the read time. Outputs: {"used_percent",
    "window_minutes", "resets_at"} or None. Errors: none."""
    if not isinstance(raw, dict):
        return None
    used = raw.get("used_percent", raw.get("usedPercent"))
    if not isinstance(used, (int, float)) or isinstance(used, bool):
        return None
    minutes = raw.get("window_minutes", raw.get("window_duration_mins", raw.get("windowDurationMins")))
    seconds = raw.get("limit_window_seconds", raw.get("limitWindowSeconds"))
    if not isinstance(minutes, (int, float)) and isinstance(seconds, (int, float)):
        minutes = seconds / 60
    reset = parse_time(raw.get("reset_at", raw.get("resets_at", raw.get("resetAt", raw.get("resetsAt")))))
    after = raw.get("reset_after_seconds", raw.get("resets_in_seconds"))
    if reset is None and isinstance(after, (int, float)):
        reset = moment + datetime.timedelta(seconds=after)
    return {"used_percent": round(min(max(float(used), 0.0), 100.0), 1),
            "window_minutes": int(minutes) if isinstance(minutes, (int, float)) else None,
            "resets_at": iso(reset) if reset else None}


def windows_from(payload, moment):
    """Turn the usage page's reply into the ledger's Codex windows.

    Both reply shapes seen in the wild are read: rate_limit.primary_window/secondary_window
    (the page itself) and rate_limits.primary/secondary (Codex's own events). The 5-hour
    window goes in "primary" and the weekly one in "secondary", by length when given.
    Inputs: the reply dict, the read time. Outputs: {"primary", "secondary", "read_at",
        "source", "limit_reached"} or None when no window could be read. Errors: none.
    """
    block = payload.get("rate_limit", payload.get("rateLimit"))
    if not isinstance(block, dict):
        by_id = payload.get("rate_limits_by_limit_id") or payload.get("rateLimitsByLimitId")
        block = (by_id or {}).get("codex") if isinstance(by_id, dict) else None
        if not isinstance(block, dict):
            block = payload.get("rate_limits", payload.get("rateLimits"))
    if not isinstance(block, dict):
        return None
    found = []
    for key in ("primary_window", "primaryWindow", "primary", "secondary_window", "secondaryWindow", "secondary"):
        window = _window(block.get(key), moment)
        if window:
            found.append(window)
    if not found:
        return None
    result = {"read_at": iso(moment), "source": "usage page",
              "limit_reached": bool(block.get("limit_reached") or block.get("limitReached")
                                    or payload.get("limit_reached") or payload.get("limitReached")
                                    or block.get("allowed") is False
                                    or payload.get("allowed") is False)}
    for window in found:
        minutes = window.get("window_minutes")
        slot = ("primary" if minutes is not None and minutes <= FIVE_HOURS * 2
                else "secondary" if minutes is not None else None)
        if slot is None or slot in result:
            slot = "primary" if "primary" not in result else "secondary"
        if slot not in result:
            result[slot] = window
    if result["limit_reached"]:
        # The page says Codex is refusing now: count the fuller window as full so the
        # budget skips Codex until that window resets.
        fullest = max((k for k in ("primary", "secondary") if k in result),
                      key=lambda k: result[k]["used_percent"])
        result[fullest] = dict(result[fullest], used_percent=100.0)
    return result


def state_of(windows, limits, moment):
    """Say whether Codex can take a job.

    Inputs: windows from windows_from (or None), the limits dict, the time.
    Outputs: (state, reason, back_at): state is "room", "low" (past a stop line in
        factory/limits.json, so skipped), "out" (100% used or refusing) or "unknown";
        back_at is the ISO time Codex is expected back, or None. Errors: none.
    """
    if not windows:
        return "unknown", "no reading", None
    spec = (limits.get("lanes") or {}).get("codex") or {}
    worst, reason, back = "room", "", None
    for key, stop_key, name in (("primary", "five_hour_stop_percent", "5-hour"),
                                ("secondary", "weekly_stop_percent", "weekly")):
        window = windows.get(key) or {}
        used = window.get("used_percent")
        reset = parse_time(window.get("resets_at"))
        if not isinstance(used, (int, float)) or (reset is not None and reset <= moment):
            continue
        stop = spec.get(stop_key)
        level = "out" if used >= 100 else "low" if stop is not None and used >= stop else "room"
        if level == "room":
            continue
        line = name + " window " + str(used) + "% used"
        if level == "out" or worst == "room":
            if worst != "out" or level == "out":
                worst = level
        reason = (reason + "; " if reason else "") + line
        if reset and (back is None or reset > parse_time(back)):
            back = iso(reset)
    return worst, reason, back


def local_time(value):
    """Inputs: ISO text. Outputs: e.g. "Dec 17, 9:05 AM" in the Owner's time, or "".
    Errors: none; an unknown zone falls back to UTC."""
    moment = parse_time(value)
    if not moment:
        return ""
    try:
        import zoneinfo
        moment = moment.astimezone(zoneinfo.ZoneInfo(OWNER_ZONE))
        suffix = ""
    except Exception:  # noqa: BLE001 - any zone problem means UTC
        moment, suffix = moment.astimezone(UTC), " UTC"
    hour = moment.hour % 12 or 12
    return (moment.strftime("%b ") + str(moment.day) + ", " + str(hour) + moment.strftime(":%M ")
            + ("AM" if moment.hour < 12 else "PM") + suffix)


def meter_line(windows, state, reason, back, error=""):
    """Inputs: the reading, its state, reason and back time, and a read error.
    Outputs: one plain line, e.g. "Codex meter: OUT (weekly window 100.0% used), back
    Dec 17, 9:05 AM. 5-hour 100.0%, week 100.0%." Errors: none."""
    if state == "unknown":
        return METER_TITLE_PREFIX + ": can't read (" + (error or "no reading") + ")"
    bits = []
    for key, name in (("primary", "5-hour"), ("secondary", "week")):
        window = (windows or {}).get(key) or {}
        if isinstance(window.get("used_percent"), (int, float)):
            bits.append(name + " " + str(window["used_percent"]) + "%")
    line = METER_TITLE_PREFIX + ": " + STATE_WORDS[state]
    if reason:
        line += " (" + reason + ")"
    if back and state != "room":
        line += ", back " + local_time(back)
    return line + (". Used: " + ", ".join(bits) + "." if bits else ".")


def title_for(state, back):
    """Inputs: state and back time. Outputs: the Codex meter issue's title, which shows the
    state in the issue list without opening it. Errors: none."""
    if state == "room":
        return METER_TITLE_PREFIX + ": Codex has room"
    if state == "unknown":
        return METER_TITLE_PREFIX + ": can't read right now"
    return (METER_TITLE_PREFIX + ": Codex " + ("OUT" if state == "out" else "low")
            + (", back " + local_time(back) if back else ""))


def read(limits, ledger, raw_auth, moment, opener=urllib.request.urlopen):
    """Read the meter and put the result in the ledger.

    Inputs: limits, ledger (changed in place), the CODEX_AUTH_JSON text, the time, opener.
    Outputs: {"state", "reason", "back_at", "line", "error", "previous_state",
        "transition" ("became_out", "came_back" or ""), "unreadable_since",
        "unreadable_hours", "unreadable_over_6h"}. The ledger's "codex" entry is
        replaced only by a good reading; "codex_meter" always records the last try,
        when reading first failed, and the last good reading. A failed read never
        clears a good "codex" entry: Codex CI falls back to what it did before.
    Errors: none.
    """
    auth = read_auth(raw_auth)
    windows, error = None, ""
    if auth is None:
        error = "no ChatGPT sign-in saved (run Codex sign-in)"
    else:
        payload, error = fetch(auth[0], auth[1], opener=opener)
        if payload is not None:
            windows = windows_from(payload, moment)
            if windows is None:
                error = "usage page gave no windows"
    if windows:
        ledger["codex"] = windows
    state, reason, back = state_of(windows, limits, moment)
    line = meter_line(windows, state, reason, back, error)
    previous = ledger.get("codex_meter") or {}
    previous_state = previous.get("state") or ""
    # A comment is due only when Codex runs out or comes back (Owner, 12 Dec 2026).
    # "unknown" in between does not retrigger either one.
    last_known = previous.get("last_known_state") or (
        previous_state if previous_state in ("room", "low", "out") else "")
    transition = ""
    if state == "out" and last_known != "out":
        transition = "became_out"
    elif state == "room" and last_known in ("low", "out"):
        transition = "came_back"
    if windows:
        unreadable_since, unreadable_hours = None, 0.0
    else:
        unreadable_since = previous.get("unreadable_since") or iso(moment)
        started = parse_time(unreadable_since)
        unreadable_hours = round(max((moment - started).total_seconds(), 0) / 3600, 2) if started else 0.0
    ledger["codex_meter"] = {
        "read_at": iso(moment), "state": state, "error": error,
        "last_good": iso(moment) if windows else previous.get("last_good"),
        "last_known_state": state if state in ("room", "low", "out") else last_known,
        "unreadable_since": unreadable_since,
        "back_at": back,
    }
    return {"state": state, "reason": reason, "back_at": back, "line": line, "error": error,
            "previous_state": previous_state, "transition": transition,
            "unreadable_since": unreadable_since, "unreadable_hours": unreadable_hours,
            "unreadable_over_6h": bool(not windows and unreadable_hours >= 6)}


def issue_body(result, moment, queue_count=None):
    """The Codex meter issue's text, rewritten each hour (an edit sends no email).

    Inputs: a read() result, the time, and how many codex-ci jobs wait (or None).
    Outputs: Markdown text. Errors: none.
    Chain (Micah, 12 Dec 2026): Codex, then Muse (label muse-lane), then ChatGPT,
    which Micah runs by hand. No Gemini, no OpenCode, no Copilot lane.
    """
    lines = ["**" + result["line"] + "**", "",
             "Read " + local_time(iso(moment)) + " Pacific from Codex's own usage page "
             "(the one `/status` uses). Reading it costs no Codex usage.", "",
             "What happens now: " + ("Codex takes the next job." if result["state"] == "room" else
                                     "Codex CI skips installing and running Codex and hands each job to Muse "
                                     "(label muse-lane) at once; after Muse, ChatGPT, which Micah runs by hand."
                                     if result["state"] in ("low", "out") else
                                     "Codex CI tries Codex as before and hands the job on if Codex refuses.")]
    if queue_count is not None:
        lines += ["", "Codex CI jobs waiting: " + str(queue_count) + "."]
    if result.get("unreadable_over_6h"):
        lines += ["", "The meter has not been able to read for over 6 hours ("
                  + (result.get("error") or "no reading") + ", since "
                  + local_time(result.get("unreadable_since")) + " Pacific). Codex CI falls back "
                  "to what it did before (the session file after a run, and the usage-limit "
                  "error text), so nothing stalls."]
    lines += ["", "Full usage page (signed in): https://chatgpt.com/codex/settings/usage",
              "", "_This issue is kept up to date by the Codex meter run every hour; a comment is added only "
                  "when Codex runs out or comes back._"]
    return "\n".join(lines)


def load_json(path, default):
    """Inputs: path, default. Outputs: parsed JSON or the default. Errors: none."""
    try:
        value = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
        return value if isinstance(value, type(default)) else default
    except (OSError, ValueError):
        return default


def save_json(path, value):
    """Inputs: path, JSON value. Outputs: the file, written whole. Errors: OSError."""
    target = pathlib.Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=1, sort_keys=True), encoding="utf-8")
    temporary.replace(target)


def main(argv=None):
    """Command line: read --limits L --ledger G [--out F]. The sign-in comes from the
    CODEX_AUTH_JSON environment variable. Outputs: the ledger, the result JSON in --out,
    and one line on stdout. Errors: exit 2 on bad arguments; never on a failed read."""
    import os
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("read",))
    parser.add_argument("--limits", required=True)
    parser.add_argument("--ledger", required=True)
    parser.add_argument("--out", default="")
    parser.add_argument("--queue-count", type=int, default=None,
                        help="codex-ci jobs waiting, for the meter issue body")
    args = parser.parse_args(argv)
    limits = load_json(args.limits, {})
    ledger = load_json(args.ledger, {})
    moment = now_utc()
    result = read(limits, ledger, os.environ.get("CODEX_AUTH_JSON", ""), moment)
    save_json(args.ledger, ledger)
    if args.out:
        save_json(args.out, dict(result, read_at=iso(moment),
                                 body=issue_body(result, moment, queue_count=args.queue_count),
                                 title=title_for(result["state"], result["back_at"])))
    print(result["line"])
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


_before_until_refused_state_of = state_of


def state_of(windows, limits, moment):
    """Inputs, Outputs, Errors: as before (kept as _before_until_refused_state_of), with
    Codex's stop lines at 100% while a run-until-refused window is open."""
    return _before_until_refused_state_of(windows, until_refused_limits(limits, moment), moment)


if __name__ == "__main__":
    sys.exit(main())