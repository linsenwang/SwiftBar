"""彩云天气的预报处理、降雨图和菜单。所有时间均以预报地点的时区为准。"""

import base64
import json
import math
import os
import random
import re
import struct
import subprocess
import sys
import tempfile
import textwrap
import time
import unicodedata
import urllib.parse
import urllib.request
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bar import cache_json, label, plugin_dir, read_json

BJT = timezone(timedelta(hours=8))
TIME_FORMAT = "%Y-%m-%d %H:%M"
RAIN_THRESHOLD = 0.1
RADAR_RAIN_THRESHOLD = 0.05
MINUTE_RAIN_MM = 0.08  # metric:v2 的分钟降水速率，单位 mm/h。
RAIN_TIME_COLOR = "#EBAF00"
LOG_APPARENT_ENABLED = False
LOG_INTERVAL_MINUTES = 30

# Argos 用的 emoji、SwiftBar 用的 SF Symbol、天气描述
UNKNOWN_SKY = ("🌡️", "thermometer.medium", "")
SKYCON_MAP = {
    "CLEAR_DAY": ("☀️", "sun.max.fill", "Clear"),
    "CLEAR_NIGHT": ("🌙", "moon.fill", "Clear"),
    "PARTLY_CLOUDY_DAY": ("⛅", "cloud.sun.fill", "Partly cloudy"),
    "PARTLY_CLOUDY_NIGHT": ("🌤️", "cloud.moon.fill", "Partly cloudy"),
    "CLOUDY": ("☁️", "cloud.fill", "Cloudy"),
    "LIGHT_RAIN": ("💧", "cloud.drizzle.fill", "Light rain"),
    "MODERATE_RAIN": ("💦", "cloud.rain.fill", "Moderate rain"),
    "HEAVY_RAIN": ("🌧️", "cloud.heavyrain.fill", "Heavy rain"),
    "STORM_RAIN": ("⛈️", "cloud.heavyrain.fill", "Torrential rain"),
    "LIGHT_SNOW": ("🌨️", "cloud.snow.fill", "Light snow"),
    "MODERATE_SNOW": ("🌨️", "cloud.snow.fill", "Moderate snow"),
    "HEAVY_SNOW": ("🌨️", "cloud.snow.fill", "Heavy snow"),
    "STORM_SNOW": ("❄️", "snowflake", "Snowstorm"),
    "WIND": ("💨", "wind", "Windy"),
    "FOG": ("🌫️", "cloud.fog.fill", "Fog"),
    "HAZE": ("😷", "sun.haze.fill", "Haze"),
    "RAIN": ("🌧️", "cloud.drizzle.fill", "Rain"),
}

# SwiftBar 的 sfcolor 依次指定浅色、深色外观下的图标颜色。
SF_COLORS = {
    "sun.max.fill": "#D97706,#FFD60A",
    "moon.fill": "#655ACD,#C5BBFF",
    "cloud.sun.fill": "#F5A000,#FFD34D",
    "cloud.moon.fill": "#8871DB,#C5BBFF",
    "cloud.fill": "#96A5B2,#DCE6EF",
    "cloud.drizzle.fill": "#007FAF,#64D2FF",
    "cloud.rain.fill": "#0071D9,#5AC8FA",
    "cloud.heavyrain.fill": "#175ACC,#649FFF",
    "cloud.snow.fill": "#007FAF,#ACECFF",
    "snowflake": "#007FAF,#ACECFF",
    "wind": "#008578,#66E0D2",
    "cloud.fog.fill": "#617589,#BCCDDD",
    "sun.haze.fill": "#A86526,#FFBF75",
    "thermometer.medium": "#C84E32,#FF8D76",
    "house.fill": "#168254,#63DA9D",
    "humidity.fill": "#007FAF,#64D2FF",
    "clock.fill": "#667580,#C7D1D9",
    "sunset.fill": "#CC5C14,#FF9955",
}


def _png_chunk(chunk_type, data):
    chunk = chunk_type + data
    crc = zlib.crc32(chunk) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk + struct.pack(">I", crc)


def _encode_png(rgba_pixels, width, height, ppi=72):
    """纯标准库 PNG 编码器（RGBA 8bit），支持通过 pHYs 块设置 PPI"""
    raw = bytearray()
    for y in range(height):
        raw += b"\x00"
        for x in range(width):
            raw.extend(rgba_pixels[y * width + x])
    compressed = zlib.compress(raw)
    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = _png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
    # pHYs 块：声明物理像素密度，macOS/SwiftBar 据此按实际尺寸渲染
    ppm = int(round(ppi / 0.0254))  # pixels per meter
    phys = _png_chunk(b"pHYs", struct.pack(">IIB", ppm, ppm, 1))
    idat = _png_chunk(b"IDAT", compressed)
    iend = _png_chunk(b"IEND", b"")
    return sig + ihdr + phys + idat + iend


