#!/usr/bin/env python3
# <swiftbar.hideAbout>true</swiftbar.hideAbout>
# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>
# <swiftbar.hideLastUpdated>true</swiftbar.hideLastUpdated>
# <swiftbar.hideDisablePlugin>true</swiftbar.hideDisablePlugin>
# <swiftbar.hideSwiftBar>true</swiftbar.hideSwiftBar>
# <swiftbar.runInBash>false</swiftbar.runInBash>

"""切换 Kimi Code 的默认模型，每 20 分钟重新读取本地设置。"""

import argparse
import json
import re
import sys
from pathlib import Path

base = Path(__file__).resolve().parent
if base.name in (".disabled", ".archive", ".argos"):
    base = base.parent
sys.path.insert(0, str(base / ".lib"))
from bar import atomic_write, label, lock, parse_toml, quote

CONFIG_PATH = Path.home() / ".kimi-code/config.toml"


def read_config():
    data = parse_toml(CONFIG_PATH.read_text(encoding="utf-8"))
    models = {
        k: (v.get("display_name") or k, v.get("provider", ""))
        for k, v in data.get("models", {}).items()
        if isinstance(v, dict)
    }
    return data.get("default_model", ""), models


def set_default_model(model_key):
    path = CONFIG_PATH.resolve()
    with lock(path.with_suffix(".lock")):
        original = path.read_text(encoding="utf-8")
        config = parse_toml(original)
        if model_key not in config.get("models", {}):
            raise ValueError("找不到所选模型")
        if model_key == config.get("default_model"):
            return
        encoded = json.dumps(model_key, ensure_ascii=False)
        if "default_model" in config:
            pattern = re.compile(
                r"""^([ \t]*default_model[ \t]*=[ \t]*)(?:"(?:[^"\\]|\\.)*"|'[^']*')""", re.M
            )
            new, count = pattern.subn(lambda m: m[1] + encoded, original, count=1)
            if count != 1:
                raise ValueError("无法安全地替换 default_model")
        else:
            new = f"default_model = {encoded}\n" + original
        if parse_toml(new) != {**config, "default_model": model_key}:
            raise ValueError("配置校验失败，未写入")
        if path.read_text(encoding="utf-8") != original:
            raise ValueError("配置文件已更改，请重试")
        atomic_write(path.with_suffix(".toml.bak"), original)
        atomic_write(path, new)


def short_label(model_key: str) -> str:
    """为菜单栏生成极简短标签（≤6字符）。"""
    LABELS = {
        "kimi-code/kimi-for-coding": "K",
        "deepseek/deepseek-v4-flash": "V4F",
        "deepseek/deepseek-v4.1-flash": "V4.1",
        "deepseek/deepseek-v4-pro": "V4P",
        "dsv4": "ORV4F",
        "luna": "Luna",
        "opencode/deepseek-v4-flash-free": "Free",
    }
    if model_key in LABELS:
        return LABELS[model_key]
    # fallback: 取最后一段，截断至 6 字符
    short = model_key.rsplit("/", 1)[-1]
    return short[:6]


def print_menu(current: str, models_info: dict):
    script = quote(Path(__file__).resolve())
    title = label(short_label(current)) or "?"
    print(f"{title} | font='Sarasa Mono SC' size=13")
    print("---")
    # 按 provider 分组
    groups = {}
    for key, (disp_name, provider) in models_info.items():
        groups.setdefault(provider, []).append((key, disp_name))

    first_group = True
    for provider, items in groups.items():
        if not first_group:
            print("---")
        first_group = False
        for key, disp_name in items:
            if key == current:
                print(f"✓ {label(disp_name)} | font='Sarasa Mono SC' refresh=true")
            else:
                print(
                    f"{label(disp_name)} | font='Sarasa Mono SC' bash={quote(sys.executable)} "
                    f"param1={script} param2=--switch param3={quote(key)} "
                    f"terminal=false refresh=true"
                )

    print("---")
    print(f"编辑配置 | font='Sarasa Mono SC' href={CONFIG_PATH.as_uri()}")


def main():
    try:
        current, models_info = read_config()
    except FileNotFoundError:
        print("⚙? | font='Sarasa Mono SC' refresh=true")
        print("---")
        print(f"未找到 {CONFIG_PATH} | color=red")
        return
    except Exception as e:
        print("⚙? | font='Sarasa Mono SC' refresh=true")
        print("---")
        print(f"读取配置失败: {e} | color=red")
        return

    if not models_info:
        print("⚙? | font='Sarasa Mono SC' refresh=true")
        print("---")
        print("配置文件中未定义 [models.*] 节 | color=red")
        return

    print_menu(current, models_info)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--switch", type=str, help="切换到指定模型 key")
    args = parser.parse_args()

    if args.switch:
        try:
            set_default_model(args.switch)
        except Exception as e:
            print(f"切换失败: {e}", file=sys.stderr)
            sys.exit(1)
    else:
        main()
