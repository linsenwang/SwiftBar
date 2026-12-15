#!/usr/bin/env python3
# <swiftbar.hideAbout>true</swiftbar.hideAbout>
# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>
# <swiftbar.hideLastUpdated>true</swiftbar.hideLastUpdated>
# <swiftbar.hideDisablePlugin>true</swiftbar.hideDisablePlugin>
# <swiftbar.hideSwiftBar>true</swiftbar.hideSwiftBar>
# <swiftbar.runInBash>false</swiftbar.runInBash>

"""只读未读数。点击和 local_rss 请求共用一个刷新任务。"""

import datetime as dt
import plistlib
import sqlite3
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / ".lib"))
from bar import cache_json, label, lock, plugin_dir, quote, read_json, refresh

ACCOUNTS_DIR = (
    Path.home()
    / "Library"
    / "Containers"
    / "com.ranchero.NetNewsWire-Evergreen"
    / "Data"
    / "Library"
    / "Application Support"
    / "NetNewsWire"
    / "Accounts"
)
CACHE_DIR = plugin_dir("cache", __file__)
STATE_PATH = CACHE_DIR / "refresh.json"
UNREAD_PATH = CACHE_DIR / "counts.json"
# Keep this hand-off path in sync with local_rss/run.sh.
REQUEST_PATH = Path.home() / "Library/Caches/swiftbar-netnewswire.request"
DONE_SHOW_SECONDS = 2
VERIFY_SECONDS = 15
UI_STATE_TTL = 55

REFRESH_SCRIPT = """
tell application "System Events"
    if not (exists process "NetNewsWire") then return "not-running"
    tell process "NetNewsWire"
        try
            perform action "AXPress" of menu item "Refresh" of menu 1 of menu bar item "File" of menu bar 1
            return "ok"
        end try
        repeat with mbi in menu bar items of menu bar 1
            try
                perform action "AXPress" of menu item "Refresh" of menu 1 of mbi
                return "ok"
            end try
        end repeat
    end tell
end tell
return "no-menu"
"""


def read_settings(account_dir):
    with open(account_dir / "Settings.plist", "rb") as source:
        data = plistlib.load(source)
    if not isinstance(data, dict) or "isActive" not in data:
        raise ValueError("账号配置不完整")
    return data


def active_accounts():
    for attempt in range(5):
        try:
            directories = sorted(ACCOUNTS_DIR.iterdir())
            break
        except InterruptedError:
            if attempt == 4:
                raise
            time.sleep(0.05)
    accounts = []
    for directory in directories:
        if directory.name.startswith(".") or not directory.is_dir():
            continue
        db = directory / "DB.sqlite3"
        if not db.exists() and not (directory / "Settings.plist").exists():
            continue
        settings = read_settings(directory)
        if settings["isActive"]:
            name = (
                settings.get("name")
                or settings.get("username")
                or ("On My Mac" if directory.name == "OnMyMac" else "账号")
            )
            accounts.append((name, db))
    return accounts


def unread_count(db_path: Path) -> int:
    quoted = urllib.parse.quote(str(db_path))
    con = sqlite3.connect(f"file:{quoted}?mode=ro", uri=True, timeout=2.0)
    try:
        row = con.execute(
            "SELECT COUNT(*) FROM statuses s JOIN articles a ON a.articleID = s.articleID WHERE s.read = 0"
        ).fetchone()
        return int(row[0]) if row else 0
    finally:
        con.close()


