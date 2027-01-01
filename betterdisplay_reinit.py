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

执行中图标为橘色，结束后短暂显示绿色或红色。
"""

import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / ".lib"))
from bar import ORANGE, RED, button_icon, cache_json, label, lock, plugin_dir, quote, read_json, refresh

CLI = "/Applications/BetterDisplay.app/Contents/MacOS/BetterDisplay"
DISPLAY_NAME = "Mi Monitor"
STATE_PATH = plugin_dir("cache", __file__) / "last.json"
CLI_TIMEOUT = 30
DONE_TTL = 40

# 镂空刷新箭头，随菜单栏的深浅外观自动着色。
ICON = """
  <path fill-rule="evenodd" d="M2 2h12q2 0 2 2v7.5q0 2-2 2H2q-2 0-2-2V4q0-2 2-2Z
    M11.75 9.35A4.1 4.1 0 1 1 11 4.95L12.25 3.7V7.5H8.45L10 5.95
    A2.7 2.7 0 1 0 10.46 8.8A.7.7 0 0 1 11.75 9.35Z"/>
  <path d="M6 13h4l.5 2H11.5a.5.5 0 0 1 0 1h-7a.5.5 0 0 1 0-1H5.5Z"/>
"""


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
    with lock(STATE_PATH.with_suffix(".lock"), wait=False) as idle:
        state = read_json(STATE_PATH)
    tooltip, color = f"重新初始化 {DISPLAY_NAME}（BetterDisplay）", None
    if not idle:
        color, tooltip = ORANGE, f"正在重新初始化 {DISPLAY_NAME}"
    elif 0 <= time.time() - state.get("ts", 0) < DONE_TTL:
        if state.get("ok"):
            color, tooltip = "#34C759", f"{DISPLAY_NAME} 初始化完成"
        else:
            color = RED
            tooltip = (
                label(state.get("output", ""))[:140].replace('"', "”").replace("'", "’")
                or "初始化失败，点击重试"
            )
    print(
        f" | {button_icon(ICON, color)} bash={quote(sys.executable)} "
        f"param1={quote(Path(__file__).resolve())} "
        f"param2=--reinit terminal=false refresh=true tooltip={quote(tooltip)}"
    )


if __name__ == "__main__":
    if "--reinit" in sys.argv:
        with lock(STATE_PATH.with_suffix(".lock"), wait=False) as acquired:
            if acquired:
                refresh("betterdisplay_reinit")
                reinit()
    elif sys.argv[1:2] == ["--clear"]:
        clear_after(float(sys.argv[2]))
    else:
        render()