def _rain_color(val):
    """根据降雨强度返回 (r, g, b, a)，暖色调：黄→橙→红，参考彩云官方配色"""
    if val < 0.05:
        # 接近无雨：浅黄绿，低透明度
        return (200, 230, 170, 140)
    elif val < 0.5:
        # 小雨：浅黄绿 → 黄色 → 浅橙
        t = (val - 0.05) / 0.45
        r = int(200 + (255 - 200) * t)
        g = int(230 + (190 - 230) * t)
        b = int(170 + (70 - 170) * t)
        return (r, g, b, 230)
    elif val < 2.5:
        # 中雨：浅橙 → 橙色
        t = (val - 0.5) / 2.0
        r = 255
        g = int(190 + (130 - 190) * t)
        b = int(70 + (30 - 70) * t)
        return (r, g, b, 230)
    elif val < 8.0:
        # 大雨：橙色 → 红色
        t = (val - 2.5) / 5.5
        r = int(255 + (230 - 255) * t)
        g = int(130 + (50 - 130) * t)
        b = int(30 + (40 - 30) * t)
        return (r, g, b, 230)
    elif val < 15.9:
        # 暴雨：红色 → 深红
        t = (val - 8.0) / 7.9
        r = int(230 + (180 - 230) * t)
        g = int(50 + (20 - 50) * t)
        b = int(40 + (20 - 40) * t)
        return (r, g, b, 230)
    else:
        # 大暴雨：深红
        return (160, 20, 20, 230)


def rain_renderer():
    """降雨图、菜单图标和多云标题共用本机缓存中的 Swift 绘图程序。"""
    source = Path(__file__).with_name("rain_chart.swift")
    cache = plugin_dir("cache")
    binary = cache / "rain_chart"
    if not binary.is_file() or binary.stat().st_mtime_ns < source.stat().st_mtime_ns:
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            target = Path(tmp) / "rain_chart"
            subprocess.run(
                ["/usr/bin/swiftc", "-parse-as-library", str(source), "-o", str(target)],
                capture_output=True, check=True, timeout=15,
            )
            target.replace(binary)
    return binary


def native_rain_chart(values, start):
    # 两条刻度位于纵轴的 1/4 和 3/4，保证一位小数能准确标注。
    ceiling = max(1, math.ceil(max(values) / 0.4)) * 0.4
    levels = [v for v in (0, 0.05, 0.5, 2.5, 8, 15.9) if v < ceiling] + [ceiling]
    payload = {
        "values": values,
        "startMinute": start.hour * 60 + start.minute,
        "ceiling": ceiling,
        "stops": [
            {"location": v / ceiling, "rgb": _rain_color(max(0.05, v))[:3]} for v in levels
        ],
    }
    result = subprocess.run(
        [str(rain_renderer())], input=json.dumps(payload).encode(), capture_output=True, check=True, timeout=4,
    )
    images = result.stdout.decode("ascii").strip()
    if not re.fullmatch(r"iVBOR[A-Za-z0-9+/=]+,iVBOR[A-Za-z0-9+/=]+", images):
        raise ValueError("Invalid rain chart")
    # SwiftBar 2.1.1 的下拉菜单在浅色外观下取第二张图，深色取第一张。
    if os.getenv("SWIFTBAR_VERSION") == "2.1.1":
        light, dark = images.split(",")
        return f"{dark},{light}"
    return images


def render_rain_chart(precip_2h, *, threshold=RADAR_RAIN_THRESHOLD, native_start=None):
    if not precip_2h or len(precip_2h) < 60 or max(precip_2h) < threshold:
        return None
    if native_start is not None and sys.platform == "darwin":
        try:
            return native_rain_chart([max(0, v) for v in precip_2h[:120]], native_start)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass  # 编译器或 Swift Charts 不可用时，回退到与 Argos 共用的 PNG。
    # 原始数据最多 120 个分钟级数据点，线性插值到 240 个点
    CHART_POINTS = 240
    CHART_HEIGHT = 60
    SCALE = 2  # 2x 渲染，配合 144 PPI 在 Retina 下更清晰且尺寸不变
    raw = precip_2h[:120]
    values = []
    for i in range(CHART_POINTS):
        f = i / (CHART_POINTS - 1.0) * (len(raw) - 1)
        i0 = int(f)
        i1 = min(i0 + 1, len(raw) - 1)
        t = f - i0
        values.append(raw[i0] * (1 - t) + raw[i1] * t)
    bar_w = 1 * SCALE
    gap = 0
    pad_left = 0
    pad_bottom = 2 * SCALE
    usable_h_offset = 8 * SCALE
    W = CHART_POINTS * SCALE
    H = CHART_HEIGHT * SCALE
    # 全透明背景
    pixels = [(0, 0, 0, 0)] * (W * H)
    height_threshold = 0.4
    max_val = max(max(values), height_threshold) if max(values) > 0 else height_threshold
    for i, val in enumerate(values):
        x0 = pad_left + i * (bar_w + gap)
        x1 = x0 + bar_w
        bar_h = max(2 * SCALE, int((val / max_val) * (H - usable_h_offset)))
        y0 = H - bar_h - pad_bottom
        y1 = H - pad_bottom
        color = _rain_color(val)
        for y in range(y0, y1):
            for x in range(x0, x1):
                if 0 <= x < W and 0 <= y < H:
                    pixels[y * W + x] = color

    # 固定阈值横线：0.1mm/h（小雨下限）和 0.3mm/h
    line_color = (160, 160, 160, 140)
    for threshold in (0.1, 0.3):
        if threshold <= max_val:
            ly = H - pad_bottom - int((threshold / max_val) * (H - usable_h_offset))
            if 0 <= ly < H:
                for x in range(W):
                    pixels[ly * W + x] = line_color

    png_data = _encode_png(pixels, W, H, ppi=72 * SCALE)
    return base64.b64encode(png_data).decode()


