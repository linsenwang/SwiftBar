"""Public reset announcements, separate from personal Codex quota windows."""

import json
import math
import time
import urllib.request
from datetime import datetime
from http.client import HTTPException

from bar import cache_json, read_json

SITE = "https://codex-resets.com/"
BLUE = "#0071D9,#5AC8FA"
YELLOW = "#EBAF00"  # Match the weather plugin’s rain time.
RED = "#FF3B30,#FF453A"
HOUR = 3600


def local_time(ts):
    return time.strftime("%m-%d %H:%M", time.localtime(ts))


def event(item, field):
    if item is None:
        return None
    kind = item["reset_type"]
    if kind not in ("regular", "banked"):
        raise ValueError("Unknown reset type")
    when = item[field]
    if when is None and field == "scheduled_for":
        return {"kind": kind, "time": None}
    dt = datetime.fromisoformat(when.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("Missing time zone")
    return {"kind": kind, "time": dt.timestamp()}


def fetch():
    request = urllib.request.Request(
        SITE + "api/v1/status", headers={"User-Agent": "SwiftBar-CodexUsage/1.0", "Accept": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=4) as response:
        data = json.loads(response.read(65536))["data"]
    return {
        "ts": time.time(),
        "latest": event(data["latest_reset"], "announced_at"),
        "scheduled": event(data["scheduled_reset"], "scheduled_for"),
    }


def countdown(seconds):
    if seconds <= 0:
        return "Pending", RED
    color = RED if seconds <= 3 * HOUR else YELLOW if seconds <= 12 * HOUR else BLUE
    return str(math.ceil(seconds / HOUR)), color


def render(state, now, stale=False):
    warning = " · Cached at " + local_time(state["ts"]) if stale else ""
    latest, scheduled = state["latest"], state["scheduled"]
    indicator = None
    forecast = None
    deadline = None
    if scheduled:
        when = scheduled["time"]
        if when is None:
            indicator = ("TBD", BLUE)
            detail = "TBD"
        else:
            indicator = countdown(when - now)
            detail = local_time(when)
            if scheduled["kind"] == "regular" and when > now:
                deadline = when
        name = "Banked" if scheduled["kind"] == "banked" else "Reset by"
        forecast = ("Pending" if when is not None and when <= now else name, detail)
    elif latest and latest["kind"] == "banked" and 0 <= now - latest["time"] < HOUR:
        indicator = ("Banked", BLUE)
    return indicator, forecast, warning, deadline


def menu(path):
    try:
        state = fetch()
        cache_json(path, state)
        return render(state, time.time())
    except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        try:
            return render(read_json(path), time.time(), stale=True)
        except (OSError, ValueError, KeyError, TypeError, OverflowError):
            return None, None, " · Unavailable", None
