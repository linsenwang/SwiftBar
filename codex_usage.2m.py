#!/usr/bin/env python3
# <swiftbar.hideAbout>true</swiftbar.hideAbout>
# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>
# <swiftbar.hideLastUpdated>true</swiftbar.hideLastUpdated>
# <swiftbar.hideDisablePlugin>true</swiftbar.hideDisablePlugin>
# <swiftbar.hideSwiftBar>true</swiftbar.hideSwiftBar>

"""Display ChatGPT Codex quota in SwiftBar."""

import json
import os
import select
import shutil
import subprocess
import time

TITLE_STYLE = "font='Sarasa Mono SC' refresh=true size=13"
ROW_STYLE = "refresh=true font='Sarasa Mono SC' size=13"
USAGE_URL = "https://chatgpt.com/codex/settings/usage"


def fetch_usage():
    # SwiftBar launched from Finder may omit Homebrew from PATH.
    path = os.pathsep.join((os.environ.get("PATH", ""), "/opt/homebrew/bin", "/usr/local/bin"))
    codex = shutil.which("codex", path=path)
    if not codex:
        raise RuntimeError("找不到 Codex CLI")

    env = {**os.environ, "PATH": path}
    with subprocess.Popen([codex, "app-server"], env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as server:
        deadline = time.monotonic() + 25
        buffer = b""

        def send(method, request_id=None, params=None):
            message = {"method": method}
            if request_id is not None:
                message["id"] = request_id
            if params is not None:
                message["params"] = params
            server.stdin.write(json.dumps(message).encode() + b"\n")
            server.stdin.flush()

        def receive():
            nonlocal buffer
            while b"\n" not in buffer:
                remaining = max(0, deadline - time.monotonic())
                if not select.select([server.stdout], [], [], remaining)[0]:
                    raise TimeoutError
                chunk = os.read(server.stdout.fileno(), 65536)
                if not chunk:
                    raise RuntimeError("Codex app-server 提前退出")
                buffer += chunk
            line, buffer = buffer.split(b"\n", 1)
            return json.loads(line)

        try:
            send("initialize", 1, {"clientInfo": {"name": "swiftbar_codex_usage", "version": "1.0"}})
            while (response := receive()).get("id") != 1:
                pass
            if "result" not in response:
                raise RuntimeError("Codex app-server 初始化失败")
            send("initialized")
            send("account/rateLimits/read", 2)
            while (response := receive()).get("id") != 2:
                pass
            if "result" not in response:
                code = response.get("error", {}).get("code", "?")
                raise RuntimeError(f"请检查 Codex 的 ChatGPT 登录及网络（RPC {code}）")
            return response["result"]
        finally:
            if server.poll() is None:
                server.kill()


def format_reset_time(reset, now):
    seconds = int(reset - now)
    if seconds <= 0:
        return "即将重置"
    days, remainder = divmod(seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, seconds = divmod(remainder, 60)
    if days:
        return f"{days}D " + (f"{hours + minutes / 60:.1f}H " if hours else "")
    return (f"{hours}H " if hours else "") + (f"{minutes}M" if minutes else "") or f"{seconds}S"


def window_display(window, duration, now):
    used = window.get("usedPercent")
    reset = window.get("resetsAt")
    countdown = format_reset_time(reset, now) if reset is not None else ""
    exhausted = used is not None and used >= 100
    value = countdown if exhausted and countdown else "—" if used is None else f"{used:.0f}%"
    diff = ""
    if used is not None and reset is not None:
        elapsed = now - (reset - duration * 60)
        if elapsed > 0:
            expected = min(elapsed / (duration * 60), 1) * 100
            diff = f" {used - expected:+.0f}%"
    return value, countdown, diff, exhausted


def render(quota, now):
    buckets = quota.get("rateLimitsByLimitId") or {}
    bucket = buckets.get("codex") or quota.get("rateLimits") or {}
    windows = {
        window.get("windowDurationMins"): window
        for window in (bucket.get("primary"), bucket.get("secondary"))
        if window
    }
    week, week_reset, week_diff, week_exhausted = window_display(windows.get(10080, {}), 10080, now)
    hours, hours_reset, hours_diff, _ = window_display(windows.get(300, {}), 300, now)

    title = f"W {week}" if week_exhausted else f"W {week} H {hours}{week_diff}"
    print(f"{title} | {TITLE_STYLE}")
    print("---")
    if week_reset:
        print(f"{week_reset} | {ROW_STYLE}")
    if hours_reset and not week_exhausted:
        print(f"{hours_reset}{hours_diff} | {ROW_STYLE}")
    if week_reset or hours_reset:
        print("---")
    print("Codex Console | href=https://chatgpt.com/codex")
    print(f"Usage | href={USAGE_URL}")


def main():
    try:
        quota = fetch_usage()
    except TimeoutError:
        error = "读取 Codex 用量超时"
    except RuntimeError as exc:
        error = str(exc)
    except (OSError, ValueError):
        error = "无法读取 Codex app-server 响应"
    else:
        render(quota, time.time())
        return
    print("Codex | refresh=true")
    print("---")
    print(f"获取失败: {error}")


if __name__ == "__main__":
    main()