def forecast_sky(sky, amount, *, daily=False):
    """彩云默认公制预报用 mm/h 分级，日预报取平均值的两倍。"""
    if sky != "RAIN" or amount is None:
        return sky
    rate = amount * 2 if daily else amount
    if rate < 0.0606:
        return sky
    if rate < 0.8989:
        return "LIGHT_RAIN"
    if rate < 2.87:
        return "MODERATE_RAIN"
    if rate < 12.8638:
        return "HEAVY_RAIN"
    return "STORM_RAIN"


def sun_times(daily):
    times = {}
    for row in rows(daily, "astro"):
        date = row.get("date")
        sunrise = forecast_time(f"{date} {(row.get('sunrise') or {}).get('time')}")
        sunset = forecast_time(f"{date} {(row.get('sunset') or {}).get('time')}")
        if sunrise or sunset:
            times[(sunrise or sunset).date()] = (sunrise, sunset)
    return times


def daylight_sky(sky, when, times):
    """按当地时刻修正晴天和多云的昼夜图标，缺少日出日落数据时沿用原值。"""
    if sky not in ("CLEAR_DAY", "CLEAR_NIGHT", "PARTLY_CLOUDY_DAY", "PARTLY_CLOUDY_NIGHT"):
        return sky
    sunrise, sunset = times.get(when.date(), (None, None))
    if not sunrise or not sunset or sunrise >= sunset:
        return sky
    period = "DAY" if sunrise <= when < sunset else "NIGHT"
    return sky.rsplit("_", 1)[0] + "_" + period


def log_apparent_data(data, config):
    if not LOG_APPARENT_ENABLED:
        return
    archive = plugin_dir("data")
    path = archive / "caiyun_apparent_log.jsonl"
    result = data.get("result", {}) or {}
    rt = result.get("realtime", {}) or {}
    server_time = data.get("server_time", 0)
    if not rt or not server_time:
        return

    # 读日志尾部最后一条有效记录，判断是否需要跳过
    if os.path.exists(path):
        with open(path, "rb") as f:
            f.seek(0, 2)  # EOF
            size = f.tell()
            if size > 0:
                f.seek(max(0, size - 4096))
                tail = f.read().decode("utf-8", errors="ignore").strip().split("\n")
                last_rec = None
                for line in reversed(tail):
                    if not line.strip():
                        continue
                    try:
                        last_rec = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    break
                if last_rec:
                    if last_rec.get("server_time") == server_time:
                        return  # 同一份 API 数据，不重复记录
                    try:
                        last_dt = datetime.strptime(last_rec.get("ts", ""), "%Y-%m-%dT%H:%M:%S%z")
                        if datetime.now(BJT) - last_dt < timedelta(minutes=LOG_INTERVAL_MINUTES):
                            return  # 距上一条记录太近，跳过
                    except ValueError:
                        pass

    wind = rt.get("wind", {}) or {}
    temp = rt.get("temperature", 0)
    humidity = rt.get("humidity", 0)
    wind_speed = wind.get("speed", 0)
    record = {
        "ts": datetime.now(BJT).strftime("%Y-%m-%dT%H:%M:%S+08:00"),
        "server_time": server_time,
        "lng": config["lng"],
        "lat": config["lat"],
        # ---- 输入特征（回归自变量）----
        "temperature": temp,  # °C
        "humidity": humidity,  # 相对湿度 0-1
        "wind_speed": wind_speed,  # m/s
        "wind_direction": wind.get("direction", 0),  # °
        "cloudrate": rt.get("cloudrate"),  # 云量 0-1
        "dswrf": rt.get("dswrf"),  # 向下短波辐射 W/m²
        "pres": rt.get("pres"),  # 气压 Pa
        "visibility": rt.get("visibility"),  # 能见度 km
        "skycon": rt.get("skycon"),  # 天气现象
        "aqi": rt.get("aqi"),  # AQI
        "precip_local_intensity": ((rt.get("precipitation") or {}).get("local") or {}).get(
            "intensity"
        ),  # 本地降雨 mm/h
        # ---- 目标值 y ----
        "apparent_temperature": rt.get("apparent_temperature", temp),  # 官方体感温度 °C
        # ---- 基线：脚本当前启发式估算 ----
        "est_apparent_temperature": apparent_temperature(temp, humidity, wind_speed),
    }
    archive.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def configuration(argos=False):
    directory = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "swiftbar"
    path = directory / "caiyun.json"
    if argos and (directory / "caiyun-argos.json").is_file():
        path = directory / "caiyun-argos.json"
    values = read_json(path)
    for key in ("token", "lng", "lat"):
        values[key] = os.getenv("CAIYUN_" + key.upper(), values.get(key))
    if (
        not values["token"]
        or not -180 <= float(values["lng"]) <= 180
        or not -90 <= float(values["lat"]) <= 90
    ):
        raise ValueError("Invalid Caiyun configuration")
    return values


