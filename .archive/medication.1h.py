#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# <swiftbar.hideAbout>true</swiftbar.hideAbout>
# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>
# <swiftbar.hideLastUpdated>true</swiftbar.hideLastUpdated>
# <swiftbar.hideDisablePlugin>true</swiftbar.hideDisablePlugin>
# <swiftbar.hideSwiftBar>true</swiftbar.hideSwiftBar>
"""
SwiftBar 吃药记录插件
- 本机配置保存在 ~/.config/swiftbar/medication.json
- 下拉栏点击 +1 记录吃药，显示已吃数量、整板余数
- 自动显示 早/午/晚 服用情况
- 一键复制当前情况到剪贴板
文件名建议：medication.1h.py（每小时自动刷新）
"""

import os
import subprocess
import sys
from datetime import datetime, time, timedelta
from pathlib import Path

# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------

base = Path(__file__).resolve().parent
if base.name in (".disabled", ".archive", ".argos"):
    base = base.parent
sys.path.insert(0, str(base / ".lib"))
from bar import lock, plugin_dir, read_json, write_json

settings = read_json(Path.home() / ".config/swiftbar/medication.json")
MEDS = settings.get("MEDS", {})
DOSE_SEQUENCE = settings.get("DOSE_SEQUENCE", [])
STATE_PATH = plugin_dir("data", __file__) / "medication_state.json"


class StateUnavailable(Exception):
    pass


def remaining_slots(count, mod):
    """返回当前药板上还剩几格/几粒。"""
    r = count % mod
    return mod - r if r != 0 else 0

# ---------------------------------------------------------------------------
# 状态文件路径
# ---------------------------------------------------------------------------
def load_state():
    state = read_json(STATE_PATH)
    if not MEDS or not DOSE_SEQUENCE:
        raise StateUnavailable("请检查本机 medication.json 配置")
    for key in MEDS:
        entry = state.get(key)
        if not isinstance(entry, dict) or type(entry.get("count")) is not int or not isinstance(entry.get("doses"), list):
            raise StateUnavailable("记录缺失或损坏，请检查本地备份")
        try:
            if any(datetime.fromisoformat(ts).tzinfo is None for ts in entry["doses"]):
                raise ValueError
        except (ValueError, TypeError):
            raise StateUnavailable("记录时间异常，请检查本地备份") from None
    return state


def save_state(state):
    write_json(STATE_PATH, state)


def initialize():
    # An explicit action only. Never overwrite a damaged record.
    if MEDS and DOSE_SEQUENCE and not STATE_PATH.exists():
        save_state({key: {"count": 0, "doses": []} for key in MEDS})


# ---------------------------------------------------------------------------
# 时段工具
# ---------------------------------------------------------------------------
def current_period(now=None):
    """返回 (当前时段, 当前时段所属的参考日期)。"""
    if now is None:
        now = datetime.now().astimezone()
    h = now.hour
    today = now.date()
    if 4 <= h < 11:
        return "早", today
    elif 11 <= h < 17:
        return "午", today
    elif 17 <= h < 24:
        return "晚", today
    else:  # 0 <= h < 4，算前一天的晚
        return "晚", today - timedelta(days=1)


def period_window(ref_date, period):
    """返回某参考日期下某时段的起止时间（aware, 本地时区）。"""
    tz = datetime.now().astimezone().tzinfo
    if period == "早":
        start = datetime.combine(ref_date, time(4, 0)).replace(tzinfo=tz)
        end = datetime.combine(ref_date, time(11, 0)).replace(tzinfo=tz)
    elif period == "午":
        start = datetime.combine(ref_date, time(11, 0)).replace(tzinfo=tz)
        end = datetime.combine(ref_date, time(17, 0)).replace(tzinfo=tz)
    else:  # 晚：17:00 ~ 次日 04:00
        start = datetime.combine(ref_date, time(17, 0)).replace(tzinfo=tz)
        end = datetime.combine(ref_date + timedelta(days=1), time(4, 0)).replace(tzinfo=tz)
    return start, end


def is_taken_in_period(doses, ref_date, period):
    start, end = period_window(ref_date, period)
    for dose in doses:
        try:
            t = datetime.fromisoformat(dose)
        except Exception:
            continue
        if start <= t < end:
            return True
    return False


# ---------------------------------------------------------------------------
# 动作处理
# ---------------------------------------------------------------------------
def script_path():
    return os.environ.get("SWIFTBAR_PLUGIN_PATH", os.path.abspath(__file__))


def increment_med(key):
    state = load_state()
    if key not in state:
        state[key] = {"count": MEDS[key]["count"], "doses": []}
    state[key]["count"] += 1
    state[key]["doses"].append(datetime.now().astimezone().isoformat())
    # 只保留最近 90 天的记录，避免无限增长
    cutoff = (datetime.now().astimezone() - timedelta(days=90)).isoformat()
    state[key]["doses"] = [d for d in state[key]["doses"] if d > cutoff]
    save_state(state)


def next_sequence_dose(state, ref_date):
    """根据已完成项，返回序列中下一个该吃的项目 (idx, key, period)。"""
    last_idx = -1
    for i, (key, period) in enumerate(DOSE_SEQUENCE):
        doses = state.get(key, {}).get("doses", [])
        if is_taken_in_period(doses, ref_date, period):
            last_idx = i
    n = len(DOSE_SEQUENCE)
    for offset in range(1, n + 1):
        idx = (last_idx + offset) % n
        key, period = DOSE_SEQUENCE[idx]
        if not is_taken_in_period(state.get(key, {}).get("doses", []), ref_date, period):
            return idx, key, period
    return None, None, None


