#!/usr/bin/env python3
# <swiftbar.hideAbout>true</swiftbar.hideAbout>
# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>
# <swiftbar.hideLastUpdated>true</swiftbar.hideLastUpdated>
# <swiftbar.hideDisablePlugin>true</swiftbar.hideDisablePlugin>
# <swiftbar.hideSwiftBar>true</swiftbar.hideSwiftBar>
# <swiftbar.runInBash>false</swiftbar.runInBash>

"""Display ChatGPT Codex quota in SwiftBar."""

import base64
import json
import math
import sys
from pathlib import Path
import os
import select
import shutil
import subprocess
import time

sys.path.insert(0, str(Path(__file__).resolve().parent / ".lib"))
from bar import cache_json, format_duration, label, lock, plugin_dir, progress_diff, read_json

CACHE = plugin_dir("cache", __file__) / "limits.json"
WEEK, FIVE_HOURS = 10080, 300
DAY = 86400

TITLE_STYLE = "font='Sarasa Mono SC' refresh=true size=13 valign=-1"
ROW_STYLE = "refresh=true font='Sarasa Mono SC' size=13"
USAGE_URL = "https://chatgpt.com/settings/usage?tab=analytics"


def fetch_usage():
    # SwiftBar launched from Finder may omit Homebrew from PATH.
    path = os.pathsep.join((os.environ.get("PATH", ""), "/opt/homebrew/bin", "/usr/local/bin"))
    codex = shutil.which("codex", path=path)
    if not codex:
        raise RuntimeError("找不到 Codex CLI")

    env = {**os.environ, "PATH": path}
    with subprocess.Popen(
        [codex, "app-server"],
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as server:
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
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not select.select([server.stdout], [], [], remaining)[0]:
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
            close_server(server)


def close_server(server):
    if server.poll() is not None:
        return
    try:
        server.stdin.close()  # EOF lets app-server finish before the fallback signals.
    except OSError:
        pass
    try:
        server.wait(timeout=0.8)
    except subprocess.TimeoutExpired:
        server.terminate()
        try:
            server.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()


def parse_windows(quota):
    bucket = (quota.get("rateLimitsByLimitId") or {}).get("codex") or quota.get("rateLimits") or {}
    result = {}
    for window in (bucket.get("primary"), bucket.get("secondary")):
        if not isinstance(window, dict):
            continue
        length, used = window.get("windowDurationMins"), window.get("usedPercent")
        if length not in (WEEK, FIVE_HOURS) or type(used) not in (float, int) or not 0 <= used <= 100:
            continue
        reset = window.get("resetsAt")
        if type(reset) not in (float, int) or not math.isfinite(reset) or reset <= 0:
            reset = None
        result[str(int(length))] = {"used": used, "reset": reset}
    if not result:
        raise RuntimeError("暂未返回周额度或 5 小时额度")
    return result


def history_for(old, week, now):
    """Only compare samples within a single weekly window."""
    if not week or not week["reset"] or week["reset"] <= now:
        return []
    last = old.get("windows", {}).get(str(WEEK), {})
    history = []
    if last.get("reset") == week["reset"] and last.get("used", 0) <= week["used"]:
        history = [
            [t, value]
            for t, value in old.get("history", [])
            if now - DAY - 900 <= t < now and 0 <= value <= week["used"]
        ]
    if history and now - history[-1][0] < 60:
        history.pop()
    history.append([now, week["used"]])
    return history


def trend(history, remaining, seconds_left):
    if len(history) < 2 or seconds_left <= 0 or remaining <= 0:
        return []
    end, used = history[-1]
    first, baseline = min(history, key=lambda point: abs(end - DAY - point[0]))
    span = end - first
    if span < 3600:
        return []
    delta = max(0, used - baseline)
    hours = "24" if abs(span - DAY) <= 900 else f"{span / 3600:.1f}"
    lines = [f"近 {hours}h 消耗  {delta:.1f}%"]
    if delta:
        seconds = remaining * span / delta
        if seconds < seconds_left:
            lines.append("按近期速度预计提前用完  " + format_duration(seconds_left - seconds))
        else:
            lines.append("按近期速度预计可用至重置")
    return lines


def quota_image(bars):
    """Draw used quota and an elapsed-time tick in a monochrome SwiftBar template."""
    single = len(bars) == 1
    height = 7 if single else 4
    start = 1 if single and bars[0][0] == "W" else 10
    width = start + 51
    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="18" '
        f'font-family="Sarasa Mono SC, monospace" font-size="{13 if single else 9.5}">'
    ]
    for i, (name, used, elapsed) in enumerate(bars):
        center = 9 if single else 4.5 + 9 * i
        # Retina 下字母高度分别为 20 和 14 像素，基线与进度条中心相差半个字高。
        baseline = center + (5 if single else 3.5)
        y = center - height / 2
        if not single or name == "H":
            svg.append(f'<text x="1.5" y="{baseline}">{name}</text>')
        svg.append(f'<rect x="{start}" y="{y}" width="50" height="{height}" rx="2" opacity=".25"/>')
        if used:
            svg.append(f'<rect x="{start}" y="{y}" width="{used / 2:.2f}" height="{height}" rx="2"/>')
        if elapsed is not None:
            x = start + 50 * elapsed
            svg.append(f'<path d="M{x:.2f} {y - 2}v{height + 4}" stroke="black" stroke-width="1.5"/>')
    svg.append("</svg>")
    return base64.b64encode("".join(svg).encode()).decode("ascii")