def fetch_weather(config):
    token = urllib.parse.quote(str(config["token"]), safe="")
    coords = f"{config['lng']},{config['lat']}"
    url = (
        f"https://api.caiyunapp.com/v2/{token}/{coords}/weather.jsonp"
        f"?lang=en_US&unit=metric:v2&hourlysteps=120&dailysteps=15&random={random.random()}"
    )
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/136.0.0.0 Safari/537.36",
            "Referer": "https://www.caiyunapp.com/h5/",
        },
    )
    with urllib.request.urlopen(req, timeout=12) as response:
        return json.load(response)


def number(value, default=None):
    return value if type(value) in (float, int) and math.isfinite(value) else default


def apparent_temperature(temp_c, humidity_frac, wind_speed_ms):
    """暖季保留原来的本地拟合。低温时只在有足够风速时估算风寒。"""
    t = number(temp_c)
    if t is None:
        return None
    speed = max(0, number(wind_speed_ms, 0))
    if t < 10:
        kmh = speed * 3.6
        if kmh < 4.8:
            return t
        return min(t, 13.12 + 0.6215 * t + (0.3965 * t - 11.37) * kmh**0.16)
    if number(humidity_frac) is None:
        return None
    e = min(1, max(0, humidity_frac)) * 6.105 * math.exp(17.27 * t / (237.7 + t))
    return 1.04 * t + 0.2 * e - 0.18 * speed - 2.7


def indoor_summary():
    try:
        result = subprocess.run(
            ["/usr/bin/ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", "rmsh", "python3 -"],
            input=Path(__file__).with_name("ha_indoor.py").read_bytes(),
            capture_output=True,
            check=True,
            timeout=5,
        )
        pairs = json.loads(result.stdout)
        if not pairs:
            return ["No indoor readings"]
        count = len(pairs)
        temp = sum(t for t, h in pairs) / count
        humidity = sum(h for t, h in pairs) / count / 100
        apparent = apparent_temperature(temp, humidity, 0)
        return [temperature_row("In", temp, apparent), aligned("Humidity", f"{humidity:.0%}")]
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, OverflowError):
        return ["Indoor data unavailable"]


def rows(section, name):
    return [row for row in section.get(name) or [] if isinstance(row, dict)]


def forecast_time(raw):
    try:
        return datetime.strptime(raw, TIME_FORMAT)
    except (ValueError, TypeError):
        return None


def is_rain(sky):
    return sky == "RAIN" or (sky in SKYCON_MAP and sky.endswith("_RAIN"))


def realtime_sky(rt, *, metric_v2=False):
    sky = rt.get("skycon")
    if sky != "RAIN":
        return sky
    # 实况与分钟预报使用同一强度分级。旧缓存的 metric 数据仍是雷达强度。
    # https://docs.caiyunapp.com/weather-api/v2/v2.2/tables/precip.html
    local = (rt.get("precipitation") or {}).get("local") or {}
    intensity = number(local.get("intensity"))
    minimum, moderate, heavy, storm = (
        (MINUTE_RAIN_MM, 3.44, 11.33, 51.30) if metric_v2 else (0.031, 0.25, 0.35, 0.48)
    )
    if local.get("status") != "ok" or intensity is None or intensity < minimum:
        return sky
    if intensity < moderate:
        return "LIGHT_RAIN"
    if intensity < heavy:
        return "MODERATE_RAIN"
    if intensity < storm:
        return "HEAVY_RAIN"
    return "STORM_RAIN"


def minute_rain_by_hour(rates, start, now):
    """仅汇总分钟预报完整覆盖的时段，返回累计量 (mm) 和平均速率 (mm/h)。"""
    result = {}
    begin = now.replace(second=0, microsecond=0)
    hour = begin.replace(minute=0)
    while True:
        end = hour + timedelta(hours=1)
        left = (begin - start) // timedelta(minutes=1)
        right = (end - start) // timedelta(minutes=1)
        if right > len(rates):
            break
        if left >= 0:
            window = rates[left:right]
            if None not in window:
                total = math.fsum(window)
                result[hour] = (total / 60, total / len(window))
        hour = begin = end
    return result