def forward_dose():
    """按 DOSE_SEQUENCE 顺序，把下一个该吃的项目标记为已吃。"""
    state = load_state()
    now = datetime.now().astimezone()
    _, ref_date = current_period(now)
    _, key, period = next_sequence_dose(state, ref_date)
    if key is None:
        return
    start, _ = period_window(ref_date, period)
    state[key]["count"] += 1
    state[key]["doses"].append((start + timedelta(minutes=1)).isoformat())
    # 只保留最近 90 天
    cutoff = (now - timedelta(days=90)).isoformat()
    state[key]["doses"] = [d for d in state[key]["doses"] if d > cutoff]
    save_state(state)


def backward_dose():
    """撤销 DOSE_SEQUENCE 午最后一个已吃的项目。"""
    state = load_state()
    now = datetime.now().astimezone()
    _, ref_date = current_period(now)
    for key, period in reversed(DOSE_SEQUENCE):
        doses = state.get(key, {}).get("doses", [])
        start, end = period_window(ref_date, period)
        in_period = []
        for i, dose in enumerate(doses):
            try:
                t = datetime.fromisoformat(dose)
            except Exception:
                continue
            if start <= t < end:
                in_period.append(i)
        if in_period:
            idx = in_period[-1]
            state[key]["doses"].pop(idx)
            state[key]["count"] = max(0, state[key]["count"] - 1)
            save_state(state)
            return


def period_status_line(key, now=None):
    if now is None:
        now = datetime.now().astimezone()
    cur_period, ref_date = current_period(now)
    med = MEDS[key]
    state = load_state()
    doses = state.get(key, {}).get("doses", [])
    parts = []
    for p in med["schedule"]:
        taken = is_taken_in_period(doses, ref_date, p)
        symbol = "✅" if taken else "⬜"
        label = f"{p}{symbol}"
        if p == cur_period:
            label = f"▸{label}"
        parts.append(label)
    return f"{med['name']} {' '.join(parts)}"


def build_summary(state=None, now=None):
    if state is None:
        state = load_state()
    if now is None:
        now = datetime.now().astimezone()
    cur_period, ref_date = current_period(now)
    lines = []
    for key, med in MEDS.items():
        count = state.get(key, {}).get("count", med["count"])
        remaining = remaining_slots(count, med["mod"])
        taken_periods = [
            p for p in med["schedule"]
            if is_taken_in_period(state.get(key, {}).get("doses", []), ref_date, p)
        ]
        status = "".join(taken_periods)
        label = f"{med['name'][:1]}{status}" if status else med["name"][:1]
        lines.append(f"{label} {count} 剩{remaining}格")
    return "\n".join(lines)


def copy_current():
    summary = build_summary()
    try:
        proc = subprocess.Popen(["pbcopy"], stdin=subprocess.PIPE, text=True)
        proc.communicate(summary)
    except Exception as e:
        print(f"复制失败：{e}")


# ---------------------------------------------------------------------------
# 主输出
# ---------------------------------------------------------------------------
def print_menu():
    state = load_state()
    now = datetime.now().astimezone()
    _, ref_date = current_period(now)

    # 菜单栏标题：根据最后一个已完成项，显示序列中下一个该吃的项目
    _, key, period = next_sequence_dose(state, ref_date)
    title = f"{MEDS[key]['name'][:1]}{period}" if key else "已记录"
    print(
        f"{title} | bash=\"{script_path()}\" param1=forward terminal=false "
        f"refresh=true dropdown=false tooltip=点击前进，右键后退"
    )
    print("---")

    path = script_path()
    for key, med in MEDS.items():
        count = state.get(key, {}).get("count", med["count"])
        remaining = remaining_slots(count, med["mod"])
        taken_periods = [
            p for p in med["schedule"]
            if is_taken_in_period(state.get(key, {}).get("doses", []), ref_date, p)
        ]
        status = " ".join(taken_periods) if taken_periods else "未吃"
        abbr = med["name"][:1]
        print(
            f"{abbr} {count} 剩{remaining}格 {status} | "
            f'bash="{path}" param1=increment param2={key} terminal=false refresh=true'
        )

    print("---")
    print(
        f"复制 | "
        f'bash="{path}" param1=copy terminal=false refresh=true'
    )
    print(
        f"后退 | "
        f'bash="{path}" param1=backward terminal=false refresh=true'
    )


def main():
    # SwiftBar 动作参数通常通过 sys.argv 传入
    args = sys.argv[1:]
    if not args:
        # 兼容通过环境变量 param1 传参的情况
        env_param = os.environ.get("param1") or os.environ.get("PARAM1")
        if env_param:
            args = [env_param, os.environ.get("param2") or os.environ.get("PARAM2", "")]

    if args:
        action = args[0]
        if action == "initialize":
            initialize()
        elif action == "increment" and len(args) >= 2 and args[1] in MEDS:
            increment_med(args[1])
        elif action == "copy":
            copy_current()
        elif action == "forward":
            forward_dose()
        elif action == "backward":
            backward_dose()
        # 动作执行后不需要输出菜单内容
        return

    print_menu()


def run():
    try:
        with lock(STATE_PATH.with_suffix(".lock")):
            main()
    except (StateUnavailable, OSError) as exc:
        print("记录未知 | color=#FF9500 refresh=true")
        print("---")
        print(f"{exc} | refresh=true")
        if MEDS and DOSE_SEQUENCE and not STATE_PATH.exists():
            print(f'确认从空记录开始 | bash="{script_path()}" param1=initialize terminal=false refresh=true')


if __name__ == "__main__":
    run()
