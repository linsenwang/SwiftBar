"""Both menus use decreases dated by the later sample. Deposits never offset costs."""

import json
import math
import os
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

from bar import label, lock, parse_toml, plugin_dir

BJT = timezone(timedelta(hours=8))
CONFIG_PATH = Path.home() / ".kimi-code/config.toml"
BALANCE_URL = "https://api.deepseek.com/user/balance"
OR_CREDITS_URL = "https://openrouter.ai/api/v1/credits"
USD_CNY_RATE = 6.76


def get_api_key():
    config = parse_toml(CONFIG_PATH.read_text(encoding="utf-8"))
    key = config.get("providers", {}).get("deepseek", {}).get("api_key")
    if not isinstance(key, str) or not key.strip():
        raise ValueError("未设置 [providers.deepseek] api_key")
    return key.strip()


def fetch_balance(api_key: str) -> float:
    """调用 api.deepseek.com/user/balance 获取当前总余额（CNY）。

    用 total_balance（= granted_balance + topped_up_balance），因为 DeepSeek
    会优先扣赠送/返钱余额，只看 topped_up_balance 会导致余额“不动”、花费为 0。
    """
    req = urllib.request.Request(
        BALANCE_URL,
        headers={
            "Accept": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.load(resp)
    for info in data.get("balance_infos", []):
        if info.get("currency") == "CNY":
            total = info.get("total_balance")
            if total is not None:
                return float(total)
            # 兼容旧字段: 无 total_balance 时退回充值余额
            return float(info["topped_up_balance"])
    raise ValueError("缺少人民币余额")


def fetch_or_balance(mgmt_key: str) -> tuple[float, float]:
    """调用 openrouter.ai/api/v1/credits 获取账户余额（USD）。

    返回 (total_credits, total_usage)，剩余 = total_credits - total_usage。
    """
    req = urllib.request.Request(
        OR_CREDITS_URL,
        headers={
            "Accept": "application/json",
            "Authorization": f"Bearer {mgmt_key}",
        },
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.load(resp)
    d = data.get("data", {}) or {}
    return float(d["total_credits"]), float(d["total_usage"])


def load_records(path):
    if not path.exists():
        return []
    records = []
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            try:
                record = json.loads(line)
                stamp = datetime.fromisoformat(record["ts"])
                amount = float(record["balance"])
                if stamp.tzinfo and math.isfinite(amount):
                    records.append((stamp.astimezone(BJT), amount))
            except (ValueError, TypeError, KeyError):
                continue
    return sorted(records, key=lambda r: r[0])


def update_records(path, balance, now):
    with lock(path.with_suffix(".lock")):
        records = load_records(path)
        if balance is not None and (not records or abs(records[-1][1] - balance) >= 0.0001):
            with path.open("a", encoding="utf-8") as out:
                out.write(json.dumps({"ts": now.isoformat(timespec="seconds"), "balance": balance}) + "\n")
            records.append((now, balance))
        return records


def summarize(records, now, rate=1.0):
    daily = defaultdict(float)
    month = week = 0.0
    for (_, prev), (ts, value) in zip(records, records[1:]):
        if ts > now:
            continue
        cost = max(0, prev - value) * rate
        daily[ts.date()] += cost
        if (ts.year, ts.month) == (now.year, now.month):
            month += cost
        if ts >= now - timedelta(days=7):
            week += cost
    return {
        "today": daily[now.date()],
        "month": month,
        "week": week,
        "daily": daily,
        "balance": records[-1][1] * rate,
    }


def main(argos=False):
    store = plugin_dir("data")
    management_key = os.environ.get("OPENROUTER_MANAGEMENT_KEY", "").strip()
    providers = [("D", "deepseek", 1.0)]
    issues = []
    if not argos:
        if management_key:
            providers.append(("R", "openrouter", USD_CNY_RATE))
        else:
            issues.append("R 未配置 OPENROUTER_MANAGEMENT_KEY")
    results = {}
    for prefix, name, rate in providers:
        value = None
        try:
            if prefix == "D":
                value = fetch_balance(get_api_key())
            else:
                credits, used = fetch_or_balance(management_key)
                value = credits - used
            if not math.isfinite(value):
                raise ValueError("无效余额")
        except (ValueError, KeyError, OSError, TypeError, AttributeError, RuntimeError) as exc:
            value = None
            issues.append(f"{prefix} 读取失败 · {label(exc)}")
        try:
            now = datetime.now(BJT)
            records = update_records(store / f"{name}_balance_log.jsonl", value, now)
            if records:
                results[prefix] = summarize(records, now, rate)
                if value is None:
                    issues.append(f"{prefix} 使用最后记录的余额 {records[-1][0]:%m-%d %H:%M}")
        except OSError:
            issues.append(f"{prefix} 余额记录读写失败")
    style = "font='Noto Sans Mono' size=9" if argos else "font='Sarasa Mono SC' size=13"
    title = f"{sum(row['today'] for row in results.values()):.2f}" if results else "?"
    title_style = "size=10" if argos else style
    print(f"{title} | {title_style} refresh=true")
    print("---")

    def row(name, getter, dim=False):
        data = "  ".join(f"{'' if argos else key + ' '}{getter(item):.2f}" for key, item in results.items())
        print(f"{name}  {data} | {style} refresh=true" + (" color=#888888" if dim else ""))

    if results:
        if not argos:
            print(f"9-12 14-18 | {style} refresh=true")
        row("M", lambda item: item["month"])
        row("7D", lambda item: item["week"])
        print("---")
        for ago in range(4, -1, -1):
            day = now.date() - timedelta(days=ago)
            name = {0: "今天", 1: "昨天"}.get(ago, day.strftime("%m-%d"))
            row(name, lambda item: item["daily"][day], not any(x["daily"][day] for x in results.values()))
        print("---")
        row("余额", lambda item: item["balance"])
    for issue in issues:
        print(f"{issue} | color=#FF9500 refresh=true")
    print("---")
    print("DeepSeek | href=https://platform.deepseek.com/usage")
    if not argos:
        print("OpenRouter | href=https://openrouter.ai/credits")
    print("刷新 | refresh=true")
