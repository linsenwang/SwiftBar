import calendar
import json
import os
import sqlite3
from bar import (
    atomic_write,
    cache_json,
    format_duration,
    label,
    lock,
    plugin_dir,
    progress_diff,
    read_json,
    write_json,
)
import subprocess
import time
import urllib.request
import urllib.error
from datetime import datetime, timezone

CREDENTIALS_PATH = os.path.expanduser("~/.kimi-code/credentials/kimi-code.json")
USAGE_URL = "https://api.kimi.com/coding/v1/usages"

WEB_TOKEN_PATH = os.path.expanduser("~/.kimi-code/credentials/kimi-web-token.json")
WEBBRIDGE_URL = "http://127.0.0.1:10086/command"
WEBBRIDGE_BIN = os.path.expanduser("~/.kimi-webbridge/bin/kimi-webbridge")
WEBBRIDGE_SESSION = "kimi-usage-token-refresh"

MONTHLY_TTL = 30 * 60
RETRY_DELAY = 5 * 60


def get_access_token() -> str:
    with open(CREDENTIALS_PATH, "r") as f:
        data = json.load(f)
    return data["access_token"]


def fetch_usage(max_retries=3, base_delay=1.0, allow_refresh=True):
    token = get_access_token()
    req = urllib.request.Request(
        USAGE_URL,
        headers={"Authorization": f"Bearer {token}"},
    )

    last_exception = None
    for attempt in range(max_retries):
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            last_exception = e
            # 401 可能是 token 过期，尝试运行 kimi 刷新 session
            if e.code == 401 and allow_refresh and attempt < max_retries - 1:
                try:
                    # 运行 kimi 命令触发登录流程刷新 token，设置超时避免长时间等待
                    subprocess.run(
                        [os.path.expanduser("~/.kimi-code/bin/kimi")], capture_output=True, timeout=15
                    )
                    # 重新读取 token
                    token = get_access_token()
                    req = urllib.request.Request(
                        USAGE_URL,
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    # 不再允许刷新，避免无限循环
                    allow_refresh = False
                    continue
                except Exception:
                    pass
            if attempt < max_retries - 1:
                delay = base_delay * (2**attempt)
                time.sleep(delay)
            else:
                raise last_exception
        except (urllib.error.URLError, TimeoutError) as e:
            last_exception = e
            if attempt < max_retries - 1:
                delay = base_delay * (2**attempt)
                time.sleep(delay)
            else:
                raise last_exception
        except Exception:
            raise


# ---------- 月度用量 (www.kimi.com membership/quota) ----------


def get_web_token() -> str:
    with open(WEB_TOKEN_PATH, "r") as f:
        data = json.load(f)
    return data["access_token"]


def save_web_token(token: str) -> None:
    write_json(WEB_TOKEN_PATH, {"access_token": token})


def webbridge_call(action: str, args: dict, timeout: float = 10):
    body = json.dumps({"action": action, "args": args, "session": WEBBRIDGE_SESSION}).encode("utf-8")
    req = urllib.request.Request(
        WEBBRIDGE_URL,
        data=body,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def ensure_webbridge() -> bool:
    """尝试连接 WebBridge；未运行则自动启动。"""
    try:
        webbridge_call("list_tabs", {}, timeout=3)
        return True
    except Exception:
        pass

    if not os.path.exists(WEBBRIDGE_BIN):
        return False

    try:
        subprocess.run(
            [WEBBRIDGE_BIN, "start"],
            check=True,
            timeout=10,
            capture_output=True,
        )
        for _ in range(10):
            try:
                webbridge_call("list_tabs", {}, timeout=1)
                return True
            except Exception:
                time.sleep(0.3)
    except Exception:
        return False
    return False


def refresh_token_via_webbridge() -> str:
    """通过 WebBridge 从浏览器 localStorage 重新获取 access_token。"""
    if not ensure_webbridge():
        raise RuntimeError("Kimi WebBridge 未运行或无法启动")

    opened = False
    try:
        tabs_resp = webbridge_call("list_tabs", {}, timeout=3)
        tabs = tabs_resp.get("data", {}).get("tabs", [])
        kimi_tab = next(
            (t for t in tabs if "kimi.com" in t.get("url", "")),
            None,
        )
        if kimi_tab:
            webbridge_call("find_tab", {"url": kimi_tab["url"]}, timeout=3)
        else:
            webbridge_call(
                "navigate",
                {
                    "url": "https://www.kimi.com/membership/subscription?tab=quota",
                    "newTab": True,
                    "group_title": "Kimi 用量 Token 刷新",
                },
                timeout=5,
            )
            opened = True
            time.sleep(2)
    except Exception as e:
        raise RuntimeError(f"无法操作浏览器标签页: {e}")

    code = '(()=>{try{return localStorage.getItem("access_token")||""}catch(e){return ""}})()'
    try:
        result = webbridge_call("evaluate", {"code": code}, timeout=5)
        token = result.get("data", {}).get("value", "")
    except Exception as e:
        raise RuntimeError(f"无法读取浏览器 Token: {e}")

    if not token:
        raise RuntimeError("浏览器中未找到 access_token，请确认已登录 kimi.com")

    save_web_token(token)

    if opened:
        try:
            webbridge_call("close_tab", {}, timeout=3)
        except Exception:
            pass

    return token


def fetch_subscription(token: str) -> dict:
    """获取会员订阅/额度总览，并转换为旧的 subscriptionBalance 兼容格式。"""
    url = "https://www.kimi.com/apiv2/kimi.gateway.membership.v2.MembershipService/GetSubscription"
    req = urllib.request.Request(
        url,
        data=b"{}",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.load(resp)

    balances = data.get("balances", [])
    # 优先取全站通用额度（FEATURE_OMNI），否则取第一个订阅类额度
    balance = next(
        (b for b in balances if b.get("feature") == "FEATURE_OMNI"),
        next((b for b in balances if b.get("type") == "SUBSCRIPTION"), {}),
    )
    return {
        "subscriptionBalance": {
            "amountUsedRatio": balance.get("amountUsedRatio", 0),
            "expireTime": balance.get("expireTime", ""),
        },
        "ratelimitCode5h": {},
        "ratelimitCode7d": {},
    }


def fetch_balance_actions(token: str, page_token: str = "", page_size: int = 100) -> dict:
    url = "https://www.kimi.com/apiv2/kimi.gateway.membership.v2.MembershipService/ListBalanceActions"
    payload = json.dumps({"pageSize": page_size, "pageToken": page_token}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.load(resp)


def archive_monthly_usage(stat, actions):
    store = plugin_dir("data")
    store.mkdir(parents=True, exist_ok=True, mode=0o700)
    now = datetime.now(timezone.utc)
    day = now.date().isoformat()
    path = store / "kimi_monthly_summary.jsonl"
    summary = {
        "date": day,
        "recorded_at": now.isoformat(),
        "subscription_balance": stat.get("subscriptionBalance", {}),
        "ratelimit_5h": stat.get("ratelimitCode5h", {}),
        "ratelimit_7d": stat.get("ratelimitCode7d", {}),
    }
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    entry = json.dumps(summary, ensure_ascii=False)
    if lines and json.loads(lines[-1]).get("date") == day:
        lines[-1] = entry
    else:
        lines.append(entry)
    atomic_write(path, "\n".join(lines) + "\n")
    append_actions(store / "kimi_usage_records.jsonl", actions, now)


def append_actions(path, actions, now):
    # Rebuild the small ID index only when the JSONL changed outside this transaction.
    db_path = plugin_dir("cache") / "actions.sqlite3"
    db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = sqlite3.connect(str(db_path))
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS ids (id TEXT PRIMARY KEY)")
            db.execute("CREATE TABLE IF NOT EXISTS log (size INTEGER, modified INTEGER)")
            metadata = db.execute("SELECT size, modified FROM log").fetchone()
            with path.open("a+", encoding="utf-8") as stream:
                info = os.fstat(stream.fileno())
                if metadata != (info.st_size, info.st_mtime_ns):
                    db.execute("DELETE FROM ids")
                    stream.seek(0)
                    for line in stream:
                        if not line.strip():
                            continue
                        item = json.loads(line)
                        if item.get("id"):
                            db.execute("INSERT OR IGNORE INTO ids VALUES (?)", (item["id"],))
                stream.seek(0, 2)
                for action in actions:
                    key = action.get("id")
                    if not key or not db.execute("INSERT OR IGNORE INTO ids VALUES (?)", (key,)).rowcount:
                        continue
                    items = action.get("items") or [{}]
                    record = {k: action.get(k) for k in ("id", "timestamp", "feature", "title", "status")}
                    record.update(amount_ratio=items[0].get("amountRatio"), recorded_at=now.isoformat())
                    stream.write(json.dumps(record, ensure_ascii=False) + "\n")
                stream.flush()
                info = os.fstat(stream.fileno())
                db.execute("DELETE FROM log")
                db.execute("INSERT INTO log VALUES (?, ?)", (info.st_size, info.st_mtime_ns))
    finally:
        db.close()


def monthly_usage():
    cache = plugin_dir("cache") / "monthly.json"
    with lock(cache.with_suffix(".lock")):
        saved = read_json(cache)
        if 0 <= time.time() - saved.get("ts", 0) < (RETRY_DELAY if saved.get("error") else MONTHLY_TTL):
            return saved.get("stat"), saved.get("error", "")
        stat = saved.get("stat")
        error = ""
        try:
            token = get_web_token()
            try:
                stat = fetch_subscription(token)
            except urllib.error.HTTPError as e:
                if e.code != 401:
                    raise
                token = refresh_token_via_webbridge()
                stat = fetch_subscription(token)
            actions, cursor = [], ""
            for _ in range(3):
                page = fetch_balance_actions(token, page_token=cursor, page_size=50)
                actions.extend(page.get("actions", []))
                cursor = page.get("nextPageToken")
                if not cursor:
                    break
            archive_monthly_usage(stat, actions)
        except Exception as exc:
            error = f"月度数据更新失败（{type(exc).__name__}）"
        cache_json(cache, {"ts": time.time(), "stat": stat, "error": error})
        return stat, error


def window(detail, duration, now):
    limit, used = float(detail.get("limit") or 0), float(detail.get("used") or 0)
    if limit <= 0:
        return "", "", ""
    fraction = used / limit
    diff = countdown = ""
    if detail.get("resetTime"):
        try:
            end = datetime.fromisoformat(detail["resetTime"].replace("Z", "+00:00"))
            seconds = (end - now).total_seconds()
            countdown = format_duration(seconds)
            if 0 < seconds <= duration:
                diff = f" {progress_diff(fraction, 1 - seconds / duration):+.0f}%"
        except (TypeError, ValueError):
            pass
    value = countdown if fraction >= 1 and countdown else f"{fraction:.0%}"
    return value, countdown, diff


def monthly_line(stat, now):
    sb = stat.get("subscriptionBalance") or {}
    fraction = float(sb.get("amountUsedRatio") or 0)
    line = f"{fraction:.1%}"
    try:
        end = datetime.fromisoformat(sb.get("expireTime", "").replace("Z", "+00:00"))
        year, month = (end.year, end.month - 1) if end.month > 1 else (end.year - 1, 12)
        start = end.replace(year=year, month=month, day=min(end.day, calendar.monthrange(year, month)[1]))
        ratio = (now - start) / (end - start)
        line = f"{max(0, (end - now).days)}D {line} {progress_diff(fraction, ratio):+.0f}%"
    except (TypeError, ValueError, AttributeError):
        pass
    return line


def main(argos=False):
    try:
        data = fetch_usage()
        now = datetime.now(timezone.utc)
        week = data.get("usage") or {}
        short = next(
            (
                item.get("detail", item)
                for item in data.get("limits", [])
                if str(item.get("window", {}).get("duration")) == "300"
                and "MINUTE" in item.get("window", {}).get("timeUnit", "")
            ),
            {},
        )
        w, w_reset, w_diff = window(week, 7 * 86400, now)
        h, h_reset, h_diff = window(short, 5 * 3600, now)
        exhausted = w and float(week.get("used") or 0) >= float(week.get("limit") or 0)
    except Exception as exc:
        print(f"Kimi ? | refresh=true\n---\n用量获取失败（{type(exc).__name__}） | refresh=true")
        return
    try:
        monthly, error = monthly_usage()
        summary = monthly_line(monthly, now) if monthly else ""
    except Exception:
        summary, error = "", "无法加载月度用量"
    title = "W " + w if w else ""
    if not exhausted:
        title += ((" H " + h) if h else "") + w_diff
    style = "font='Noto Sans Mono' size=10" if argos else "font='Sarasa Mono SC' size=13"
    title_style = "size=10" if argos else style
    print(f"{title.strip() or 'Kimi ?'} | {title_style} refresh=true")
    print("---")
    if w_reset:
        print(f"W {w_reset} | refresh=true {style}")
    if h_reset and not exhausted:
        print(f"H {h_reset}{h_diff} | refresh=true {style}")
    if summary:
        print(f"M {summary} | refresh=true {style}")
    if error:
        print(f"{label(error)} | color=red refresh=true")
    print("---")
    print("Kimi Console | href=https://www.kimi.com/code/console")
    print("Beta | href=https://www.kimi.com/code/beta")