def app_running() -> bool:
    return (
        subprocess.run(
            ["/usr/bin/pgrep", "-x", "NetNewsWire"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode
        == 0
    )


def trigger_refresh() -> tuple:
    """后台按下 NetNewsWire 的 Refresh 菜单项。返回 (成功与否, 错误信息)。"""
    if not app_running():
        subprocess.run(
            ["/usr/bin/open", "-a", "NetNewsWire"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(20):
            if app_running():
                break
            time.sleep(0.25)
        time.sleep(1.5)

    last_error = ""
    for _ in range(3):
        try:
            proc = subprocess.run(
                ["/usr/bin/osascript", "-e", REFRESH_SCRIPT],
                capture_output=True,
                text=True,
                timeout=20,
            )
        except subprocess.TimeoutExpired:
            return False, "调用刷新超时"

        output = (proc.stdout or "").strip()
        last_error = (proc.stderr or "").strip().splitlines()[0] if (proc.stderr or "").strip() else ""

        if proc.returncode == 0 and output == "ok":
            return True, ""
        if output == "not-running":
            return False, "NetNewsWire 未运行"
        if output == "no-menu":
            time.sleep(0.5)
            continue
        if last_error:
            return False, last_error[:120]
        return False, "未找到 Refresh 菜单项"

    return False, "未找到 Refresh 菜单项（可能缺少辅助功能权限）"


def fmt_time(ts: float) -> str:
    value = dt.datetime.fromtimestamp(ts)
    if value.date() == dt.datetime.now().date():
        return value.strftime("%H:%M:%S")
    return value.strftime("%m-%d %H:%M:%S")


READ_ERRORS = (OSError, ValueError, sqlite3.Error, plistlib.InvalidFileException)


def fetch_marker(db):
    end = read_settings(db.parent).get("lastArticleFetchEndTime")
    if isinstance(end, dt.datetime):
        return end.replace(tzinfo=dt.timezone.utc).timestamp() if end.tzinfo is None else end.timestamp()
    return 0


def wait_for_completion(before, started):
    deadline = time.monotonic() + VERIFY_SECONDS
    if not before:
        return None
    while time.monotonic() < deadline:
        times = [fetch_marker(path) for path in before]
        if all(t > old and t >= started - 1 for t, old in zip(times, before.values())):
            return max(times)
        time.sleep(0.5)
    return None


def update_ui(state, status):
    state.update(ui_state=status, ui_state_time=time.time())
    cache_json(STATE_PATH, state)
    try:
        refresh("netnewswire_unread")
    except (OSError, subprocess.TimeoutExpired):
        pass


def handle_refresh():
    with lock(CACHE_DIR / "refresh.lock", wait=False) as acquired:
        if not acquired:
            return
        state = read_json(STATE_PATH)
        state.update(last_error="", pending=False)
        update_ui(state, "fetching")
        try:
            try:
                before = {db: fetch_marker(db) for _, db in active_accounts()}
            except READ_ERRORS:
                # Still let the app refresh when the initial account scan failed.
                before = {}
            started = time.time()
            ok, message = trigger_refresh()
            if not ok:
                state["last_error"] = message
            else:
                state["last_request"] = started
                state["pending"] = True
                completed = wait_for_completion(before, started)
                if completed:
                    state.update(last_success=completed, pending=False)
                    update_ui(state, "done")
                    time.sleep(DONE_SHOW_SECONDS)
        except READ_ERRORS + (subprocess.TimeoutExpired,) as exc:
            state["last_error"] = str(exc)
        finally:
            update_ui(state, "")


def take_request():
    with lock(CACHE_DIR / "request.lock"):
        try:
            raw = REQUEST_PATH.read_text(encoding="utf-8").strip()
            if not raw:  # producer may not have finished writing
                return False
            REQUEST_PATH.unlink()
            return 0 <= time.time() - float(raw) <= 300
        except (OSError, ValueError):
            return False


def snapshot():
    try:
        accounts = active_accounts()
        if not accounts:
            return [], "未读取到启用的 NetNewsWire 账号"
        pairs = [(name, unread_count(db)) for name, db in accounts]
    except READ_ERRORS as exc:
        return [], f"读取未读数失败 · {exc}"
    cache_json(UNREAD_PATH, {"ts": time.time(), "total": sum(count for _, count in pairs)})
    return pairs, ""


def reconcile_pending(state):
    """A feed sync can take longer than the interactive wait."""
    if not state.get("pending") or not state.get("last_request"):
        return state
    with lock(CACHE_DIR / "refresh.lock", wait=False) as acquired:
        if not acquired:
            return state
        latest = read_json(STATE_PATH)
        if not latest.get("pending") or latest.get("last_request") != state["last_request"]:
            return latest
        try:
            markers = [fetch_marker(db) for _, db in active_accounts()]
        except READ_ERRORS:
            return state
        if markers and min(markers) >= state["last_request"]:
            latest.update(last_success=max(markers), pending=False, last_error="")
            cache_json(STATE_PATH, latest)
        return latest


def render():
    state = reconcile_pending(read_json(STATE_PATH))
    pairs, error = snapshot()
    total = sum(count for _, count in pairs)
    saved = read_json(UNREAD_PATH) if error else {}
    ui = state.get("ui_state") if 0 <= time.time() - state.get("ui_state_time", 0) < UI_STATE_TTL else ""
    color = ""
    if error:
        title, color = "?", " color=red"
        if isinstance(saved.get("total"), int) and saved.get("ts"):
            title, color = f"{saved['total']} ·", " color=#888888"
    elif ui == "fetching":
        title = f"↻ {total}"
    elif ui == "done":
        title, color = f"✓ {total}", " color=green"
    else:
        title = str(total)
        if total:
            color = " color=#007AFF"
    print(
        f"{title} | bash={quote(sys.executable)} param1={quote(Path(__file__).resolve())} param2=--click terminal=false{color}"
    )
    print("---")
    for name, count in pairs:
        shade = "#FF6600" if count else "#888888"
        print(f"{label(name)}: {count} | size=12 color={shade}")
    if error:
        print(f"{label(error)} | size=12 color=red")
        if saved.get("ts"):
            print(f"缓存于 {fmt_time(saved['ts'])} | size=12 color=#888888")
    print("---")
    if ui == "fetching":
        print("正在等待 NetNewsWire 完成刷新 | size=12")
    elif state.get("pending") and state.get("last_request"):
        print(f"已请求刷新 {fmt_time(state['last_request'])}，尚未确认完成 | size=12 color=#888888")
    success = state.get("last_success")
    print(f"上次确认抓取完成 {fmt_time(success) if success else '暂无'} | size=12 color=#888888")
    message = state.get("last_error", "")
    if message:
        print(f"抓取失败 {label(message)} | size=12 color=red")
        if any(k in message.lower() for k in ("assistive", "辅助功能", "-1719", "25211", "listen event")):
            for name, suffix in [("辅助功能", "Accessibility"), ("自动化", "Automation")]:
                print(
                    f"打开{name}设置 | bash=/usr/bin/open param1=x-apple.systempreferences:com.apple.preference.security?Privacy_{suffix} terminal=false"
                )


def main():
    if "--click" in sys.argv:
        handle_refresh()
        return
    if take_request():
        # Return menu output immediately. Only the worker waits for completion.
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--click"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    render()


if __name__ == "__main__":
    main()
