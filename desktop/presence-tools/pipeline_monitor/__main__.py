"""python -m pipeline_monitor で起動する配線層。"""
from __future__ import annotations

import curses
import os
import socket
import subprocess  # noqa: S404
from pathlib import Path

from pipeline_monitor.config import load_oracle_query
from pipeline_monitor.dashboard import Deps, run
from pipeline_monitor.hidden import HiddenLoader
from pipeline_monitor.hidden_writer import HiddenManager
from pipeline_monitor.inbox_reader import RecordInboxReader
from pipeline_monitor.mqtt_file_log import MqttFileLog
from pipeline_monitor.mqtt_tail import MqttTail
from pipeline_monitor.oracle_reader import OracleRecentReader

MQTT_HOST = os.environ.get("MQTT_HOST", "10.42.0.1")
MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))
INBOX_DB = os.environ.get(
    "RECORD_INBOX_DB", "/var/lib/presence-logger/bridge_record_buf.db")
PROFILES_YAML = os.environ.get("PROFILES_YAML", "/etc/presence-logger/profiles.yaml")
# 工場WiFiの名前は site.env の FACTORY_SSID が唯一の出どころ。pipeline-monitor.sh が
# 読んで PROFILE_NAME として渡す。固定の既定名には落とさない(main で未設定なら止める)。
PROFILE_NAME = os.environ.get("PROFILE_NAME", "")
BRIDGE_CONTAINER = os.environ.get("BRIDGE_CONTAINER", "presence-bridge")
JDBC_CONTAINER = os.environ.get("JDBC_CONTAINER", "presence-oracle-jdbc")
SIDECAR_URL = os.environ.get("SIDECAR_IN", "http://127.0.0.1:8086")
PW_ENV = os.environ.get("PW_ENV", "ORACLE_PASSWORD_HHC")
LIMIT = int(os.environ.get("ORACLE_LIMIT", "30"))


def _get_password() -> str:
    out = subprocess.run(  # noqa: S603
        ["docker", "exec", BRIDGE_CONTAINER, "printenv", PW_ENV],  # noqa: S607
        capture_output=True, text=True, check=False,
    )
    return out.stdout.strip()


WAN_IFACE = os.environ.get("WAN_IFACE", "wlan0")


def _get_ssid() -> str:
    # dual-WiFi構成ではwlan1が常時presence-hub AP(子Pi向け)として「active」に
    # 見えるため、`nmcli dev wifi`の先頭yes行を拾うと誤検出する。工場網/自宅網は
    # wlan0固定なので iwgetid でwlan0のESSIDだけを見る。
    out = subprocess.run(  # noqa: S603
        ["iwgetid", "-r", WAN_IFACE],  # noqa: S607
        capture_output=True, text=True, check=False,
    )
    ssid = out.stdout.strip()
    return ssid or "(不明)"


def _mqtt_log_path() -> str:
    return os.environ.get(
        "PIPELINE_MQTT_LOG",
        os.path.expanduser("~/projects/presence-logger/logs/pipeline-mqtt.log"),
    )


def _repo_dir() -> Path:
    """この監視は ~/Desktop へコピーされて動くので、リポジトリの場所は環境から受け取る。"""
    return Path(os.environ.get("PRESENCE_REPO") or "~/projects/presence-logger").expanduser()


def _hub_names() -> list[str]:
    """ハブ自身の名前。これは「外した子」にならない(自分のカメラ検知を隠さない)。"""
    names = {socket.gethostname()}
    names.update(n for n in os.environ.get("HUB_DEVICE_IDS", "").split(",") if n.strip())
    return sorted(names)


def _fleet_paths() -> tuple[str, str]:
    repo = _repo_dir()
    inventory = os.environ.get("FLEET_INVENTORY") or str(repo / "fleet" / "children.conf")
    hidden = os.environ.get("FLEET_HIDDEN") or str(repo / "fleet" / "hidden_children.json")
    return inventory, hidden


def build_hidden_loader() -> HiddenLoader:
    inventory, hidden = _fleet_paths()
    return HiddenLoader(inventory, hidden, _hub_names())


def build_hidden_manager() -> HiddenManager:
    inventory, hidden = _fleet_paths()
    return HiddenManager(inventory, hidden, _hub_names())


def main() -> int:
    if not PROFILE_NAME:
        raise SystemExit(
            "PROFILE_NAME が未設定です。pipeline-monitor.sh から起動するか、"
            "工場WiFiの名前を PROFILE_NAME=<SSID> で指定してください(site.env の FACTORY_SSID)。")
    deps = Deps(
        tail=MqttTail(MQTT_HOST, MQTT_PORT, file_log=MqttFileLog(_mqtt_log_path())),
        inbox=RecordInboxReader(INBOX_DB, bridge_container=BRIDGE_CONTAINER),
        oracle=OracleRecentReader(JDBC_CONTAINER, SIDECAR_URL),
        oracle_query_loader=lambda: load_oracle_query(PROFILES_YAML, PROFILE_NAME, LIMIT),
        password_getter=_get_password,
        ssid_getter=_get_ssid,
        expected_ssid=PROFILE_NAME,
        hidden_loader=build_hidden_loader(),
        hidden_manager=build_hidden_manager(),
    )
    curses.wrapper(run, deps)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
