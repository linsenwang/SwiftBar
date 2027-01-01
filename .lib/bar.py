"""Utilities shared by the SwiftBar and Argos entry points (Python 3.9+)."""

import base64
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import urllib.parse
from contextlib import contextmanager
from pathlib import Path


def plugin_dir(kind, script=None):
    """Match SwiftBar's per-file directories even when invoked outside SwiftBar."""
    if kind not in ("data", "cache"):
        raise ValueError(kind)
    supplied = os.environ.get(f"SWIFTBAR_PLUGIN_{kind.upper()}_PATH")
    if supplied:
        return Path(supplied)
    path = Path(script or sys.argv[0]).resolve()
    argos = path.parent.name == ".argos" or sys.platform != "darwin"
    if argos:
        base = (
            (os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
            if kind == "data"
            else (os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
        )
        return Path(base) / "argos" / path.name
    if path.parent.name in (".disabled", ".archive"):
        path = path.parent.parent / path.name
    base = "Application Support/SwiftBar/Plugins" if kind == "data" else "Caches/com.ameba.SwiftBar/Plugins"
    return Path.home() / "Library" / base / path.relative_to("/")


def read_json(path, default=None):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {} if default is None else default


def atomic_write(path, text, mode=0o600):
    """Never share a temp filename between simultaneous menu actions."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def write_json(path, data):
    atomic_write(path, json.dumps(data, ensure_ascii=False, allow_nan=False) + "\n")


def cache_json(path, data):
    try:
        write_json(path, data)
        return True
    except (OSError, ValueError):
        return False


@contextmanager
def lock(path, wait=True):
    """A kernel lock releases on exit, including crashes. Keep its inode stable."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with os.fdopen(os.open(path, os.O_CREAT | os.O_RDWR, 0o600), "a+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
        else:
            yield True


ORANGE = "#FF9500"
RED = "#FF3B30"


def button_icon(paths, color=None):
    """Keep the same menu bar footprint for template and full-color icons."""
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="18">'
        f'<g fill="{color or "black"}">{paths}</g></svg>'
    )
    attribute = "image" if color else "templateImage"
    return attribute + "=" + base64.b64encode(svg.encode()).decode("ascii")


def label(value):
    # SwiftBar separates at the first pipe, even if preceded by a backslash.
    return " ".join(str(value).replace("|", "｜").splitlines()).strip()


def quote(value):
    text = str(value)
    if any(char in text for char in "\r\n\0"):
        raise ValueError("参数包含换行或空字符")
    for delimiter in ("'", '"'):
        if delimiter not in text:
            return delimiter + text + delimiter
    raise ValueError("参数含两种引号，无法作为 SwiftBar 参数")


def refresh(name):
    subprocess.run(
        ["/usr/bin/open", "-g", "swiftbar://refreshplugin?name=" + urllib.parse.quote(name, safe="")],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=5,
    )


def progress_diff(used_fraction, elapsed_fraction):
    """Percentage points relative to a linear allocation."""
    return (used_fraction - min(1, max(0, elapsed_fraction))) * 100


def format_duration(seconds):
    seconds = int(seconds)
    if seconds <= 0:
        return "即将重置"
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    return (
        " ".join(f"{value}{unit}" for value, unit in ((days, "D"), (hours, "H"), (minutes, "M")) if value)
        or f"{seconds}S"
    )


def parse_toml(text):
    try:
        import tomllib
    except ImportError:
        try:
            import tomli as tomllib
        except ImportError:
            # The system Python on macOS can be 3.9 even with Homebrew installed.
            for exe in ("/opt/homebrew/bin/python3", "/usr/local/bin/python3"):
                if os.access(exe, os.X_OK):
                    result = subprocess.run(
                        [
                            exe,
                            "-I",
                            "-c",
                            "import sys,json,tomllib; json.dump(tomllib.loads(sys.stdin.read()),sys.stdout,default=str)",
                        ],
                        input=text,
                        capture_output=True,
                        text=True,
                        timeout=5,
                    )
                    if result.returncode == 0:
                        return json.loads(result.stdout)
            raise ValueError("请检查 TOML 格式并使用 Python 3.11+ 或安装 tomli") from None
    try:
        return tomllib.loads(text)
    except ValueError:
        raise ValueError("TOML 配置格式有误") from None