def first_rain(hourly, minute_values, now, minute_start, sky=None, *,
               threshold=RADAR_RAIN_THRESHOLD, covered_hours=()):
    if is_rain(sky):
        return now
    # A minute forecast is more specific than the overlapping whole-hour value.
    end = now + timedelta(hours=24)
    for i, val in enumerate(minute_values[:120]):
        when = minute_start + timedelta(minutes=i)
        if now.replace(second=0, microsecond=0) <= when < end and val >= threshold:
            return when
    current = now.replace(minute=0, second=0, microsecond=0)
    for row in rows(hourly, "precipitation"):
        when = forecast_time(row.get("datetime"))
        if when in covered_hours:
            continue
        if when and current <= when < end and number(row.get("value"), 0) >= RAIN_THRESHOLD:
            return max(when, now)
    return None


def rain_time_image(stamp):
    # SwiftBar 2.1.1 的局部文字不支持 RGB 色值，用透明 SVG 单独排版时间。
    # 图标后直接接温度时，右侧多留 5 pt，使图标两侧间距对称。
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="39" height="18">'
        '<text x="17" y="14" text-anchor="middle" font-family="Sarasa Mono SC, monospace" '
        f'font-size="13" fill="{RAIN_TIME_COLOR}">{stamp}</text></svg>'
    )
    return base64.b64encode(svg.encode()).decode("ascii")


SWIFTBAR_STYLE = "font='Sarasa Mono SC' size=13"
ARGOS_STYLE = "font='Noto Sans CJK SC' size=9"


PARTLY_CLOUDY = {"cloud.sun.fill", "cloud.moon.fill"}


def symbol_palette(symbol):
    # 调色板先画云，再画太阳或月亮。sfconfig 每层只接受一个颜色值。
    theme = 1 if os.getenv("OS_APPEARANCE", "").lower() == "dark" else 0
    layers = ("cloud.fill", symbol) if symbol in PARTLY_CLOUDY else (symbol,)
    return [SF_COLORS[name].split(",")[theme] for name in layers]


def symbol_image(symbol, *, point_size=None):
    config = {"renderingMode": "Palette", "colors": symbol_palette(symbol), "scale": "medium"}
    if point_size is not None:
        config["pointSize"] = point_size
    encoded = base64.b64encode(json.dumps(config).encode()).decode("ascii")
    return f"sfimage={symbol} sfconfig={encoded}"


def inset_main_menu(menu):
    """纯文字行对齐图标左缘，平衡主菜单右侧的展开箭头留白。"""
    lines = menu.splitlines()
    # 两个全角空格与 Swift 图标的 26 pt 左边距一致。
    text_indent = "\u2003\u2003"
    icons = {}
    for i, line in enumerate(lines[1:], 1):
        if line.startswith("--") or line.startswith(" |"):
            continue
        title, sep, params = line.partition(" | ")
        match = re.search(r" sfimage=([\w.]+) sfconfig=\S+", params)
        if match:
            icons[i] = match
        elif sep:
            # trim=false 也会保留分隔符前的空格，所以紧接文字输出竖线。
            if "font=" not in params:
                params = f"{SWIFTBAR_STYLE} {params}"
            lines[i] = f"{text_indent}{title}| {params} trim=false"
    if icons:
        palettes = {m[1]: symbol_palette(m[1]) for m in icons.values()}
        try:
            result = subprocess.run(
                [str(rain_renderer()), "--menu-icons"], input=json.dumps(palettes).encode(),
                capture_output=True, check=True, timeout=4,
            )
            images = json.loads(result.stdout)
            for i, match in icons.items():
                image = images[match[1]]
                if not re.fullmatch(r"iVBOR[A-Za-z0-9+/=]+", image):
                    return menu
                lines[i] = lines[i].replace(match[0], " image=" + image)
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            return menu
    return "\n".join(lines)


def cloudy_rain_image(stamp, symbol):
    result = subprocess.run(
        [str(rain_renderer()), "--title", stamp, RAIN_TIME_COLOR, symbol, *symbol_palette(symbol)],
        capture_output=True, check=True, timeout=4,
    )
    image = result.stdout.decode("ascii").strip()
    if not re.fullmatch(r"iVBOR[A-Za-z0-9+/=]+", image):
        raise ValueError("Invalid weather title image")
    return image