def render(saved, now, error=""):
    week = saved["windows"].get(str(WEEK))
    short = saved["windows"].get(str(FIVE_HOURS))
    title, rows, bars = [], [], []
    swiftbar = bool(os.getenv("SWIFTBAR"))
    week_diff = ""
    for name, window, minutes in [("W", week, WEEK), ("H", short, FIVE_HOURS)]:
        if not window:
            continue
        used, reset = window["used"], window["reset"]
        left = reset - now if reset else None
        expired = left is not None and left <= 0
        exhausted = used >= 100
        if expired:
            value = "待更新"
        elif exhausted and left:
            value = format_duration(left)
        elif 99.5 <= used < 100:
            value = "99%+"
        else:
            value = f"{used:.0f}%"
        title.append(value if swiftbar and name == "W" and not short else f"{name} {value}")
        diff = ""
        elapsed = None
        if left and 0 < left < minutes * 60:
            elapsed = 1 - left / (minutes * 60)
            diff = f" {progress_diff(used / 100, elapsed):+.0f}%"
        if not expired and not exhausted:
            bars.append((name, used, elapsed))
        if not swiftbar and name == "W" and not exhausted:
            week_diff = diff
        if expired:
            rows.append(f"{name} 重置时间已过，等待新额度")
        else:
            rows.append(f"{name} 剩余  {100 - used:.1f}%")
            if left:
                rows.append(f"{name} 距重置  {format_duration(left)}" + (diff if name == "H" or not exhausted else ""))
                if name == "W" and not exhausted:
                    rows.append(f"每天可用  {min(100 - used, (100 - used) * DAY / left):.1f}%")
                    rows.extend(trend(saved.get("history", []), 100 - used, left))
        if name == "W" and exhausted and not expired:
            break
    if swiftbar and bars and len(bars) == len(title):
        print(f"{'·' if error else ''} | {TITLE_STYLE} templateImage={quota_image(bars)}")
    else:
        text = (" ".join(title) or "Codex") + week_diff
        print(f"{text}{' ·' if error else ''} | {TITLE_STYLE}")
    print("---")
    if error:
        stamp = time.strftime("%m-%d %H:%M", time.localtime(saved["ts"]))
        print(f"缓存于 {stamp} · {label(error)} | color=#FF9500 refresh=true")
    for row in rows:
        print(f"{row} | {ROW_STYLE}")
    print("---")
    print("立即刷新 | refresh=true")
    print(f"Usage | href={USAGE_URL}")


def read_usage():
    with lock(CACHE.with_suffix(".lock")):
        old = read_json(CACHE)
        if (
            old.get("windows")
            and 0 <= time.time() - old.get("ts", 0) < 15
            and os.getenv("SWIFTBAR_PLUGIN_REFRESH_REASON") in ("Schedule", "FirstLaunch", "WakeFromSleep")
        ):
            return old
        windows = parse_windows(fetch_usage())
        now = time.time()
        try:
            history = history_for(old, windows.get(str(WEEK)), now)
        except (AttributeError, ValueError, TypeError, KeyError):
            history = history_for({}, windows.get(str(WEEK)), now)
        saved = {"ts": now, "windows": windows, "history": history}
        cache_json(CACHE, saved)
        return saved


def main():
    try:
        render(read_usage(), time.time())
        return
    except TimeoutError:
        error = "读取 Codex 用量超时"
    except RuntimeError as exc:
        error = str(exc)
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        error = "无法读取 Codex app-server 响应"
    saved = read_json(CACHE)
    if saved.get("windows") and saved.get("ts"):
        try:
            render(saved, time.time(), error)
            return
        except (KeyError, TypeError, AttributeError, ValueError, OverflowError, OSError):
            pass
    print(
        f"Codex ? | {TITLE_STYLE}\n---\n{label(error)} | refresh=true\n立即刷新 | refresh=true\nUsage | href={USAGE_URL}"
    )


if __name__ == "__main__":
    main()
