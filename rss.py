#!/usr/bin/env python3
# <xbar.title>本地 RSS</xbar.title>
# <swiftbar.runInBash>false</swiftbar.runInBash>
# <swiftbar.hideAbout>true</swiftbar.hideAbout>
# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>
# <swiftbar.hideLastUpdated>true</swiftbar.hideLastUpdated>
# <swiftbar.hideDisablePlugin>true</swiftbar.hideDisablePlugin>
# <swiftbar.hideSwiftBar>true</swiftbar.hideSwiftBar>

import subprocess
import sys
from datetime import datetime
from pathlib import Path

SCRIPT = Path(__file__).resolve()
sys.path.insert(0, str(SCRIPT.parent / ".lib"))
from bar import ORANGE, RED, button_icon, cache_json, lock, plugin_dir, quote, read_json, refresh

RSS_DIR = Path.home() / "Downloads/local_rss"
CACHE = plugin_dir("cache", SCRIPT)


def icon(color):
    return button_icon(f"""
      <circle cx="3" cy="14" r="2"/>
      <path d="M2.1 8.3a6.6 6.6 0 0 1 6.6 6.6M2.1 3.1a11.8 11.8 0 0 1 11.8 11.8"
            fill="none" stroke="{color or 'black'}" stroke-width="2.2" stroke-linecap="round"/>
    """, color)


def run():
    # main.sh 会接管已有刷新，避免连续点击让按钮自己打断自己。
    with lock(CACHE / "run.lock", wait=False) as acquired:
        if not acquired:
            return
        refresh(SCRIPT.stem)
        try:
            result = subprocess.run(
                ["./main.sh"], cwd=RSS_DIR, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            ok = result.returncode == 0
        except OSError:
            ok = False
        cache_json(CACHE / "last.json", {"ok": ok, "time": datetime.now().strftime("%m-%d %H:%M")})
    refresh(SCRIPT.stem)


def render():
    with lock(CACHE / "run.lock", wait=False) as idle:
        last = read_json(CACHE / "last.json")
    color, tip = None, "点击刷新本地 RSS"
    if not idle:
        color, tip = ORANGE, "正在刷新本地 RSS"
    elif last:
        if not last.get("ok"):
            color, tip = RED, "点击重试"
        tip += f"（上次手动刷新 {last.get('time', '')} {'完成' if last.get('ok') else '失败'}）"
    print(
        f" | {icon(color)} bash={quote(sys.executable)} param1={quote(SCRIPT)} "
        f"param2=--run terminal=false tooltip={quote(tip)}"
    )


if __name__ == "__main__":
    if sys.argv[1:] == ["--run"]:
        subprocess.Popen(
            [sys.executable, str(SCRIPT), "--worker"], start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    elif sys.argv[1:] == ["--worker"]:
        run()
    else:
        render()