def swiftbar_icon(symbol, rain_stamp=None):
    if symbol == "cloud.fill" and not rain_stamp:
        try:
            return "", f"image={cloudy_rain_image('', symbol)}"
        except (OSError, ValueError, subprocess.SubprocessError):
            return "", symbol_image(symbol, point_size=14)
    if symbol in PARTLY_CLOUDY:
        if not rain_stamp:
            return "", symbol_image(symbol)
        try:
            return "", f"image={cloudy_rain_image(rain_stamp, symbol)}"
        except (OSError, ValueError, subprocess.SubprocessError):
            pass  # Swift 不可用时使用内嵌单色图标，仍将黄色时间放在最左边。
    # 扁平的云形在 14 pt 时宽约 16 pt，与相邻按钮对齐。
    size = 14 if symbol == "cloud.fill" else 13
    params = f"symbolize=true sfsize={size} sfcolor={SF_COLORS[symbol]}"
    if rain_stamp:
        params += f" image={rain_time_image(rain_stamp)}"
    return f":{symbol}:", params


def text_cells(text):
    # Sarasa Mono SC 的汉字占两格，数字、度数符号和英文字母各占一格。
    return sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in text)


def aligned(left, right, end=24, *, argos=False):
    gap = 1 if argos else max(1, end - text_cells(left) - text_cells(right))
    return left + " " * gap + right


def temperature_row(name, temp, apparent, unit="°", *, argos=False):
    # 体感标签比 Out 长两格，为两组读数分别预留 10 和 12 格。
    text = aligned(name, f"{temp:.1f}{unit}", 10, argos=argos)
    if apparent is not None:
        gap = " " if argos else "  "
        text += gap + aligned("Feels", f"{apparent:.1f}{unit}", 12, argos=argos)
    return text


def menu_line(text, argos, emoji="", symbol=""):
    style = ARGOS_STYLE if argos else SWIFTBAR_STYLE
    if symbol:
        if argos:
            text = f"{emoji} {text}"
        else:
            # NSMenuItem 单独放置图标，避免符号的不同宽度挤动文字列。
            style += " " + symbol_image(symbol)
    return f"{label(text)} | {style} refresh=true"


def indoor_lines(indoor, argos):
    if not indoor:
        return []
    return [menu_line(indoor[0], argos, "🏠", "house.fill")] + [
        menu_line(line, argos, symbol="" if argos else "humidity.fill") for line in indoor[1:]
    ]


def hourly_sections(hourly, times, now, argos, minute_rain):
    preview, by_date = [], {}
    preview_count = 0
    series = {
        name: {r.get("datetime"): r for r in rows(hourly, name)}
        for name in ("skycon", "precipitation", "wind", "humidity")
    }
    start = now.replace(minute=0, second=0, microsecond=0)
    for t in rows(hourly, "temperature"):
        raw = t.get("datetime")
        when = forecast_time(raw)
        value = number(t.get("value"))
        if not when or when < start or value is None:
            continue
        hour_format = "%H:00" if argos else "%H"
        stamp = "Now" if when == start else when.strftime("%H:%M" if when.minute else hour_format)
        if preview_count < 12:
            target = preview
            preview_count += 1
        else:
            target = by_date.setdefault(when.date(), [])
        hourly_rate = number(series["precipitation"].get(raw, {}).get("value"), 0)
        rain, rate = minute_rain.get(when, (hourly_rate, hourly_rate))
        sky = series["skycon"].get(raw, {}).get("value")
        sky = daylight_sky(sky, now if when == start else when, times)
        sky = forecast_sky(sky, rate)
        emoji, symbol, desc = SKYCON_MAP.get(sky, UNKNOWN_SKY)
        # 两位小时与两组温度之间各留六格，数值位数变化时固定小数点位置。
        text = aligned(stamp, f"{value:.1f}°", 13, argos=argos)
        if rain < RAIN_THRESHOLD and when < start + timedelta(days=1):
            apparent = apparent_temperature(
                value, series["humidity"].get(raw, {}).get("value"), series["wind"].get(raw, {}).get("speed")
            )
            if apparent is not None:
                text = aligned(text, f"{apparent:.1f}°", argos=argos)
        if argos and desc:
            text += " " + desc
        if rain >= RAIN_THRESHOLD:
            text = aligned(text, f"{rain:.1f}mm", argos=argos)
        line = menu_line(text, argos, emoji, symbol)
        if not argos and rain >= RAIN_THRESHOLD:
            begin = now if when == start and when in minute_rain else when
            end = when + timedelta(hours=1)
            line += f" tooltip='{begin:%H:%M}–{end:%H:%M} · Rainfall {rain:.1f} mm'"
        target.append(line)
        _, sunset = times.get(when.date(), (None, None))
        if sunset and when <= sunset < when + timedelta(hours=1) and sunset >= now:
            text = aligned("Sunset", f"{sunset:%H:%M}", argos=argos)
            target.append(menu_line(text, argos, "🌇", "sunset.fill"))
    return preview, by_date


def day_label(date, today, argos=False):
    offset = (date - today).days
    weekdays = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
    day = ("Today", "Tmrw")[offset] if offset in (0, 1) else weekdays[date.weekday()]
    return aligned(day, f"{date:%m-%d}", 12, argos=argos)


