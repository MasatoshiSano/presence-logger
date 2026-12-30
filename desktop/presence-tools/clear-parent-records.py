#!/usr/bin/env python3
# ruff: noqa: T201  # Interactive maintenance command
"""Reset only this parent hub's MQTT volatile state and SQLite record tables."""

from __future__ import annotations

import argparse
import contextlib
import os
import sqlite3
import subprocess
import tempfile
from pathlib import Path

DATA_DIR = Path("/var/lib/presence-logger")
CONFIG_DIR = Path("/etc/presence-logger")
TABLES = {"inbox", "record_inbox", "pending_events"}
SERVICES = {
    "presence-mosquitto": "mosquitto",
    "presence-bridge": "bridge",
    "presence-detector": "detector",
    "presence-oracle-jdbc": "oracle-jdbc",
}


def database_paths(config_dir=CONFIG_DIR, data_dir=DATA_DIR):
    import yaml

    bridge = yaml.safe_load((config_dir / "bridge.yaml").read_text())
    pairs = [
        (Path(bridge["buffer"]["path"]), "inbox"),
        (
            Path(
                bridge.get("record", {}).get("buffer_path", str(data_dir / "bridge_record_buf.db"))
            ),
            "record_inbox",
        ),
    ]
    detector = config_dir / "detector.yaml"
    if detector.exists():
        config = yaml.safe_load(detector.read_text())
        pairs.append((Path(config["buffer"]["path"]), "pending_events"))
    else:
        pairs.append((data_dir / "detector_buf.db", "pending_events"))
    for path, table in pairs:
        if not path.resolve().is_relative_to(data_dir.resolve()) or table not in TABLES:
            raise ValueError("SQLite path or table outside Presence Logger: " + str(path))
    return pairs


def precheck_sqlite(pairs):
    for path, table in pairs:
        if table not in TABLES:
            raise ValueError("unsupported SQLite table")
        if path.exists():
            with contextlib.closing(
                sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
            ) as conn:
                if not conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
                ).fetchone():
                    raise ValueError(f"missing expected table {table} in {path}")


def clear_sqlite(pairs):
    """Precheck every existing table; keep temporary rollback copies until all commits succeed."""
    counts = {}
    with (
        tempfile.TemporaryDirectory(prefix="presence-reset-") as backups,
        contextlib.ExitStack() as stack,
    ):
        connections = {}
        for path, table in pairs:
            if table not in TABLES:
                raise ValueError("unsupported SQLite table")
            if not path.exists():
                continue
            if path not in connections:
                conn = stack.enter_context(contextlib.closing(sqlite3.connect(path, timeout=5)))
                backup = stack.enter_context(
                    contextlib.closing(sqlite3.connect(Path(backups) / str(len(connections))))
                )
                conn.backup(backup)
                connections[path] = (conn, backup)
            conn, _ = connections[path]
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone()
            if not exists:
                raise ValueError(f"missing expected table {table} in {path}")
        try:
            for conn, _ in connections.values():
                conn.execute("BEGIN IMMEDIATE")
            for path, table in pairs:
                if path not in connections:
                    continue
                conn, _ = connections[path]
                counts[table] = conn.execute(f"DELETE FROM {table}").rowcount  # noqa: S608 (table allowlisted)
            for conn, _ in connections.values():
                conn.commit()
            for path, table in pairs:
                if path in connections:
                    conn, _ = connections[path]
                    if conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] != 0:  # noqa: S608
                        raise RuntimeError(f"reset verification failed: {table}")
        except BaseException:
            for conn, backup in connections.values():
                conn.rollback()
                backup.backup(conn)
            raise
    return counts


def command(*args, check=True):
    return subprocess.run(args, check=check, text=True, capture_output=True)  # noqa: S603


def active(unit):
    return command("systemctl", "is-active", "--quiet", unit, check=False).returncode == 0


def running():
    return (
        set(command("docker", "ps", "--format", "{{.Names}}").stdout.splitlines()) & SERVICES.keys()
    )


def reset_hub(repo):
    pairs = database_paths()
    settings = (repo / "docker/mosquitto/mosquitto.conf").read_text().splitlines()
    persistence = [line.split() for line in settings if line.strip().startswith("persistence ")]
    if persistence != [["persistence", "false"]]:
        raise RuntimeError(
            "MQTT persistence is not the known volatile configuration; reset stopped"
        )
    unit = "presence-logger.service"
    auxiliaries = (
        "presence-factory-autoconnect.service",
        "presence-logger-recovery.timer",
        "presence-logger-recovery.service",
    )
    precheck_sqlite(pairs)

    def state(name):
        return command(
            "systemctl", "show", "-p", "ActiveState", "--value", name, check=False
        ).stdout.strip()

    states = {name: state(name) for name in (unit, *auxiliaries)}
    if any(value in ("activating", "deactivating", "reloading") for value in states.values()):
        raise RuntimeError("起動・停止処理中です。完了後に削除を実行してください。")
    was_active = states[unit] == "active"
    was_running = running()
    aux_active = [name for name in auxiliaries if states[name] == "active"]
    try:
        # Only the installed stack's recovery actors are quiesced. Stop failed units too,
        # because a failed oneshot can have a restart scheduled.
        for name in auxiliaries:
            if states[name] and states[name] != "inactive":
                command("systemctl", "stop", name)
        if states[unit] and states[unit] != "inactive":
            command("systemctl", "stop", unit)
        if any(state(name) not in ("", "inactive", "failed") for name in (unit, *auxiliaries)):
            raise RuntimeError("サービス停止確認に失敗しました")
        current = running()
        if current:
            command("docker", "stop", *sorted(current))
        if running():
            raise RuntimeError("record-writing containers still running")
        counts = clear_sqlite(pairs)
        print("SQLite 削除件数:", counts)
        print("Mosquitto のメモリ上の受信・保持記録は停止により消去されました。")
    finally:
        restore_errors = []

        def restore(*args):
            proc = command(*args, check=False)
            if proc.returncode:
                restore_errors.append(" ".join(args))

        if was_active:
            restore("systemctl", "start", unit)
        for name in sorted(was_running - running()):
            restore(
                "docker",
                "compose",
                "--project-directory",
                str(repo),
                "up",
                "-d",
                "--no-deps",
                SERVICES[name],
            )
        for name in aux_active:
            if name != "presence-logger-recovery.service" and not active(name):
                restore("systemctl", "start", name)
        if restore_errors:
            raise RuntimeError("復旧できないサービス: " + ", ".join(restore_errors))
    print("完了。Oracle や子機の記録にはこの操作で書込み・削除を行いません。")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--confirmed", action="store_true")
    parser.add_argument("--repo", type=Path, required=True)
    args = parser.parse_args()
    if not args.confirmed or os.geteuid() != 0:
        parser.error("明示確認・root権限が必要です")
    reset_hub(args.repo.resolve())


if __name__ == "__main__":
    main()
