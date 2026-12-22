"""由 SwiftBar 通过 SSH 送到 rmsh 执行，只读 Home Assistant 的设备和状态。"""

import json
import sqlite3
import time
from pathlib import Path

STUDY_MODELS = ("xiaomi.sensor_ht.new3pr", "xiaomi.sensor_ht.mini", "zhimi.airp.mp4")


def readings(config):
    device_registry = json.loads((config / ".storage/core.device_registry").read_text())
    models = {
        d["id"]: d["model"]
        for d in device_registry["data"]["devices"]
        if d.get("area_id") == "study" and d.get("model") in STUDY_MODELS and not d.get("disabled_by")
    }
    registry = json.loads((config / ".storage/core.entity_registry").read_text())
    devices = {}
    for entity in registry["data"]["entities"]:
        device = entity.get("device_id")
        name = entity["entity_id"]
        if device not in models or entity.get("disabled_by") or not name.startswith("sensor."):
            continue
        kind = entity.get("device_class") or entity.get("original_device_class")
        if kind in ("temperature", "humidity"):
            devices.setdefault(device, {})[kind] = name

    db = sqlite3.connect((config / "home-assistant_v2.db").as_uri() + "?mode=ro", uri=True, timeout=1)
    # HA 在数值不变时可能数小时没有新记录。只检查最新状态，避免用旧值替代离线状态。
    cutoff = time.time() - 12 * 3600

    def latest(name, unit):
        row = db.execute(
            """SELECT s.state, s.last_updated_ts, a.shared_attrs
               FROM states_meta m JOIN states s USING (metadata_id)
               LEFT JOIN state_attributes a USING (attributes_id)
               WHERE m.entity_id = ? ORDER BY s.last_updated_ts DESC LIMIT 1""",
            (name,),
        ).fetchone()
        if row and row[1] >= cutoff and json.loads(row[2] or "{}").get("unit_of_measurement") == unit:
            try:
                return float(row[0])
            except (TypeError, ValueError):
                pass
        return None

    pairs = {}
    try:
        for device, sensors in devices.items():
            if "temperature" not in sensors or "humidity" not in sensors:
                continue
            temp = latest(sensors["temperature"], "°C")
            humidity = latest(sensors["humidity"], "%")
            if temp is not None and -50 <= temp <= 60 and humidity is not None and 0 <= humidity <= 100:
                pairs.setdefault(models[device], (temp, humidity))
    finally:
        db.close()
    return list(pairs.values())


if __name__ == "__main__":
    print(json.dumps(readings(Path.home() / "docker/homeassistant/config")))