def partial_day_sky(hourly, date):
    """缺少整日预报时优先提示雨，否则选最接近中午的天气。"""
    noon = datetime(date.year, date.month, date.day, 12)
    closest, sky = timedelta(days=1), None
    amounts = {r.get("datetime"): number(r.get("value"), 0) for r in rows(hourly, "precipitation")}
    snow_hours = set()
    for row in rows(hourly, "skycon"):
        when = forecast_time(row.get("datetime"))
        condition = row.get("value")
        if not when or when.date() != date or condition not in SKYCON_MAP:
            continue
        if is_rain(condition):
            return forecast_sky(condition, amounts.get(row.get("datetime")))
        if condition.endswith("_SNOW"):
            snow_hours.add(when)
        distance = abs(when - noon)
        if distance < closest:
            closest, sky = distance, condition
    for raw, amount in amounts.items():
        if amount < RAIN_THRESHOLD:
            continue
        when = forecast_time(raw)
        if when and when.date() == date and when not in snow_hours:
            return forecast_sky("RAIN", amount)
    return sky


def daily_lines(daily, today, argos, hours_by_date, hourly):
    summaries = {}
    averages = {r.get("date"): number(r.get("avg")) for r in rows(daily, "precipitation")}
    sky = {
        r.get("date"): forecast_sky(r.get("value"), averages.get(r.get("date")), daily=True)
        for r in rows(daily, "skycon")
    }
    for row in rows(daily, "temperature"):
        raw = row.get("date")
        try:
            date = datetime.strptime(raw, "%Y-%m-%d").date()
        except (ValueError, TypeError):
            continue
        low, high = number(row.get("min")), number(row.get("max"))
        if date < today or low is None or high is None:
            continue
        emoji, symbol, desc = SKYCON_MAP.get(sky.get(raw), UNKNOWN_SKY)
        day = day_label(date, today, argos)
        if argos:
            text = f"{day} {low:.0f}°~{high:.0f}°" + (" " + desc if desc else "")
        else:
            text = aligned(day, f"{low:.0f}°", 18)
            text += f" ~ {high:>2.0f}°"
        summaries[date] = menu_line(text, argos, emoji, symbol)

    # 120 小时可能跨六个日期，末日未必有整日预报。
    for i, date in enumerate(sorted(summaries.keys() | hours_by_date.keys())):
        if i == 7:
            yield menu_line("More", argos)
        prefix = "--" if i >= 7 else ""
        summary = summaries.get(date)
        if not summary:
            condition = partial_day_sky(hourly, date) or sky.get(date.isoformat())
            emoji, symbol, _ = SKYCON_MAP.get(condition, UNKNOWN_SKY)
            summary = menu_line(day_label(date, today, argos), argos, emoji, symbol)
        yield (prefix + " " if prefix else "") + summary
        for line in hours_by_date.get(date, []):
            yield prefix + "-- " + line


def forecast_summary(raw, condition):
    """Keep longer English summaries within the width of the weather menu."""
    text = label(raw)
    if re.search(r"[\u3400-\u9fff]", text):
        # The service can return a localized keypoint even when en_US is requested.
        if "未来两小时不会下雨" in text and "放心出门" in text:
            return ["No rain for the next 2h", "Enjoy the outdoors"]
        return [condition] if condition else []
    text = text.replace("Over the next two hours, no rain is expected.", "No rain for the next 2h.")
    text = text.replace("Enjoy the outdoors without any weather concerns", "Enjoy the outdoors")
    sentences = re.split(r"(?<=[.!?])\s+", text)
    return [line for sentence in sentences for line in textwrap.wrap(sentence.rstrip("."), width=26)]


