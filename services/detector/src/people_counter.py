"""Optional parent-camera sampler using the existing signed record/ACK protocol."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
import os
import re
from pathlib import Path
import signal
import sqlite3
import threading
import time
import uuid

from services.detector.src.people_config import PeopleConfig, verify_route

_log = logging.getLogger("people-counter")
JST = timezone(timedelta(hours=9))
TOPIC = "presence/record"
RETRY_SECONDS = 5.0


def count_record(config: PeopleConfig, device: str, count: int, captured: float, token: str, target: str) -> dict:
    """One count per timestamp and configured station; preserve its original count on replay."""
    if type(count) is not int or count < 0 or not token or not target:
        raise ValueError("invalid observation")
    mk_date = datetime.fromtimestamp(captured, JST).strftime("%Y%m%d%H%M%S")
    identity = json.dumps([device, target, config.table_name, *config.station, mk_date], ensure_ascii=True)
    return {
        "event_id": uuid.uuid5(uuid.NAMESPACE_URL, "presence/people-count/" + identity).hex,
        "mk_date": mk_date,
        "sta_no1": config.station[0], "sta_no2": config.station[1], "sta_no3": config.station[2],
        "t1_status": count, "device_id": device, "schema_version": 1,
        "clock_token": token, "table_name": config.table_name, "expected_target": target,
    }


def sample(camera, detector, config, device, store, *, proof, target, wall=time.time):
    """Return the observed count, or None when this interval has no valid sample."""
    frame = camera.read()
    if frame is None:
        return None
    captured = wall()
    token = proof(captured)
    if not token:
        return None
    count = detector.detect(frame, roi=config.roi).detections_count
    store.enqueue(count_record(config, device, count, captured, token, target))
    return count


def delivery_loop(stop, store, transport, *, verify_clock, synchronize, route_check=lambda: None, wait_seconds=1.0):
    """Delivery does not block periodic camera acquisition."""
    while not stop.is_set():
        try:
            if not verify_clock():
                synchronize()
        except (OSError, ValueError, RuntimeError):
            _log.warning("親機の時刻確認を再試行します", exc_info=True)
        try:
            route_check()
            if transport.wait_ready(timeout=0.1):
                for rec in store.pending_records(now=time.time(), resend_after=RETRY_SECONDS):
                    if stop.is_set():
                        break
                    result = transport.send(rec)
                    if result.value == "nacked":
                        _log.error("Oracleへの記録が拒否されました: %s", rec["event_id"])
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            _log.exception("人数記録の送信を再試行します")
        stop.wait(wait_seconds)


def stable_device(path: Path, hostname: str) -> str:
    """Keep the original ACK identity across parent hostname changes and restarts."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        if (path.parent / "counts.db").exists():
            raise RuntimeError("人数記録台帳の機体識別情報がありません。台帳を保護して停止します")
        prefix = re.sub(r"[^A-Za-z0-9_.-]", "-", hostname)[:60] or "parent"
        with path.open("x", encoding="utf-8") as out:
            out.write(prefix + "-people-" + uuid.uuid4().hex[:12] + "\n")
            out.flush()
            os.fsync(out.fileno())
    device = path.read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", device):
        raise ValueError("人数計測の機体識別情報が不正です")
    return device


def main() -> int:
    # These three modules are mounted from the existing child protocol implementation.
    from ack_delivery import AckSession, DeliveryStore
    from clock_sync import record_clock_token, synchronize
    import paho.mqtt.client as mqtt
    from services.detector.src.camera import Camera, CameraOpenError
    from services.detector.src.inference import PersonDetector

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    config = PeopleConfig.load(Path(os.environ.get("PEOPLE_CONFIG", "/etc/presence-logger/people-counter.json")))
    profiles = Path("/run/people-oracle-profiles.yaml")
    target = verify_route(profiles, config.table_name)
    hostname = Path("/etc/host_hostname").read_text().strip()
    database = Path(os.environ.get("PEOPLE_DB", "/var/lib/presence-people-counter/counts.db"))
    device = stable_device(database.with_name("device-id"), hostname)
    def proof(now=None):
        return record_clock_token(now, device_id=device)
    host = os.environ.get("MQTT_HOST", "mosquitto")
    port = int(os.environ.get("MQTT_PORT", "1883"))
    store = DeliveryStore(database,
                          f"{host}:{port}/{TOPIC}")
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1, client_id="people-" + device)
    client.reconnect_delay_set(min_delay=1, max_delay=60)
    transport = AckSession(client, TOPIC, store, timeout=0.5, resend_after=RETRY_SECONDS,
                           target_device=device)
    detector = PersonDetector.from_model_path(model_path="/opt/models/efficientdet_lite0.tflite",
                                              score_threshold=.5, target_category="person")
    camera = Camera(device="/dev/video0", width=640, height=480, warmup_frames=5)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    client.connect_async(host, port, keepalive=30)
    client.loop_start()
    worker = threading.Thread(target=delivery_loop, args=(stop, store, transport), kwargs={
        "verify_clock": proof,
        "route_check": lambda: verify_route(profiles, config.table_name),
        # The detector lives on the parent host; confirm its clock without changing system time.
        "synchronize": lambda: synchronize(host, port, device, lambda _: None, timeout=3),
    }, daemon=True)
    worker.start()
    first_sample = True
    next_sample = time.monotonic()
    try:
        while not stop.is_set():
            if first_sample and not proof():
                stop.wait(1)
                continue
            remaining = next_sample - time.monotonic()
            if remaining > 0:
                stop.wait(remaining)
                continue
            # Open a fresh stream each interval. A sleeping V4L2 reader may otherwise
            # return a frame buffered during the previous observation.
            scheduled = time.monotonic()
            try:
                camera.open()
                count = sample(camera, detector, config, device, store, proof=proof, target=target)
            except CameraOpenError:
                _log.warning("USBカメラが未接続です。人数データは生成しません")
                stop.wait(5)
                continue
            finally:
                camera.close()
            first_sample = False
            if count is None:
                _log.warning("有効な撮影または時刻確認がないため今回の記録を見送りました")
            else:
                _log.info("人数記録: %d 人, テーブル %s", count, config.table_name)
            # Do not invent historical samples if a camera or inference stalls.
            next_sample = max(scheduled + config.interval_seconds, time.monotonic())
    finally:
        stop.set()
        camera.close()
        worker.join(timeout=12)
        client.disconnect()
        client.loop_stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
