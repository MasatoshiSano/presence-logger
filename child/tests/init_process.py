"""Artificial subprocess opener; never connects to MQTT or a real database."""

import importlib.util
import json
import os
import sys
import time
from pathlib import Path

root, db, gate, role = sys.argv[1:]
sys.path.insert(0, str(Path(root) / "child"))
ready = Path(gate + "." + str(os.getpid()))
ready.touch()
deadline = time.monotonic() + 10
while not Path(gate).exists():
    if time.monotonic() > deadline:
        raise TimeoutError("start barrier")
    time.sleep(0.005)
if role == "web":
    import web_server

    web_server.SEND_ACK_DB_PATH = db
    store = web_server._delivery_store(
        {"host": "fake.invalid", "port": 1883, "topic": "presence/record"}
    )
else:
    spec = importlib.util.spec_from_file_location(
        "daemon_entry", Path(root) / "child/child-csv-to-mqtt.py"
    )
    daemon = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(daemon)
    store = daemon.DeliveryStore(db, "fake.invalid:1883/presence/record")
rec = {"event_id": "shared", "mk_date": "20261228230000", "device_id": "fictional"}
store.save_pending(rec, 1)
store.mark_acked("shared", committed_at="fictional-commit")
assert store.get("shared").status == "acked"
sys.stdout.write(json.dumps({"role": role, "status": "acked"}) + "\n")