def render(data, now_ts, argos=False, cached=False, indoor=None):
    """Construct the whole menu before replacing a known-good cache."""
    if data.get("status") != "ok":
        raise ValueError("Weather unavailable")
    result = data.get("result") or {}
    rt = result.get("realtime") or {}
    temp = number(rt.get("temperature"))
    ts = number(data.get("server_time"))
    if temp is None or not ts or ts > now_ts + 600:
        raise ValueError("Invalid observation or timestamp")
    tz = timezone(timedelta(seconds=number(data.get("tzshift"), 28800)))
    now = datetime.fromtimestamp(now_ts, tz).replace(tzinfo=None)
    updated = datetime.fromtimestamp(ts, tz).replace(tzinfo=None)
    stale = cached or now_ts - ts > 30 * 60
    hourly, daily = result.get("hourly") or {}, result.get("daily") or {}
    minute = result.get("minutely") or {}
    raw = minute.get("precipitation_2h") if minute.get("status") == "ok" and not stale else None
    start = updated.replace(second=0, microsecond=0)
    skip = max(0, (now - start) // timedelta(minutes=1))
    start += timedelta(minutes=skip)
    # 缺测可在折线中按零绘制，但不能据此推算累计雨量。
    rates = [v if number(v, -1) >= 0 else None for v in raw[skip:120]] if isinstance(raw, list) else []
    values = [v or 0 for v in rates]
    times = sun_times(daily)
    metric_v2 = data.get("unit") == "metric:v2"
    minute_rain = minute_rain_by_hour(rates, start, now) if metric_v2 else {}
    threshold = MINUTE_RAIN_MM if metric_v2 else RADAR_RAIN_THRESHOLD
    sky = daylight_sky(realtime_sky(rt, metric_v2=metric_v2), updated if stale else now, times)
    rain = first_rain(
        hourly, values, now, start, sky, threshold=threshold, covered_hours=minute_rain
    ) if not stale else None
    rain_stamp = rain.strftime("%H:%M") if rain else None
    emoji, symbol, desc = SKYCON_MAP.get(sky, UNKNOWN_SKY)
    if argos:
        title, title_style = f"{emoji} {desc} {temp:.1f}°C", "size=10"
        if rain_stamp:
            title = f'<span foreground="{RAIN_TIME_COLOR}">{rain_stamp}</span> {title}'
    else:
        icon, params = swiftbar_icon(symbol, rain_stamp)
        title = f"{icon} {temp:.1f}".lstrip()
        # Sarasa Mono SC 在菜单栏中略偏高，仅将标题基线下移 1 pt。
        title_style = f"{SWIFTBAR_STYLE} valign=-1 {params}"
    if stale:
        title += " ·"
    lines = [title + " | refresh=true " + title_style]

    def section(items):
        if items:
            lines.append("---")
            lines.extend(items)

    stamp = updated.strftime("%m-%d %H:%M" if stale or updated.date() != now.date() else "%H:%M")
    status = "Cached" if cached else "Stale" if stale else "Updated"
    section([menu_line(aligned(status, stamp, argos=argos), argos, symbol="" if argos else "clock.fill")])
    if not stale and result.get("forecast_keypoint"):
        summary = forecast_summary(result["forecast_keypoint"], desc)
        section([menu_line(line, argos) for line in summary])
    unit = "°C" if argos and not indoor else "°"
    apparent = number(rt.get("apparent_temperature"))
    current = temperature_row("Out", temp, apparent, unit, argos=argos)
    details = [menu_line(current, argos, "🌡️", "thermometer.medium")]
    humidity = number(rt.get("humidity"))
    if humidity is not None:
        text = aligned("Humidity", f"{humidity:.0%}", argos=argos)
        details.append(menu_line(text, argos, symbol="" if argos else "humidity.fill"))
    section(details)
    section(indoor_lines(indoor, argos))
    chart_start = start if metric_v2 and not argos else None
    chart = None if stale else render_rain_chart(values, threshold=threshold, native_start=chart_start)
    if chart:
        line = f" | image={chart} refresh=true"
        if chart_start and None not in rates:
            end = start + timedelta(minutes=len(values))
            line += (f" tooltip='{start:%H:%M}–{end:%H:%M} · Rainfall {math.fsum(values) / 60:.1f} mm"
                     f" · Peak {max(values):.1f} mm/h'")
        lines.extend(["---", line])
    preview, hours_by_date = hourly_sections(hourly, times, now, argos, minute_rain)
    section(preview)
    section(list(daily_lines(daily, now.date(), argos, hours_by_date, hourly)))
    lines.extend(["---", "Refresh | refresh=true", "Caiyun Weather | href=https://www.caiyunapp.com/h5/"])
    return "\n".join(lines)


def main(argos=False, indoor=None):
    try:
        config = configuration(argos)
    except (TypeError, ValueError):
        print("Weather ? | refresh=true\n---\nCheck token, lng and lat in ~/.config/swiftbar/caiyun.json")
        for line in indoor_lines(indoor, argos):
            print(line)
        return
    cache = plugin_dir("cache") / "weather.json"
    location = [str(config["lng"]), str(config["lat"])]
    try:
        data = fetch_weather(config)
        menu = render(data, time.time(), argos, indoor=indoor)
    except (OSError, ValueError, KeyError, AttributeError, TypeError, OverflowError):
        saved = read_json(cache)
        try:
            if saved.get("location") != location:
                raise ValueError
            menu = render(saved["data"], time.time(), argos, cached=True, indoor=indoor)
        except (OSError, ValueError, KeyError, AttributeError, TypeError, OverflowError):
            menu = "Weather ? | refresh=true\n---\nWeather unavailable · Click to retry | refresh=true"
            for line in indoor_lines(indoor, argos):
                menu += f"\n{line}"
    else:
        cache_json(cache, {"data": data, "location": location})
        try:
            log_apparent_data(data, config)
        except (OSError, ValueError, TypeError):
            pass
    print(inset_main_menu(menu) if not argos and os.getenv("SWIFTBAR") else menu)
