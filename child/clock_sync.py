"""Persist proof only after the hub confirms the child's corrected clock."""

import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

from hub_identity import verify_hub_message

MARKER = Path(
    os.environ.get(
        "PRESENCE_CLOCK_MARKER", str(Path.home() / ".local/state/presence-logger/clock-sync.json")
    )
)
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
TARGET_CONFIG = Path("/home/pi/send_target_config.json")
MAX_OFFSET_SECONDS = 3.0


def record_clock_token(now=None, *, device_id=None):
    """Proof captured with the original event; never retroactively certify CSV rows."""
    try:
        marker = json.loads(MARKER.read_text())
        if marker.get("signed_hub") is not True or marker["boot_id"] != BOOT_ID.read_text().strip():
            return None
        if device_id is not None and marker.get("device_id") != device_id:
            return None
        now = time.time() if now is None else now
        elapsed = time.monotonic() - marker["monotonic"]
        if (
            elapsed < 0
            or now < max(marker["local_time"], marker["not_before"])
            or abs(now - marker["local_time"] - elapsed) > MAX_OFFSET_SECONDS
        ):
            return None
        if TARGET_CONFIG.exists():
            target = json.loads(TARGET_CONFIG.read_text())
            if target.get("host", "").strip() != marker["host"]:
                return None
        token = marker["clock_token"]
        return token if isinstance(token, str) and token else None
    except (OSError, ValueError, TypeError, KeyError):
        return None


def synchronize(host, port, device, set_system_time, username="", password="", timeout=10):
    import paho.mqtt.client as mqtt

    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", device):
        raise ValueError("invalid device ID")
    nonce = secrets.token_hex(16)
    try:
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION1, client_id=f"clock-{device}-{nonce[:8]}"
        )
    except (AttributeError, TypeError):
        client = mqtt.Client(client_id=f"clock-{device}-{nonce[:8]}")
    if username:
        client.username_pw_set(username, password)
    ready = threading.Event()
    response = threading.Event()
    verified = threading.Event()
    received = {}
    response_topic = f"presence/time/response/{device}"
    verified_topic = f"presence/time/verified/{device}"

    def on_connect(c, u, f, rc):
        if rc == 0:
            c.subscribe([(response_topic, 1), (verified_topic, 1)])

    def on_subscribe(c, u, mid, granted):
        if len(granted) == 2 and all(q in (0, 1, 2) for q in granted):
            ready.set()

    def on_message(c, u, msg):
        try:
            if not verify_hub_message(msg.topic, msg.payload):
                return
            d = json.loads(msg.payload)
            if d.get("nonce") != nonce or msg.retain:
                return
            received[msg.topic] = d
            (response if msg.topic == response_topic else verified).set()
        except (ValueError, AttributeError):
            return

    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_message = on_message
    try:
        client.connect(host, port, keepalive=20)
        client.loop_start()
        if not ready.wait(timeout):
            raise RuntimeError("親機時刻同期の購読に失敗")
        start = time.monotonic()
        client.publish(
            "presence/time/request", json.dumps({"device_id": device, "nonce": nonce}), qos=1
        )
        if not response.wait(timeout):
            raise RuntimeError("親機時刻応答がありません")
        d = received[response_topic]
        parent_time = float(d["server_time"]) + (time.monotonic() - start) / 2
        offset = parent_time - time.time()
        set_system_time(parent_time)
        client.publish(
            "presence/time/confirm",
            json.dumps(
                {
                    "device_id": device,
                    "nonce": nonce,
                    "challenge": d["challenge"],
                    "child_time": time.time(),
                }
            ),
            qos=1,
        )
        if not verified.wait(timeout):
            raise RuntimeError("親機が子機の時刻同期を確認できません")
        token = received[verified_topic]["clock_token"]
        marker = {
            "boot_id": BOOT_ID.read_text().strip(),
            "device_id": device,
            "signed_hub": True,
            "clock_token": token,
            "host": host,
            "not_before": int(received[verified_topic]["server_time"]),
            "local_time": time.time(),
            "monotonic": time.monotonic(),
        }
        MARKER.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = MARKER.with_name(MARKER.name + "." + nonce)
        with open(tmp, "x") as f:
            json.dump(marker, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, MARKER)
        return offset, parent_time
    finally:
        client.disconnect()
        client.loop_stop()
