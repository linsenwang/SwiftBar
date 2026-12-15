#!/usr/bin/env python3
# <swiftbar.hideAbout>true</swiftbar.hideAbout>
# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>
# <swiftbar.hideLastUpdated>true</swiftbar.hideLastUpdated>
# <swiftbar.hideDisablePlugin>true</swiftbar.hideDisablePlugin>
# <swiftbar.hideSwiftBar>true</swiftbar.hideSwiftBar>
# <swiftbar.runInBash>false</swiftbar.runInBash>

"""
SwiftBar 插件: BetterDisplay 重初始化显示器

左键点击菜单栏标题，执行:
    BetterDisplay cli perform -reinitialize -name="Mi Monitor"

执行结果（成功 ✓ / 失败 ✕）会在标题上停留一小会儿。
"""

import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / ".lib"))
from bar import cache_json, label, lock, plugin_dir, quote, read_json, refresh

CLI = "/Applications/BetterDisplay.app/Contents/MacOS/BetterDisplay"
TITLE = "Mi"
DISPLAY_NAME = "Mi Monitor"
STATE_PATH = plugin_dir("cache", __file__) / "last.json"
CLI_TIMEOUT = 30
DONE_TTL = 40


def reinit() -> None:
    ok = False
    try:
        result = subprocess.run(
            [CLI, "cli", "perform", "-reinitialize", f"-name={DISPLAY_NAME}"],
            capture_output=True,
            text=True,
            timeout=CLI_TIMEOUT,
        )
        ok = result.returncode == 0
        output = (result.stdout or "") + (result.stderr or "")
    except (OSError, subprocess.TimeoutExpired) as exc:
        output = str(exc)

    token = time.time()
    if cache_json(STATE_PATH, {"ts": token, "ok": ok, "output": output[-400:]}):
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--clear", str(token)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )


def clear_after(token):
    time.sleep(max(0, min(DONE_TTL, token + DONE_TTL - time.time())) + 0.2)
    if read_json(STATE_PATH).get("ts") == token:
        refresh("betterdisplay_reinit")


def render():
    state = read_json(STATE_PATH)
    title, tooltip, color = TITLE, f"重新初始化 {DISPLAY_NAME}（BetterDisplay）", ""
    if 0 <= time.time() - state.get("ts", 0) < DONE_TTL:
        if state.get("ok"):
            title, color = TITLE + " ✓", " color=green"
        else:
            title, color = TITLE + " ✕", " color=red"
            tooltip = (
                label(state.get("output", ""))[:140].replace('"', "”").replace("'", "’")
                or "初始化失败，点击重试"
            )
    print(
        f"{title} | bash={quote(sys.executable)} param1={quote(Path(__file__).resolve())} "
        f"param2=--reinit terminal=false refresh=true size=10 tooltip={quote(tooltip)}{color}"
    )


if __name__ == "__main__":
    if "--reinit" in sys.argv:
        with lock(STATE_PATH.with_suffix(".lock"), wait=False) as acquired:
            if acquired:
                reinit()
    elif sys.argv[1:2] == ["--clear"]:
        clear_after(float(sys.argv[2]))
    else:
        render()
