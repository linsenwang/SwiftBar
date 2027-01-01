"""Offline regression tests. Every action uses mocks or a temporary home."""

import base64
import contextlib
import importlib.util
import io
import json
import os
import plistlib
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch, Mock, call

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".lib"))
import balances
import bar
import caiyun
import ha_indoor
import kimi


def load(name):
    spec = importlib.util.spec_from_file_location("test_plugin", ROOT / name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def output(fn, *args):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        fn(*args)
    return buf.getvalue()


class Isolated(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(
            os.environ,
            HOME=temp.name,
            SWIFTBAR_PLUGIN_CACHE_PATH=str(self.root / "cache"),
            SWIFTBAR_PLUGIN_DATA_PATH=str(self.root / "data"),
            XDG_CONFIG_HOME=str(self.root / ".config"),
        )
        env.start()
        self.addCleanup(env.stop)
        for key in ("CAIYUN_TOKEN", "CAIYUN_LAT", "CAIYUN_LNG"):
            os.environ.pop(key, None)
        http = patch("urllib.request.urlopen", side_effect=AssertionError("unexpected network"))
        http.start()
        self.addCleanup(http.stop)

    def test_imports(self):
        paths = [p for d in (".", ".disabled", ".archive", ".argos") for p in (ROOT / d).glob("*.py")]
        self.assertGreaterEqual(len(paths), 20)
        for path in paths:
            with self.subTest(path=path):
                load(path)

    def test_syntax_and_paths(self):
        for script in ("hearing.5m.sh", ".lib/raycast/toggle-background-sounds.sh"):
            subprocess.run(["/bin/zsh", "-n", str(ROOT / script)], check=True)
        self.assertEqual(bar.label("a | b\nc"), "a ｜ b c")
        self.assertEqual(bar.quote("a b"), "'a b'")
        self.assertEqual(bar.plugin_dir("cache"), self.root / "cache")
        with bar.lock(self.root / "run.lock"):
            with bar.lock(self.root / "run.lock", wait=False) as got_it:
                self.assertFalse(got_it)


class Weather(Isolated):
    def setUp(self):
        super().setUp()
        self.now = datetime(2026, 12, 16, 10, 15, tzinfo=caiyun.BJT)
        self.data = {
            "status": "ok",
            "server_time": self.now.timestamp(),
            "result": {
                "realtime": {"temperature": 5, "humidity": 0.65, "skycon": "CLEAR_DAY"},
                "hourly": {"temperature": [{"datetime": f"2026-12-16 {h}:00", "value": h} for h in (11, 12)]},
            },
        }

    def test_first_hour_and_no_wind(self):
        lines = caiyun.render(self.data, self.now.timestamp())
        self.assertIn("11      11.0°", lines)
        self.assertNotIn("---\n---", lines)
        self.assertEqual(caiyun.apparent_temperature(5, 0.65, 0), 5)
        self.assertLess(caiyun.apparent_temperature(5, 0.65, 4), 5)

    def test_equal_weather_gaps(self):
        result = self.data["result"]
        result["hourly"]["precipitation"] = [{"datetime": "2026-12-16 11:00", "value": 1}]
        result["daily"] = {"temperature": [{"date": "2026-12-16", "min": 12, "max": 22}]}
        rows = [line.split(" |")[0] for line in caiyun.render(self.data, self.now.timestamp()).splitlines()]
        self.assertIn("11      11.0°      1.0mm", rows)
        self.assertIn("Today  12-16   12° ~ 22°", rows)
        self.assertEqual(caiyun.temperature_row("Out", 20.9, 21.6), "Out  20.9°  Feels  21.6°")

    def test_left_aligned_weather_summary(self):
        summary = "Over the next two hours, no rain is expected. Enjoy the outdoors without any weather concerns"
        expected = ["No rain for the next 2h", "Enjoy the outdoors"]
        self.data["result"]["forecast_keypoint"] = summary
        menu = caiyun.render(self.data, self.now.timestamp())
        rows = menu.split("\n---\n")[2].splitlines()
        self.assertEqual([row.split(" |")[0] for row in rows], expected)
        inset = caiyun.inset_main_menu("Title\n" + "\n".join(rows))
        self.assertEqual([row.split("|")[0] for row in inset.splitlines()[1:]],
                         ["\u2003\u2003" + part for part in expected])

    def test_english_forecast_and_fallback(self):
        summary = "Light rain starting in 30 minutes and easing by early afternoon."
        wrapped = caiyun.forecast_summary(summary, "Cloudy")
        self.assertEqual(" ".join(wrapped), summary[:-1])
        self.assertTrue(all(len(line) <= 26 for line in wrapped))
        self.data["result"]["forecast_keypoint"] = "未来两小时不会下雨，放心出门"
        for argos in (False, True):
            menu = caiyun.render(self.data, self.now.timestamp(), argos=argos)
            self.assertNotRegex(menu, r"[一-龥]")
            self.assertIn("No rain for the next 2h", menu)
            self.assertIn("Caiyun Weather | href=", menu)
        self.assertEqual(caiyun.forecast_summary("多云", "Partly cloudy"), ["Partly cloudy"])

    def test_weather_inset_only_on_main_rows(self):
        icon = caiyun.menu_line("14      21.5°      22.1°", False, symbol="cloud.sun.fill")
        rows = [
            "20 | sfimage=cloud.sun.fill sfconfig=abc", "---", icon + " tooltip='Rain'",
            "-- " + icon, " | image=chart refresh=true", "Refresh | refresh=true",
        ]
        menu = "\n".join(rows)
        with patch.object(caiyun, "rain_renderer", return_value="renderer"), patch.object(
            subprocess, "run", return_value=Mock(stdout=b'{"cloud.sun.fill":"iVBORtest"}')
        ) as draw:
            result = caiyun.inset_main_menu(menu).splitlines()
            self.assertEqual(result[:2], rows[:2])
            self.assertEqual(result[3:5], rows[3:5])
            self.assertIn(" image=iVBORtest refresh=true tooltip='Rain'", result[2])
            self.assertNotIn("sfimage=", result[2])
            self.assertEqual(result[-1], f"\u2003\u2003Refresh| {caiyun.SWIFTBAR_STYLE} refresh=true trim=false")
            draw.side_effect = OSError()
            self.assertEqual(caiyun.inset_main_menu(menu), menu)

    def test_swiftbar_weather_columns(self):
        def cells(text):
            return sum(2 if "\u4e00" <= c <= "\u9fff" else 1 for c in text)

        result = self.data["result"]
        result["realtime"].update(temperature=-11.7, apparent_temperature=-15.1)
        stamps = ["2026-12-16 " + hour for hour in ("10:00", "11:00", "12:30")]
        result["hourly"] = {
            "temperature": [{"datetime": t, "value": v} for t, v in zip(stamps, (-1.0, 9.9, 11.2))],
            "skycon": [{"datetime": t, "value": sky} for t, sky in zip(stamps, ("CLEAR_DAY", "PARTLY_CLOUDY_DAY", "RAIN"))],
            "precipitation": [{"datetime": stamps[-1], "value": 10.2}],
        }
        result["daily"] = {"temperature": [{"date": "2026-12-16", "min": -11, "max": 8}]}
        menu = caiyun.render(self.data, self.now.timestamp())
        rows = [line.split(" |")[0] for line in menu.splitlines()[1:] if "sfimage=" in line]
        self.assertEqual(len(rows), 7)
        for row in rows:
            self.assertEqual(cells(row), 24, row)
        self.assertEqual(cells(rows[1].split("°")[0]) + 1, 10)
        for row in rows[3:6]:
            self.assertEqual(cells(row.split("°")[0]) + 1, 13, row)
        self.assertTrue(rows[5].endswith("10.2mm"))
        self.assertEqual(cells(rows[-1].split("°")[0]) + 1, 18)

    def test_hourly_submenus_by_date(self):
        result = self.data["result"]
        result["hourly"]["temperature"] = [
            {"datetime": (self.now + timedelta(hours=i)).strftime("%Y-%m-%d %H:00"), "value": i}
            for i in range(39)
        ]
        result["daily"] = {
            "temperature": [{"date": f"2026-12-{d}", "min": 1, "max": 8} for d in (16, 17)],
            "astro": [{"date": f"2026-12-{d}", "sunset": {"time": "17:35"}} for d in (16, 17)],
        }
        for argos in (False, True):
            with self.subTest(argos=argos):
                menu = caiyun.render(self.data, self.now.timestamp(), argos=argos)
                self.assertNotIn("逐小时预报", menu)
                sections = menu.split("\n---\n")
                preview = sections[-3].splitlines()
                self.assertEqual(len(preview), 13)  # 12 小时，另有一行日落
                suffix = ":00" if argos else "     "
                self.assertIn(f"21{suffix} 11.0°", preview[-1])
                days = sections[-2].splitlines()
                self.assertIn("Today 12-16" if argos else "Today  12-16", days[0])
                self.assertIn(f"22{suffix} 12.0°", days[1])
                self.assertIn(f"23{suffix} 13.0°", days[2])
                self.assertIn("Tmrw 12-17" if argos else "Tmrw   12-17", days[3])
                self.assertIn(f"00{suffix} 14.0°", days[4])
                self.assertIn("Sunset 17:35" if argos else "Sunset             17:35", days[22])
                self.assertIn("Fri 12-18" if argos else "Fri    12-18", days[-2])
                self.assertIn(f"00{suffix} 38.0°", days[-1])
                children = [row for row in days if row.startswith("-- ")]
                self.assertEqual(len(children), 28)
                self.assertNotIn("12-", "".join(children))

    def test_more_daily_forecasts(self):
        with patch("urllib.request.urlopen") as http:
            http.return_value.__enter__.return_value.read.return_value = b'{"status":"ok"}'
            caiyun.fetch_weather(dict(token="localtest", lng=10, lat=20))
            request = http.call_args.args[0]
            self.assertIn("lang=en_US", request.full_url)
            self.assertIn("unit=metric:v2", request.full_url)
            self.assertIn("hourlysteps=120", request.full_url)
            self.assertIn("dailysteps=15", request.full_url)

        for count in (7, 8, 15):
            with self.subTest(count=count):
                self.data["result"]["daily"] = {"temperature": [
                    {"date": (self.now.date() + timedelta(days=i)).isoformat(), "min": 2, "max": 7}
                    for i in range(count)
                ]}
                menu = caiyun.render(self.data, self.now.timestamp())
                days = menu.split("\n---\n")[-2].splitlines()
                self.assertEqual(len(days), count + int(count > 7))
                self.assertTrue(all(not line.startswith("--") for line in days[:7]))
                if count == 7:
                    self.assertNotIn("More", menu)
                else:
                    self.assertEqual(days[7].split(" |")[0], "More")
                    self.assertIn("12-23    2° ~  7°", days[8])
                    self.assertTrue(all(line.startswith("-- ") for line in days[8:]))

    def test_partial_day_icon_uses_nearest_hour_to_noon(self):
        hourly = self.data["result"]["hourly"]
        hourly["temperature"] = [
            {"datetime": (self.now + timedelta(hours=i)).strftime("%Y-%m-%d %H:00"), "value": i}
            for i in range(28)
        ]
        hourly["skycon"] = [
            {"datetime": "2026-12-16 12:00", "value": "CLOUDY"},
            {"datetime": "2026-12-17 00:00", "value": "CLEAR_NIGHT"},
            {"datetime": "2026-12-17 11:00", "value": "CLEAR_DAY"},
            {"datetime": "2026-12-17 12:00", "value": None},
        ]
        menu = caiyun.render(self.data, self.now.timestamp())
        self.assertRegex(menu, r"Tmrw   12-17 \| .*sfimage=sun.max.fill ")
        self.assertRegex(menu, r"-- 00      14.0° \| .*sfimage=moon.fill ")
        self.assertNotIn("00:00", menu)

    def test_partial_day_rain_priority(self):
        date = self.now.date()
        for condition, amount, expected in [
            ("LIGHT_RAIN", 0, "LIGHT_RAIN"),
            ("RAIN", 0, "RAIN"),
            ("RAIN", 0.08, "LIGHT_RAIN"),
            ("HEAVY_RAIN", 0.08, "HEAVY_RAIN"),
            ("CLOUDY", 0.1, "LIGHT_RAIN"),
            ("CLOUDY", 0.09, "CLEAR_DAY"),
            ("LIGHT_SNOW", 1, "CLEAR_DAY"),
        ]:
            with self.subTest(condition=condition, amount=amount):
                hourly = {
                    "skycon": [
                        {"datetime": "2026-12-16 12:00", "value": "CLEAR_DAY"},
                        {"datetime": "2026-12-16 22:00", "value": condition},
                        {"datetime": "2026-12-17 00:00", "value": "HEAVY_RAIN"},
                    ],
                    "precipitation": [
                        {"datetime": "2026-12-16 22:00", "value": amount},
                        {"datetime": "2026-12-17 00:00", "value": 10},
                    ],
                }
                self.assertEqual(caiyun.partial_day_sky(hourly, date), expected)

    def test_preview_crosses_midnight(self):
        now = self.now.replace(hour=22)
        self.data["server_time"] = now.timestamp()
        self.data["result"]["hourly"]["temperature"] = [
            {"datetime": (now + timedelta(hours=i)).strftime("%Y-%m-%d %H:00"), "value": i}
            for i in range(14)
        ]
        menu = caiyun.render(self.data, now.timestamp())
        preview, days = menu.split("\n---\n")[-3:-1]
        self.assertIn("00       2.0°", preview)
        self.assertNotIn("Tmrw", preview)
        self.assertNotIn("12-17", preview)
        self.assertIn("Tmrw   12-17", days)
        self.assertIn("10      12.0°", days)
        self.assertNotIn("09      11.0°", days)

    def test_indoor_mean_before_apparent(self):
        with patch.object(subprocess, "run", return_value=Mock(stdout=b"[[18,40],[22,60],[26,80]]")):
            indoor = caiyun.indoor_summary()
        menu = caiyun.render(self.data, self.now.timestamp(), cached=True, indoor=indoor)
        lines = [line.split(" |")[0] for line in menu.splitlines()]
        start = lines.index("Out   5.0°")
        self.assertEqual(lines[start + 1:start + 5], [
            "Humidity             65%", "---", "In   22.0°  Feels  23.3°", "Humidity             60%",
        ])
        self.assertIn("Cached", menu)

    def test_indoor_unavailable(self):
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("ssh", 5)):
            indoor = caiyun.indoor_summary()
        menu = caiyun.render(self.data, self.now.timestamp(), indoor=indoor)
        self.assertIn("Indoor data unavailable", menu)
        self.assertIn("11      11.0°", menu)
        with patch.object(subprocess, "run", return_value=Mock(stdout=b"[]")):
            menu = caiyun.render(self.data, self.now.timestamp(), indoor=caiyun.indoor_summary())
            self.assertRegex(menu, r"No indoor readings .*sfimage=house.fill ")

    def test_indoor_device_pairs(self):
        entities = []
        db = sqlite3.connect(self.root / "home-assistant_v2.db")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE states_meta(metadata_id INTEGER PRIMARY KEY, entity_id TEXT);
            CREATE TABLE states(metadata_id INTEGER, state TEXT, last_updated_ts REAL, attributes_id INTEGER);
            CREATE TABLE state_attributes(attributes_id INTEGER PRIMARY KEY, shared_attrs TEXT);
            INSERT INTO state_attributes VALUES (1, '{"unit_of_measurement":"°C"}'), (2, '{"unit_of_measurement":"%"}');
        """)
        now = time.time()
        devices = []
        for device, model, area, temp, humidity in [
            ("a", "xiaomi.sensor_ht.new3pr", "study", 18, 40),
            ("b", "xiaomi.sensor_ht.mini", "study", 22, 60),
            ("c", "zhimi.airp.mp4", "study", 26, 80),
            ("other", "unrelated.sensor", "study", 28, 70),
            ("bedroom", "xiaomi.sensor_ht.mini", "bedroom", 25, 65),
            ("partial", "xiaomi.sensor_ht.new3pr", "study", 30, None),
        ]:
            devices.append(dict(id=device, model=model, area_id=area))
            for unit, (kind, value) in enumerate([("temperature", temp), ("humidity", humidity)], 1):
                if value is None:
                    continue
                name = f"sensor.{device}_{kind}"
                entities.append(dict(entity_id=name, device_id=device, original_device_class=kind))
                db.execute("INSERT INTO states_meta VALUES (?, ?)", (len(entities), name))
                db.execute("INSERT INTO states VALUES (?, ?, ?, ?)", (len(entities), value, now, unit))
        bar.write_json(self.root / ".storage/core.entity_registry", {"data": {"entities": entities}})
        bar.write_json(self.root / ".storage/core.device_registry", {"data": {"devices": devices}})
        db.commit()
        self.assertEqual(ha_indoor.readings(self.root), [(18, 40), (22, 60), (26, 80)])
        db.execute("INSERT INTO states VALUES (2, 'unavailable', ?, NULL)", (now + 1,))
        db.execute("UPDATE states SET last_updated_ts = ? WHERE metadata_id = 3", (now - 86400,))
        db.commit()
        self.assertEqual(ha_indoor.readings(self.root), [(26, 80)])

    def test_weather_title_symbols(self):
        for sky, expected in [
            ("LIGHT_RAIN", ":cloud.drizzle.fill:"),
            (None, ":thermometer.medium:"),
        ]:
            with self.subTest(sky=sky):
                self.data["result"]["realtime"]["skycon"] = sky
                menu = caiyun.render(self.data, self.now.timestamp(), cached=True)
                header = menu.splitlines()[0]
                self.assertTrue(header.startswith(f"{expected} 5.0 · |"))
                self.assertIn("symbolize=true", header)

    def test_cloud_title_spacing(self):
        self.data["result"]["realtime"]["skycon"] = "CLOUDY"
        with patch.object(caiyun, "cloudy_rain_image", return_value="png") as draw:
            header = caiyun.render(self.data, self.now.timestamp()).splitlines()[0]
            draw.assert_called_once_with("", "cloud.fill")
            self.assertIn(" valign=-1 image=png", header)
        with patch.object(caiyun, "rain_renderer", side_effect=OSError):
            header = caiyun.render(self.data, self.now.timestamp()).splitlines()[0]
        self.assertTrue(header.startswith("5.0 |"))
        self.assertIn("sfimage=cloud.fill ", header)
        config = json.loads(base64.b64decode(header.split("sfconfig=")[1].split()[0]))
        self.assertEqual(config["pointSize"], 14)
        self.assertEqual(config["colors"], caiyun.symbol_palette("cloud.fill"))

    @patch.object(caiyun, "cloudy_rain_image", return_value="png")
    def test_weather_alignment_only_on_swiftbar_title(self, draw):
        for sky in ("CLOUDY", "PARTLY_CLOUDY_DAY"):
            with self.subTest(sky=sky):
                self.data["result"]["realtime"]["skycon"] = sky
                header, body = caiyun.render(self.data, self.now.timestamp()).split("\n", 1)
                self.assertIn(" valign=-1 ", header)
                self.assertNotIn("valign=", body)
                self.assertNotIn("valign=", caiyun.render(self.data, self.now.timestamp(), argos=True))

    def test_partly_cloudy_palette(self):
        for theme, cloud, sun, moon in [
            ("Light", "#96A5B2", "#F5A000", "#8871DB"),
            ("Dark", "#DCE6EF", "#FFD34D", "#C5BBFF"),
        ]:
            for period, symbol, color in [("DAY", "cloud.sun.fill", sun), ("NIGHT", "cloud.moon.fill", moon)]:
                with self.subTest(theme=theme, period=period), patch.dict(os.environ, OS_APPEARANCE=theme):
                    self.data["result"]["realtime"]["skycon"] = "PARTLY_CLOUDY_" + period
                    header = caiyun.render(self.data, self.now.timestamp(), cached=True).splitlines()[0]
                    self.assertTrue(header.startswith("5.0 · |"))
                    self.assertIn(f"sfimage={symbol} ", header)
                    config = json.loads(base64.b64decode(header.split("sfconfig=")[1].split()[0]))
                    self.assertEqual(config["renderingMode"], "Palette")
                    self.assertEqual(config["colors"], [cloud, color])

    def test_partly_cloudy_rain_time(self):
        self.data["result"]["hourly"]["precipitation"] = [{"datetime": "2026-12-16 11:00", "value": 1}]
        for period, symbol in [("DAY", "cloud.sun.fill"), ("NIGHT", "cloud.moon.fill")]:
            with self.subTest(period=period), patch.object(caiyun, "cloudy_rain_image", return_value="png") as draw:
                self.data["result"]["realtime"]["skycon"] = "PARTLY_CLOUDY_" + period
                header = caiyun.render(self.data, self.now.timestamp()).splitlines()[0]
                draw.assert_called_once_with("11:00", symbol)
                self.assertTrue(header.startswith("5.0 |"))
                self.assertIn(" valign=-1 image=png", header)
                self.assertNotIn("sfimage=", header)
                self.assertNotIn("ansi=", header)

    def test_cloudy_rain_time_fallback(self):
        self.data["result"]["realtime"]["skycon"] = "PARTLY_CLOUDY_DAY"
        self.data["result"]["minutely"] = {"status": "ok", "precipitation_2h": [0] * 15 + [1] * 105}
        with patch.object(caiyun, "rain_renderer", side_effect=OSError):
            header = caiyun.render(self.data, self.now.timestamp()).splitlines()[0]
        self.assertTrue(header.startswith(":cloud.sun.fill: 5.0 |"))
        self.assertNotIn("sfimage=", header)
        svg = base64.b64decode(header.split(" image=")[1]).decode()
        self.assertIn('fill="#EBAF00">10:30</text>', svg)

    def test_hourly_icon_uses_local_sunset(self):
        result = self.data["result"]
        result["daily"] = {"astro": [
            {"date": "2026-12-16", "sunrise": {"time": "06:48"}, "sunset": {"time": "17:26"}},
        ]}
        result["hourly"] = {
            "temperature": [{"datetime": "2026-12-16 17:00", "value": 16.3}],
            "skycon": [{"datetime": "2026-12-16 17:00", "value": "PARTLY_CLOUDY_NIGHT"}],
        }
        result["realtime"]["skycon"] = "CLEAR_NIGHT"
        for hour, minute, expected in [(16, 50, "sun"), (17, 25, "sun"), (17, 26, "moon"), (17, 30, "moon")]:
            with self.subTest(hour=hour, minute=minute):
                now = self.now.replace(hour=hour, minute=minute)
                self.data["server_time"] = now.timestamp()
                header, body = caiyun.render(self.data, now.timestamp()).split("\n", 1)
                self.assertIn(f"sfimage=cloud.{expected}.fill", body)
                self.assertIn(":sun.max.fill:" if expected == "sun" else ":moon.fill:", header)
                self.assertEqual("Sunset             17:26" in body, (hour, minute) <= (17, 26))

    def test_sunrise_boundary_and_missing_data(self):
        times = caiyun.sun_times({"astro": [
            {"date": "2026-12-16", "sunrise": {"time": "06:48"}, "sunset": {"time": "17:26"}},
        ]})
        sunrise = self.now.replace(hour=6, minute=48, tzinfo=None)
        self.assertEqual(caiyun.daylight_sky("CLEAR_DAY", sunrise - timedelta(minutes=1), times), "CLEAR_NIGHT")
        self.assertEqual(caiyun.daylight_sky("CLEAR_NIGHT", sunrise, times), "CLEAR_DAY")
        self.assertEqual(caiyun.daylight_sky("CLEAR_NIGHT", sunrise, {}), "CLEAR_NIGHT")
        self.assertEqual(caiyun.daylight_sky("LIGHT_RAIN", sunrise, times), "LIGHT_RAIN")

    def test_forecast_rain_levels(self):
        for amount, expected in [
            (None, "RAIN"), (0.0606, "LIGHT_RAIN"), (0.08, "LIGHT_RAIN"),
            (0.8989, "MODERATE_RAIN"), (2.87, "HEAVY_RAIN"), (12.8638, "STORM_RAIN"),
        ]:
            with self.subTest(amount=amount):
                self.assertEqual(caiyun.forecast_sky("RAIN", amount), expected)
        self.assertEqual(caiyun.forecast_sky("RAIN", 0.5, daily=True), "MODERATE_RAIN")
        self.assertEqual(caiyun.forecast_sky("MODERATE_RAIN", 0.08), "MODERATE_RAIN")
        self.assertNotEqual(caiyun.SKYCON_MAP["RAIN"][1], caiyun.SKYCON_MAP["MODERATE_RAIN"][1])

    def test_light_rain_in_hourly_daily_and_more(self):
        result = self.data["result"]
        stamps = [(self.now + timedelta(hours=i)).strftime("%Y-%m-%d %H:00") for i in range(13)]
        result["hourly"] = {
            "temperature": [{"datetime": stamp, "value": 16} for stamp in stamps],
            "skycon": [{"datetime": stamp, "value": "RAIN"} for stamp in stamps],
            "precipitation": [{"datetime": stamp, "value": 0.08} for stamp in stamps],
        }
        dates = [(self.now.date() + timedelta(days=i)).isoformat() for i in range(8)]
        result["daily"] = {
            "temperature": [{"date": d, "min": 12, "max": 18} for d in dates],
            "skycon": [{"date": d, "value": "RAIN"} for d in dates],
            "precipitation": [{"date": d, "avg": 0.0677} for d in dates],
        }
        menu = caiyun.render(self.data, self.now.timestamp())
        for prefix in ("Now ", "-- 22 ", "Today  12-16 ", "-- Wed    12-23 "):
            line = next(row for row in menu.splitlines() if row.startswith(prefix))
            self.assertIn("sfimage=cloud.drizzle.fill ", line)
        self.assertNotIn("sfimage=cloud.rain.fill ", menu)

    def test_forecast_symbols(self):
        result = self.data["result"]
        result["hourly"]["skycon"] = [{"datetime": "2026-12-16 11:00", "value": "PARTLY_CLOUDY_DAY"}]
        result["daily"] = {
            "astro": [{"date": "2026-12-16", "sunset": {"time": "11:35"}}],
            "temperature": [{"date": "2026-12-16", "min": 1, "max": 8}],
            "skycon": [{"date": "2026-12-16", "value": "MODERATE_RAIN"}],
        }
        menu = caiyun.render(self.data, self.now.timestamp())
        argos = caiyun.render(self.data, self.now.timestamp(), argos=True)
        cloudy = next(row for row in menu.splitlines() if row.startswith("11      11.0° |"))
        self.assertIn("Today  12-16    1° ~  8° |", menu)
        self.assertIn("sfimage=cloud.sun.fill sfconfig=", cloudy)
        self.assertIn("⛅ 11:00", argos)
        for symbol, emoji, text in [
            ("sunset.fill", "🌇", "Sunset 11:35"),
            ("cloud.rain.fill", "💦", "Today 12-16"),
        ]:
            line = next(row for row in menu.splitlines() if f"sfimage={symbol} " in row)
            self.assertTrue(" ".join(line.split()).startswith(text))
            config = json.loads(base64.b64decode(line.split("sfconfig=")[1].split()[0]))
            self.assertIn(config["colors"][0], caiyun.SF_COLORS[symbol].split(","))
            self.assertIn(f"{emoji} {text}", argos)
        self.assertNotIn("sfcolor=", argos)

    @patch.object(caiyun, "rain_renderer", side_effect=OSError)
    def test_weather_symbol_colors(self, renderer):
        for sky in [*caiyun.SKYCON_MAP, None]:
            with self.subTest(sky=sky):
                self.data["result"]["realtime"]["skycon"] = sky
                header = caiyun.render(self.data, self.now.timestamp()).splitlines()[0]
                self.assertNotRegex(header.split(" |")[0], r"[一-龥]")
                if sky in ("CLOUDY", "PARTLY_CLOUDY_DAY", "PARTLY_CLOUDY_NIGHT"):
                    self.assertIn(" sfconfig=", header)
                else:
                    self.assertRegex(header, r" sfcolor=#[0-9A-F]{6},#[0-9A-F]{6}( |$)")
                self.assertNotIn(" color=", header)

    def assert_rain_title(self, menu, stamp):
        header = menu.splitlines()[0]
        self.assertTrue(header.startswith(":sun.max.fill: 5.0 |"))
        self.assertIn("sfcolor=#D97706,#FFD60A", header)
        svg = base64.b64decode(header.split(" image=")[1]).decode()
        self.assertIn('y="14" text-anchor="middle"', svg)
        self.assertIn(f'fill="#EBAF00">{stamp}</text>', svg)

    def test_cloudy_rain_time_spacing(self):
        self.data["result"]["realtime"]["skycon"] = "CLOUDY"
        self.data["result"]["minutely"] = {"status": "ok", "precipitation_2h": [1] * 120}
        header = caiyun.render(self.data, self.now.timestamp()).splitlines()[0]
        svg = base64.b64decode(header.split(" image=")[1]).decode()
        self.assertIn('width="39" height="18"', svg)
        self.assertIn('x="17" y="14"', svg)
        self.assertIn('font-size="13"', svg)
        self.assertIn("size=13 ", header)

    def test_rain_time(self):
        self.data["result"]["minutely"] = {"status": "ok", "precipitation_2h": [0] * 15 + [1] * 105}
        menu = caiyun.render(self.data, self.now.timestamp())
        self.assert_rain_title(menu, "10:30")
        argos = caiyun.render(self.data, self.now.timestamp(), argos=True)
        self.assertTrue(argos.startswith('<span foreground="#EBAF00">10:30</span> ☀️ Clear 5.0°C'))
        self.assertNotIn("sfcolor=", argos)
        self.assertIn("image=iVBOR", menu)
        self.assertNotIn(" image=", caiyun.render(self.data, self.now.timestamp(), cached=True))

    def test_realtime_rain_radar_intensity(self):
        rt = self.data["result"]["realtime"]
        rt["skycon"] = "RAIN"
        local = {"status": "ok", "datasource": "radar"}
        rt["precipitation"] = {"local": local}
        for intensity, expected in [
            (None, "RAIN"), (0.031, "LIGHT_RAIN"), (0.0625, "LIGHT_RAIN"),
            (0.25, "MODERATE_RAIN"), (0.35, "HEAVY_RAIN"), (0.48, "STORM_RAIN"),
        ]:
            with self.subTest(intensity=intensity):
                local["intensity"] = intensity
                self.assertEqual(caiyun.realtime_sky(rt), expected)
                header = caiyun.render(self.data, self.now.timestamp()).splitlines()[0]
                self.assertTrue(header.startswith(f":{caiyun.SKYCON_MAP[expected][1]}: 5.0 |"))
                self.assertIn(" image=", header)
        rt["skycon"] = "LIGHT_RAIN"
        self.assertEqual(caiyun.realtime_sky(rt), "LIGHT_RAIN")
        rt["skycon"] = "RAIN"
        local["status"] = "failed"
        self.assertEqual(caiyun.realtime_sky(rt), "RAIN")

    def test_realtime_rain_mm_per_hour(self):
        local = {"status": "ok"}
        rt = {"skycon": "RAIN", "precipitation": {"local": local}}
        for intensity, expected in [
            (0.08, "LIGHT_RAIN"), (0.6596, "LIGHT_RAIN"), (3.44, "MODERATE_RAIN"),
            (11.33, "HEAVY_RAIN"), (51.3, "STORM_RAIN"),
        ]:
            local["intensity"] = intensity
            self.assertEqual(caiyun.realtime_sky(rt, metric_v2=True), expected)

    def test_native_rain_chart_units_and_time(self):
        self.data["unit"] = "metric:v2"
        values = [0.079] * 10 + [0.08] * 110
        self.data["result"]["minutely"] = {"status": "ok", "precipitation_2h": values}
        now = self.now + timedelta(minutes=3)
        with patch.object(sys, "platform", "darwin"), patch.object(
            caiyun, "native_rain_chart", return_value="light,dark"
        ) as chart:
            menu = caiyun.render(self.data, now.timestamp())
            self.assert_rain_title(menu, "10:25")
            self.assertIn(" | image=light,dark refresh=true", menu)
            chart.assert_called_once_with(values[3:], now.replace(tzinfo=None))
            chart.reset_mock()
            caiyun.render(self.data, now.timestamp(), cached=True)
            caiyun.render(self.data, now.timestamp(), argos=True)
            values[:] = [0.079] * 120
            self.assertNotIn(" image=", caiyun.render(self.data, now.timestamp()))
            self.data["unit"] = "metric"
            self.assertIn("image=iVBOR", caiyun.render(self.data, now.timestamp()))
            chart.assert_not_called()

    def test_minute_totals_across_midnight(self):
        now = self.now.replace(hour=22, second=50)
        self.data.update(unit="metric:v2", server_time=(now - timedelta(minutes=5)).timestamp())
        result = self.data["result"]
        # Skip five expired minutes. Only the first ten minutes of 00:00 are covered.
        rates = [50] * 5 + [30] * 10 + [0] * 35 + [0.7] * 60 + [3] * 10
        result["minutely"] = {"status": "ok", "precipitation_2h": rates}
        stamps = [(now + timedelta(hours=i)).strftime("%Y-%m-%d %H:00") for i in range(3)]
        result["hourly"] = {
            "temperature": [{"datetime": t, "value": 12} for t in stamps],
            "precipitation": [{"datetime": t, "value": 0.2} for t in stamps],
        }
        with patch.object(caiyun, "render_rain_chart", return_value="chart"):
            menu = caiyun.render(self.data, now.timestamp())
        self.assertIn("22:15–00:10 · Rainfall 6.2 mm · Peak 30.0 mm/h", menu)
        self.assertIn("Now     12.0°      5.0mm", menu)
        self.assertIn("22:15–23:00 · Rainfall 5.0 mm", menu)
        self.assertIn("23      12.0°      0.7mm", menu)
        self.assertIn("00      12.0°      0.2mm", menu)
        self.assertIn("00:00–01:00 · Rainfall 0.2 mm", menu)

    def test_minute_totals_require_valid_metric_data(self):
        result = self.data["result"]
        result["hourly"]["precipitation"] = [{"datetime": "2026-12-16 11:00", "value": 1}]
        rates = [0] * 120
        result["minutely"] = {"status": "ok", "precipitation_2h": rates}
        self.data["unit"] = "metric:v2"
        now = self.now.timestamp()
        dry = caiyun.render(self.data, now)
        self.assertNotIn("11      11.0°      1.0mm", dry)
        self.assertNotIn(" image=", dry.splitlines()[0])
        for invalid in (None, -1, float("nan")):
            with self.subTest(invalid=invalid):
                rates[45] = invalid
                self.assertIn("11      11.0°      1.0mm", caiyun.render(self.data, now))
        rates[45] = 0
        self.assertIn("11      11.0°      1.0mm", caiyun.render(self.data, now, cached=True))
        self.assertIn("11      11.0°      1.0mm", caiyun.render(self.data, now + 1801))
        self.data["unit"] = "metric"
        self.assertIn("11      11.0°      1.0mm", caiyun.render(self.data, now))

    def test_native_rain_chart_fallback(self):
        self.data["unit"] = "metric:v2"
        self.data["result"]["minutely"] = {"status": "ok", "precipitation_2h": [0.2] * 120}
        with patch.object(sys, "platform", "darwin"), patch.object(
            caiyun, "native_rain_chart", side_effect=subprocess.TimeoutExpired("swiftc", 15)
        ):
            menu = caiyun.render(self.data, self.now.timestamp())
        self.assertIn(" | image=iVBOR", menu)
        self.assertIn("11      11.0°", menu)

    def test_chart_image_order_for_swiftbar_211(self):
        cache = bar.plugin_dir("cache")
        cache.mkdir(parents=True, exist_ok=True)
        (cache / "rain_chart").touch()
        for version, expected in [
            ("2.1.1", "iVBORdark,iVBORlight"),
            ("", "iVBORlight,iVBORdark"),
        ]:
            with self.subTest(version=version), patch.dict(os.environ, SWIFTBAR_VERSION=version), patch.object(
                subprocess, "run", return_value=Mock(stdout=b"iVBORlight,iVBORdark\n")
            ):
                self.assertEqual(caiyun.native_rain_chart([0.6] * 120, self.now), expected)

    def test_realtime_rain_takes_priority_unless_stale(self):
        self.data["result"]["minutely"] = {"status": "ok", "precipitation_2h": [0] * 15 + [1] * 105}
        for sky in ("RAIN", "LIGHT_RAIN", "MODERATE_RAIN", "HEAVY_RAIN", "STORM_RAIN"):
            with self.subTest(sky=sky):
                self.data["result"]["realtime"]["skycon"] = sky
                header = caiyun.render(self.data, self.now.timestamp()).splitlines()[0]
                svg = base64.b64decode(header.split(" image=")[1]).decode()
                self.assertIn(">10:15</text>", svg)
                for age, cached in [(0, True), (1801, False)]:
                    stale = caiyun.render(self.data, self.now.timestamp() + age, cached=cached)
                    self.assertNotIn(" image=", stale.splitlines()[0])

    def test_minute_rain_matches_chart_threshold(self):
        values = [0] * 7 + [0.0442, 0.0684, 0.0826] + [0] * 110
        self.data["result"]["minutely"] = {"status": "ok", "precipitation_2h": values}
        self.assert_rain_title(caiyun.render(self.data, self.now.timestamp()), "10:23")
        values[8:10] = [0.049, 0]
        self.assertNotIn(" image=", caiyun.render(self.data, self.now.timestamp()))

    def test_rain_window(self):
        for delay, expected in [(0, "10:15"), (1439, "10:14"), (1440, None)]:
            with self.subTest(delay=delay):
                when = self.now + timedelta(minutes=delay)
                self.data["result"]["hourly"]["precipitation"] = [
                    {"datetime": when.strftime(caiyun.TIME_FORMAT), "value": 1}
                ]
                menu = caiyun.render(self.data, self.now.timestamp())
                if expected:
                    self.assert_rain_title(menu, expected)
                else:
                    self.assertNotIn("image=", menu.splitlines()[0])

    def test_fallback_and_switch_location(self):
        bar.write_json(self.root / ".config/swiftbar/caiyun.json", dict(lng=10, lat=20, token="localtest"))
        with (
            patch.object(
                caiyun,
                "fetch_weather",
                side_effect=[
                    self.data,
                    {"status": "ok", "result": {"realtime": {"temperature": None}}},
                    OSError(),
                ],
            ),
            patch.object(time, "time", return_value=self.now.timestamp()),
        ):
            self.assertIn("11      11.0°", output(caiyun.main))
            self.assertIn("Cached", output(caiyun.main))
            os.environ["CAIYUN_LNG"] = "30"
            self.assertIn("Weather unavailable", output(caiyun.main))

    def test_incomplete_payload(self):
        for data in (
            {},
            {"status": "ok", "result": {}},
            {"status": "ok", "result": {"realtime": {"temperature": None}}},
        ):
            with self.assertRaises(ValueError):
                caiyun.render(data, self.now.timestamp())


class Codex(Isolated):
    def setUp(self):
        super().setUp()
        self.m = load("codex_usage.5m.py")

    def sample(self, length, used=60):
        return {
            "rateLimits": {"primary": dict(usedPercent=used, windowDurationMins=length, resetsAt=length * 30)}
        }

    def test_single_and_exhausted(self):
        for minutes, want, omit in [(300, "H 60%", "W "), (10080, "W 60% +10%", "H ")]:
            saved = {"windows": self.m.parse_windows(self.sample(minutes))}
            title = output(self.m.render, saved, 0).splitlines()[0]
            self.assertIn(want, title)
            self.assertNotIn(omit, title)
        data = self.sample(10080, 100)
        data["rateLimits"]["secondary"] = self.sample(300)["rateLimits"]["primary"]
        saved = {"windows": self.m.parse_windows(data)}
        self.assertNotIn("\nH ", output(self.m.render, saved, 0))
        self.assertIn("Updating", output(self.m.render, saved, 400000))

    @patch.dict(os.environ, SWIFTBAR="1")
    def test_quota_chart(self):
        windows = self.m.parse_windows(self.sample(10080))
        saved = {"windows": windows, "ts": 1}
        menu = output(self.m.render, saved, 0)
        header = menu.splitlines()[0]
        svg = base64.b64decode(header.split(" templateImage=")[1]).decode()
        self.assertTrue(header.startswith(" | font='Sarasa Mono SC'"))
        self.assertNotIn("<text", svg)
        self.assertIn('width="30.00"', svg)
        self.assertIn('d="M26.00 ', svg)
        self.assertIn("\n3D 12H           +10% |", menu)

        windows["10080"] = {"used": 48, "reset": 7 * 86400 / 4}
        menu = output(self.m.render, saved, 0)
        self.assertTrue(menu.startswith(" |"))
        self.assertIn("-27%", menu)
        windows["300"] = {"used": 0, "reset": None}
        header = output(self.m.render, saved, 0, "Offline").splitlines()[0]
        self.assertTrue(header.startswith("· |"))
        svg = base64.b64decode(header.split(" templateImage=")[1]).decode()
        self.assertIn("Sarasa Mono SC", svg)
        self.assertIn('font-size="9.5"', svg)
        self.assertIn('y="8.0">W<', svg)
        self.assertIn('y="17.0">H<', svg)
        self.assertNotIn("%", svg)
        self.assertEqual(svg.count("<path"), 1)

        windows["10080"] = {"used": 100, "reset": 302400}
        self.assertTrue(output(self.m.render, saved, 0).startswith("W 3D 12H |"))
        self.assertTrue(output(self.m.render, saved, 400000).startswith("W Updating "))
        del windows["300"]
        self.assertTrue(output(self.m.render, saved, 0).startswith("3D 12H |"))

    @patch.dict(os.environ, SWIFTBAR="1")
    def test_compact_codex_menu(self):
        m = self.m
        now = 10000
        saved = {"windows": {"10080": {"used": 7, "reset": now + 507240}}, "history": [[0, 2], [now, 7]]}
        forecast = ("Reset by", "01-01 16:00")
        with (
            patch.object(m, "read_usage", return_value=saved),
            patch.object(m.codex_resets, "menu", return_value=(None, forecast, "", None)),
            patch.object(time, "time", return_value=now),
        ):
            lines = output(m.main).splitlines()[1:]
        self.assertEqual(
            [line.split(" |")[0] for line in lines],
            ["---", "W               93.0%", "5D 20H 54M        -9%", "Daily           15.8%",
             "---", "Reset by  01-01 16:00", "---", "Codex Resets", "Usage"],
        )
        self.assertIn("tooltip='Used ", lines[3])
        self.assertIn("refresh=true", lines[1])
        self.assertIn("href=" + m.codex_resets.SITE, lines[-2])
        self.assertIn("href=" + m.USAGE_URL, lines[-1])

    @patch.dict(os.environ, SWIFTBAR="1")
    def test_usage_title_alignment(self):
        saved = {"windows": self.m.parse_windows(self.sample(300))}
        header, body = output(self.m.render, saved, 0).split("\n", 1)
        svg = base64.b64decode(header.split(" templateImage=")[1]).decode()
        self.assertIn('y="14">H<', svg)
        self.assertNotIn("valign=", body)
        saved["windows"]["300"]["used"] = 100
        for now in (0, 400000):
            header = output(self.m.render, saved, now).splitlines()[0]
            self.assertIn("size=13 valign=-1", header)

    def test_trend_and_reset(self):
        self.assertEqual(self.m.trend([[0, 1], [60, 2]], 98, 1000), [])
        self.assertIn("early", " ".join(self.m.trend([[0, 10], [86400, 80]], 20, 86400)))
        self.assertIn("until reset", " ".join(self.m.trend([[0, 10], [86400, 20]], 80, 86400)))
        old = {"windows": {"10080": {"used": 55, "reset": 345600}}, "history": [[0, 55]]}
        self.assertEqual(self.m.history_for(old, {"used": 60, "reset": 432000}, 86400), [[86400, 60]])

    def test_cache(self):
        with (
            patch.object(self.m.codex_resets, "fetch", side_effect=TimeoutError),
            patch.object(self.m, "fetch_usage", side_effect=[self.sample(10080), TimeoutError()]),
            patch.object(time, "time", return_value=2000),
        ):
            menu = output(self.m.main)
            self.assertIn("W 60%", menu)
            self.assertIn("Codex Resets · Unavailable", menu)
            self.assertIn("Cached at", output(self.m.main))
        self.assertNotIn("rateLimits", self.m.CACHE.read_text())

    def test_public_reset_countdown(self):
        resets = self.m.codex_resets
        hour = 3600
        for seconds, text, color in (
            (28 * hour, "28", resets.BLUE),
            (12 * hour + 1, "13", resets.BLUE),
            (12 * hour, "12", caiyun.RAIN_TIME_COLOR),
            (3 * hour + 60, "4", resets.YELLOW),
            (3 * hour, "3", resets.RED),
            (30, "1", resets.RED),
            (0, "Pending", resets.RED),
            (-1, "Pending", resets.RED),
        ):
            with self.subTest(seconds=seconds):
                self.assertEqual(resets.countdown(seconds), (text, color))

    @patch.dict(os.environ, SWIFTBAR="1")
    def test_reset_colors_quota_bars(self):
        m = self.m
        saved = {"windows": m.parse_windows(self.sample(10080))}
        self.assertIn(" templateImage=", output(m.render, saved, 0))
        saved["windows"]["300"] = {"used": 0, "reset": None}
        for hours in (24, 12, 3):
            indicator = m.codex_resets.countdown(hours * 3600)
            header = output(m.render, saved, 0, "", indicator).splitlines()[0]
            self.assertEqual(header.split(" |")[0], str(hours))
            self.assertIn(f" color={indicator[1]} ", header)
            self.assertNotIn("sfcolor", header)
            self.assertNotIn("templateImage", header)
            light, dark = header.split(" image=")[1].split(",")
            colors = indicator[1].split(",")
            for encoded, color, ink in [(light, colors[0], "black"), (dark, colors[-1], "white")]:
                svg = base64.b64decode(encoded).decode()
                self.assertIn(f'fill="{color}"', svg)
                self.assertIn(f'<text fill="{ink}"', svg)
                self.assertIn(f'stroke="{color}"', svg)
                self.assertIn(f'stroke="{ink}" opacity=".4"', svg)
                self.assertEqual(svg.count('width="50"'), 2)
                self.assertIn('width="30.00"', svg)

        # When usage trails elapsed time, the tick matches the fill exactly.
        svg = base64.b64decode(m.quota_image([("W", 7, 0.16)], "#0071D9")).decode()
        self.assertIn('stroke="#0071D9"', svg)
        self.assertNotIn('stroke="black"', svg)

    @patch.dict(os.environ, SWIFTBAR="1")
    def test_exhausted_wait_uses_earlier_regular_reset(self):
        m = self.m
        now = 10000
        scheduled = {"kind": "regular", "time": now + 5400}
        state = {"latest": None, "scheduled": scheduled}
        with (
            patch.object(m.codex_resets, "fetch", return_value=state),
            patch.object(time, "time", return_value=now),
        ):
            for length, personal, expected in (
                (10080, 3 * m.DAY, "1H 30M"),
                (300, 4 * 3600, "1H 30M"),
                (300, 1200, "20M"),
                (10080, None, "1H 30M"),
            ):
                reset = now + personal if personal else None
                saved = {"windows": {str(length): {"used": 100, "reset": reset}}}
                with self.subTest(length=length, personal=personal), patch.object(m, "read_usage", return_value=saved):
                    lines = output(m.main).splitlines()
                    prefix = "H " if length == 300 else ""
                    self.assertEqual(lines[0].split(" |")[0], prefix + expected)
                    self.assertEqual(lines[3].split(" |")[0], expected)
                    self.assertEqual(saved["windows"][str(length)]["reset"], reset)

            saved = {"windows": {"10080": {"used": 100, "reset": now + 3 * m.DAY}}}
            with patch.object(m, "read_usage", return_value=saved):
                scheduled["kind"] = "banked"
                self.assertIn("\n3D |", output(m.main))
                scheduled.update(kind="regular", time=now - 1)
                self.assertIn("\n3D |", output(m.main))
                scheduled["time"] = now + 5400
                saved["windows"]["10080"]["used"] = 40
                self.assertIn("\n3D ", output(m.main))

    @patch.dict(os.environ, SWIFTBAR="1")
    def test_public_reset_lifecycle(self):
        m = self.m
        when = "2027-01-01T08:00:00.000Z"
        deadline = datetime(2027, 1, 1, 8, tzinfo=timezone.utc).timestamp()
        plan = {"reset_type": "regular", "scheduled_for": when}
        confirmed = {"reset_type": "regular", "announced_at": when}

        def response(latest=None, scheduled=None):
            data = {"latest_reset": latest, "scheduled_reset": scheduled}
            return io.BytesIO(json.dumps({"data": data}).encode())

        responses = [
            response(scheduled=plan), TimeoutError(), response(scheduled=plan),
            response(latest=confirmed), response(latest=confirmed),
            response(scheduled={"reset_type": "banked", "scheduled_for": None}),
        ]
        with (
            patch("urllib.request.urlopen", side_effect=responses),
            patch.object(m, "fetch_usage", side_effect=TimeoutError),
            patch.object(time, "time", return_value=deadline - 24 * 3600) as clock,
        ):
            upcoming = output(m.main)
            self.assertIn("Codex ? 24 |", upcoming)
            self.assertIn(" color=" + m.codex_resets.BLUE, upcoming)
            self.assertIn("Reset by  " + time.strftime("%m-%d %H:%M", time.localtime(deadline)), upcoming)
            clock.return_value = deadline - 8 * 3600
            offline = output(m.main)
            self.assertIn("Cached at", offline)
            self.assertIn("Codex ? 8 |", offline)
            self.assertIn(" color=" + caiyun.RAIN_TIME_COLOR, offline)
            clock.return_value = deadline
            self.assertIn("Codex ? Pending |", output(m.main))
            done = output(m.main)
            self.assertIn("Codex ? |", done)
            self.assertNotIn(" color=", done.splitlines()[0])
            self.assertNotIn("Latest reset", done)
            self.assertNotIn("---\n---", done)
            self.assertNotIn("Refresh now", done)
            restored = {"windows": {"10080": {"used": 0, "reset": deadline + 7 * m.DAY}}}
            with patch.object(m, "read_usage", return_value=restored):
                clock.return_value += 300
                menu = output(m.main)
                header = menu.splitlines()[0]
                self.assertTrue(header.startswith(" |"))
                self.assertIn("templateImage=", header)
                self.assertNotIn("-0%", menu)
            self.assertIn("Banked            TBD", output(m.main))

    def test_close_server(self):
        server = Mock()
        server.poll.return_value = None
        self.m.close_server(server)
        server.stdin.close.assert_called_once()
        server.kill.assert_not_called()
        server.wait.side_effect = [
            subprocess.TimeoutExpired("mock", 1),
            subprocess.TimeoutExpired("mock", 1),
            0,
        ]
        self.m.close_server(server)
        server.terminate.assert_called_once()
        server.kill.assert_called_once()


class Local(Isolated):
    def setUp(self):
        super().setUp()
        name = "netnewswire_unread.5m.py"
        self.n = load(name if (ROOT / name).is_file() else "." + name)

    def test_account_failure_preserves_last_count(self):
        self.n.ACCOUNTS_DIR.mkdir(parents=True)
        self.assertTrue(output(self.n.render).startswith("?"))
        directory = self.n.ACCOUNTS_DIR / "A"
        directory.mkdir()
        (directory / "Settings.plist").write_bytes(plistlib.dumps({"isActive": True, "name": "A | B"}))
        con = sqlite3.connect(str(directory / "DB.sqlite3"))
        con.executescript(
            "CREATE TABLE articles(articleID); CREATE TABLE statuses(articleID,read); INSERT INTO articles VALUES(1); INSERT INTO statuses VALUES(1,0);"
        )
        con.close()
        result = output(self.n.render)
        self.assertTrue(result.startswith("1 |"))
        self.assertIn("A ｜ B", result)
        (directory / "DB.sqlite3").unlink()
        self.assertTrue(output(self.n.render).startswith("1 ·"))
        self.assertIn("缓存于", output(self.n.render))

    def test_verified_refresh(self):
        n = self.n
        n.active_accounts = lambda: [("demo", "db")]
        n.trigger_refresh = lambda: (True, "")
        n.fetch_marker = Mock(side_effect=[10, 10, 11])
        with patch.object(time, "time", return_value=11), patch.object(time, "sleep") as delay:
            n.handle_refresh()
        self.assertEqual(bar.read_json(n.STATE_PATH)["last_success"], 11)
        self.assertIn(call(2), delay.call_args_list)
        n.wait_for_completion = lambda *_: None
        n.fetch_marker = lambda _: 11
        n.handle_refresh()
        self.assertTrue(bar.read_json(n.STATE_PATH)["pending"])
        self.assertEqual(bar.read_json(n.STATE_PATH)["last_success"], 11)
        n.REQUEST_PATH.parent.mkdir(parents=True, exist_ok=True)
        n.REQUEST_PATH.write_text(str(time.time()))
        self.assertTrue(n.take_request())
        self.assertFalse(n.take_request())

    def test_delayed_refresh_completion(self):
        n = self.n
        state = {"last_request": 20, "pending": True}
        bar.write_json(n.STATE_PATH, state)
        n.active_accounts = lambda: [("demo", "db")]
        n.fetch_marker = lambda path: 18
        with patch.object(time, "time", return_value=30):
            self.assertTrue(n.reconcile_pending(state)["pending"])
        n.fetch_marker = lambda path: 42
        self.assertEqual(n.reconcile_pending(state)["last_success"], 42)
        self.assertFalse(bar.read_json(n.STATE_PATH)["pending"])

    def test_refresh_timeout_does_not_claim_success(self):
        n = self.n
        state = {"last_request": time.time() - 100, "pending": True}
        bar.write_json(n.STATE_PATH, state)
        n.active_accounts = lambda: [("demo", "db")]
        n.fetch_marker = lambda _: 0
        latest = n.reconcile_pending(state)
        self.assertFalse(latest["pending"])
        self.assertTrue(latest["last_error"])
        self.assertNotIn("last_success", latest)

    def test_freshrss_subscription_sync_marker(self):
        n = self.n
        account = n.ACCOUNTS_DIR / "demo"
        account.mkdir(parents=True)
        settings = {"isActive": True, "lastArticleFetchEndTime": datetime(2025, 1, 1)}
        config = account / "Settings.plist"
        config.write_bytes(plistlib.dumps(settings))
        db = account / "DB.sqlite3"
        old = n.fetch_marker(db)
        opml = account / "Subscriptions.opml"
        opml.touch()
        self.assertEqual(n.fetch_marker(db), old)
        settings["endpointURL"] = {"relative": "https://example.org"}
        config.write_bytes(plistlib.dumps(settings))
        self.assertEqual(n.fetch_marker(db), opml.stat().st_mtime)

    def test_stream_handles_queued_click_and_request(self):
        n = self.n
        if not hasattr(n.select, "kqueue"):
            self.skipTest("requires kqueue")
        with patch.object(sys, "argv", ["plugin", "--click"]):
            n.main()
        self.assertTrue(n.CLICK_PATH.is_file())
        n.app_running = lambda: True
        def refresh():
            if not n.REQUEST_PATH.exists() and n.handle_refresh.call_count == 1:
                bar.atomic_write(n.REQUEST_PATH, str(time.time()))
            else:
                raise StopIteration
        n.handle_refresh = Mock(side_effect=refresh)
        with self.assertRaises(StopIteration):
            n.stream()
        self.assertEqual(n.handle_refresh.call_count, 2)
        self.assertFalse(n.CLICK_PATH.exists())
        self.assertFalse(n.REQUEST_PATH.exists())

    def assert_button(self, line, color=None):
        key = "image" if color else "templateImage"
        self.assertTrue(line.startswith(f" | {key}="))
        svg = base64.b64decode(line.split("=", 1)[1].split()[0], validate=True).decode()
        self.assertIn('width="16" height="18"', svg)
        self.assertIn(f'fill="{color or "black"}"', svg)
        return svg

    def test_rss_button_colors(self):
        rss = load("rss.py")
        idle = output(rss.render)
        self.assert_button(idle)
        self.assertIn("param2=--run terminal=false", idle)
        bar.write_json(rss.CACHE / "last.json", {"ok": False})
        self.assertIn('stroke="#FF3B30"', self.assert_button(output(rss.render), "#FF3B30"))
        with bar.lock(rss.CACHE / "run.lock"):
            self.assertIn('stroke="#FF9500"', self.assert_button(output(rss.render), "#FF9500"))
            with patch.object(subprocess, "run") as command:
                rss.run()
                command.assert_not_called()
        bar.write_json(rss.CACHE / "last.json", {"ok": True})
        self.assert_button(output(rss.render))

    def test_betterdisplay_expiry(self):
        b = load("betterdisplay_reinit.py")
        idle = output(b.render)
        self.assert_button(idle)
        self.assertIn("param2=--reinit", idle)
        with bar.lock(b.STATE_PATH.with_suffix(".lock")):
            self.assert_button(output(b.render), "#FF9500")
        bar.write_json(b.STATE_PATH, {"ts": time.time(), "ok": False})
        self.assert_button(output(b.render), "#FF3B30")
        bar.write_json(b.STATE_PATH, {"ts": time.time(), "ok": True})
        self.assert_button(output(b.render), "#34C759")
        with patch.object(b, "refresh") as refresh, patch.object(time, "sleep"):
            b.clear_after(10)
            refresh.assert_not_called()
            b.clear_after(bar.read_json(b.STATE_PATH)["ts"])
            refresh.assert_called_once_with("betterdisplay_reinit")
        with patch.object(time, "time", return_value=time.time() + b.DONE_TTL):
            self.assertEqual(output(b.render), idle)


class Disabled(Isolated):
    def test_midnight_and_topup(self):
        now = datetime(2026, 12, 1, 2, tzinfo=balances.BJT)
        records = [(now - timedelta(hours=n), v) for n, v in [(3, 100), (2, 96), (1, 110), (0, 109)]]
        report = balances.summarize(records, now)
        self.assertEqual([report[k] for k in ("today", "month", "week")], [5, 5, 5])
        self.assertEqual(report["daily"][now.date()], 5)
        f = self.root / "balance.jsonl"
        balances.update_records(f, 100, now)
        self.assertEqual(len(balances.update_records(f, 100, now)), 1)
        self.assertEqual(len(balances.update_records(f, None, now)), 1)

    def test_provider_isolation(self):
        path = self.root / "config.toml"
        path.write_text('[providers.deepseek]\n[providers.other]\napi_key="fake-only"\n')
        with patch.object(balances, "CONFIG_PATH", path):
            with self.assertRaises(ValueError):
                balances.get_api_key()
            path.write_text('[providers.deepseek]\napi_key="demo"\n')
            self.assertEqual(balances.get_api_key(), "demo")

    def test_switch(self):
        mod = load(".disabled/kimi_switch_model.20m.py")
        mod.CONFIG_PATH = self.root / "config.toml"
        raw = '[models."one/name"]\nprovider = "demo"\n[models.two]\nprovider = "alt"\n'
        mod.CONFIG_PATH.write_text(raw)
        mod.set_default_model("one/name")
        self.assertEqual(mod.read_config()[0], "one/name")
        self.assertEqual((self.root / "config.toml.bak").read_text(), raw)
        mod.set_default_model("two")
        self.assertEqual(mod.read_config()[0], "two")
        with self.assertRaises(ValueError):
            mod.set_default_model("missing")
        self.assertEqual(mod.read_config()[0], "two")

    def test_kimi_percentages(self):
        now = datetime.now(timezone.utc)
        for limit, period in [(1000, 7 * 86400), (200, 5 * 3600)]:
            detail = {
                "used": limit * 0.6,
                "limit": limit,
                "resetTime": (now + timedelta(seconds=period / 2)).isoformat(),
            }
            val, _, diff = kimi.window(detail, period, now)
            self.assertEqual((val, diff), ("60%", " +10%"))

    def test_kimi_cache_and_dedup(self):
        with (
            patch.object(kimi, "get_web_token", return_value="fake"),
            patch.object(
                kimi, "fetch_subscription", return_value={"subscriptionBalance": {}}
            ) as subscription,
            patch.object(kimi, "fetch_balance_actions", return_value={"actions": [{"id": "one"}]}) as actions,
        ):
            self.assertEqual(kimi.monthly_usage()[1], "")
            kimi.monthly_usage()
            subscription.assert_called_once()
            actions.assert_called_once()
            kimi.archive_monthly_usage({}, [{"id": "one"}, {"id": "two"}])
        records = (self.root / "data/kimi_usage_records.jsonl").read_text().splitlines()
        self.assertEqual([json.loads(r)["id"] for r in records], ["one", "two"])

    def test_clash_current_only(self):
        m = load(".disabled/clash_status.1m.py")
        m.load_secret = lambda: ""
        m.api_call = lambda *a, **kw: {
            "proxies": {m.CLASH_GROUP: {"type": "Selector", "now": "a", "all": ["a", "b", "c", "DIRECT"]}}
        }
        m.sample_traffic = lambda s: {}
        m.proxy_delay = Mock(return_value=23)
        text = output(m.main)
        m.proxy_delay.assert_called_once_with("a", "")
        self.assertEqual(text.count("--measure"), 2)
        self.assertIn("--switch", text)

    def test_btt_backup_and_restore(self):
        m = load(".disabled/btt_triggers.10m.py")
        m.btt_running = lambda: True
        values = {"a": 1, "b": 0}
        m.all_triggers = lambda: [(k, {"BTTEnabled": v}, None) for k, v in values.items()]
        m.set_enabled = Mock(side_effect=lambda k, v: (values.update({k: v}) is None, ""))
        with patch.object(sys, "argv", ["btt", "--all-on"]):
            self.assertEqual(m.main(), 0)
        m.set_enabled.assert_called_once_with("b", 1)
        with patch.object(sys, "argv", ["btt", "--restore"]):
            self.assertEqual(m.main(), 0)
        self.assertEqual(values, {"a": 1, "b": 0})


class Archived(Isolated):
    def test_unknown_state_and_explicit_init(self):
        m = load(".archive/medication.1h.py")
        m.MEDS = {"demo": {"count": 7, "name": "示例", "mod": 5, "schedule": ["早"]}}
        m.DOSE_SEQUENCE = [("demo", "早")]
        with patch.object(sys, "argv", ["plugin"]):
            self.assertIn("记录未知", output(m.run))
            self.assertFalse(m.STATE_PATH.exists())
            m.initialize()
            self.assertEqual(m.load_state()["demo"], {"count": 0, "doses": []})
            m.STATE_PATH.write_text("broken")
            self.assertIn("记录未知", output(m.run))
            m.initialize()
            self.assertEqual(m.STATE_PATH.read_text(), "broken")

    def test_flash_timer(self):
        m = load(".archive/taobao_flash_status.1m.py")
        state = {"enabled": True}
        m.record_status(state, "已送达")
        self.assertTrue(state.get("completed_at"))
        state["completed_at"] = (datetime.now(m.BJT) - timedelta(minutes=31)).isoformat()
        m.record_status(state, "已送达")
        self.assertFalse(m.maybe_auto_pause(state)["enabled"])
        m.record_status(state, "配送中")
        self.assertFalse(state.get("completed_at"))
        m.save_cache({"status": "test", "ocr_text": "demo"})
        self.assertNotIn("ocr_text", m.load_cache())

    def test_notion_pages(self):
        m = load(".archive/.notion_todo.2m.py")
        for fn in [m.get_active_tasks, m.get_completed_tasks]:
            m.notion_request = Mock(
                side_effect=[
                    {"results": list(range(100)), "has_more": True, "next_cursor": "abc"},
                    {"results": [100]},
                ]
            )
            self.assertEqual(len(fn({"data_source_id": "test"})), 101)
            self.assertEqual(m.notion_request.call_args.kwargs["body"]["start_cursor"], "abc")
        m.notion_request = Mock(return_value={"results": [], "has_more": True, "next_cursor": "abc"})
        with self.assertRaises(ValueError):
            m.get_active_tasks({"data_source_id": "test"})

    def test_beta_one_request(self):
        m = load(".archive/kimi_beta_mode.2m.py")
        m.get_web_token = lambda: "fake"
        m.fetch_beta_status = Mock(return_value={"beta": {}})
        output(m.main)
        m.fetch_beta_status.assert_called_once()

    def test_countdown(self):
        m = load(".archive/nobel_countdown.1m.py")
        cache = {"status": "ok", "due": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()}
        self.assertIn("待确认", output(m.print_menu, cache, "").splitlines()[0])
        cache.update(error="demo", failed_at=time.time())
        self.assertFalse(m.needs_fetch(cache))

    def test_pm2_fallback(self):
        m = load(".archive/capswriter.5s.py")
        m.STATUS_FILE = self.root / "status.json"
        m.pm2_run = Mock(return_value=Mock(stdout="[]", returncode=0))
        bar.write_json(m.STATUS_FILE, {"timestamp": time.time(), "recording": True})
        self.assertTrue(m.client_status()[1])
        m.pm2_run.assert_not_called()
        m.STATUS_FILE.unlink()
        m.client_status()
        m.client_status()
        m.pm2_run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
