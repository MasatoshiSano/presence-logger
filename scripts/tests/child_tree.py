"""子Pi の rootfs を模した疑似ツリーを tmp_path に作るヘルパ。

実機の /home/pi・SD・bridge inbox には触れない。child_reset のテストはすべてこの木で行う。
消す対象(R1〜R4)と消さない対象(K1〜K12)は plan(scripts/ の child-reset 計画 §1.3)の ID と対応。
"""
from __future__ import annotations

import hashlib
import importlib.util
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

from scripts.tests.shellhelp import REPO_ROOT

FIXED_NS = 1_700_000_000 * 1_000_000_000  # 「触っていない」を mtime で見分けるための固定時刻
SEND_LOG_NAME = "T1_10-42-0-5_20261018.csv"
PSK_MARK = "SECRET-PSK-DO-NOT-LEAK"
PASSWORD_MARK = "mqtt-pass-keep-me"

# 消さない対象。キーは child_reset.KEEP_IDS の ID。値はファイルでもディレクトリでもよい。
KEEP_BY_ID = {
    "K1": ["etc/hostname", "etc/hosts"],
    "K2": ["home/pi/id_names_config.json", "home/pi/id_names_config.json.clone-backup"],
    "K3": [
        "home/pi/status_code_config.json", "home/pi/model_config.json",
        "home/pi/save_config.json", "home/pi/threshold_config.json",
        "home/pi/recognition_config.json", "home/pi/crop_config.json",
        "home/pi/signal_regions.json",
    ],
    "K4": ["home/pi/send_target_config.json"],
    "K5": ["home/pi/object_detection", "home/pi/signal_tower"],
    "K6": ["etc/NetworkManager/system-connections"],
    "K7": ["home/pi/.ssh"],
    "K8": [
        "etc/systemd/system/child-csv-to-mqtt.service",
        "etc/systemd/system/child-csv-to-mqtt.service.d",
    ],
    "K9": [
        "home/pi/Picamera.py", "home/pi/web_server.py", "home/pi/child-csv-to-mqtt.py",
        "home/pi/index.html", "home/pi/.deploy-backups",
    ],
    "K10": ["home/pi/sent"],
    "K11": ["home/pi/logs", "home/pi/images", "home/pi/raw_images"],
    "K12": ["tmp/model_status.json"],
}
# ID の無い「残す」: outbox の *.csv 以外は読まれないので触らない
EXTRA_KEEP = ["home/pi/outbox/note.txt"]
KEEP = [p for paths in KEEP_BY_ID.values() for p in paths] + EXTRA_KEEP


def _write(root: Path, rel: str, text: str | bytes = "x\n") -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        p.write_bytes(text)
    else:
        p.write_text(text, encoding="utf-8")
    return p


def _load_schema() -> str:
    spec = importlib.util.spec_from_file_location(
        "child_ack_delivery", REPO_ROOT / "child" / "ack_delivery.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclass が自分のモジュールを引くため
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop(spec.name, None)
    return mod.SCHEMA


def make_ack_db(path: Path, *, pending: int = 2, acked: int = 1) -> None:
    """本物の sqlite(ack_delivery の SCHEMA)+ 実際に使われた WAL/SHM を作る。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    work = path.parent / ".ackdb-work"
    work.mkdir()
    try:
        conn = sqlite3.connect(work / "ack.db")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA wal_autocheckpoint = 0")
        conn.executescript(_load_schema())
        for i in range(pending):
            conn.execute(
                "INSERT INTO delivery(destination, event_id, mk_date, payload, status) "
                "VALUES ('10.42.0.1:1883/presence/record', ?, '20261018120000', '{}', 'pending')",
                (f"p{i}",),
            )
        for i in range(acked):
            conn.execute(
                "INSERT INTO delivery(destination, event_id, mk_date, payload, status, acked_at) "
                "VALUES ('10.42.0.1:1883/presence/record', ?, '20261018120000', '{}', "
                "'acked', 'now')",
                (f"a{i}",),
            )
        conn.commit()
        # 接続を開けたまま(WAL を残したまま)コピーする
        for n in ("ack.db", "ack.db-wal", "ack.db-shm"):
            if (work / n).exists():
                shutil.copyfile(work / n, path.parent / n)
        conn.close()
    finally:
        shutil.rmtree(work, ignore_errors=True)


def make_child_tree(
    tmp_path: Path,
    *,
    outbox: bool = True,
    nacked: bool = True,
    ackdb_pending: int | None = 2,
    send_logs: bool = True,
    name: str = "rootfs",
) -> Path:
    """tmp_path/<name> に疑似の子を作って root を返す。mtime は固定時刻にそろえる。"""
    root = tmp_path / name
    home = root / "home" / "pi"
    home.mkdir(parents=True)
    _write(root, "home/pi/id_names_config.json", '{"id_names":{"1":["H","T","1"]}}\n')
    _write(root, "home/pi/id_names_config.json.clone-backup", '{"id_names":{}}\n')
    for n in ("status_code_config", "model_config", "save_config", "threshold_config",
              "recognition_config", "crop_config"):
        _write(root, f"home/pi/{n}.json", f'{{"{n}": 1}}\n')
    _write(root, "home/pi/signal_regions.json", "{}\n")
    _write(root, "home/pi/send_target_config.json",
           f'{{"host": "10.42.0.1", "password": "{PASSWORD_MARK}"}}\n')
    _write(root, "home/pi/object_detection/network.rpk", b"\x00model")
    _write(root, "home/pi/signal_tower/network.rpk", b"\x00model2")
    _write(root, "home/pi/signal_tower/labels.txt", "a\nb\n")
    # ssh-keygen が読めるダミーの公開鍵(authorized_keys の読み戻し検証を通すため)
    hub_key = (
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqn"
        "kVzrm0SdG6UOoFKLy+9YVJVGGDwGNIC2k3rJSq hub"
    )
    _write(root, "home/pi/.ssh/authorized_keys", hub_key + "\n")
    for n in ("Picamera.py", "web_server.py", "child-csv-to-mqtt.py", "index.html"):
        _write(root, f"home/pi/{n}", "# code\n")
    _write(root, "home/pi/.deploy-backups/20261001/Picamera.py", "# old\n")
    _write(root, "home/pi/sent/old.csv", "20261001120000,H,T,1,1\n")
    _write(root, "home/pi/logs/x.csv", "20261018120000,H,T,1,1\n")
    _write(root, "home/pi/images/x.jpg", b"\xff\xd8jpeg")
    _write(root, "home/pi/raw_images/y.jpg", b"\xff\xd8jpeg")
    _write(root, "tmp/model_status.json", "{}\n")
    _write(root, "etc/hostname", "zero2\n")
    _write(root, "etc/hosts", "127.0.0.1\tlocalhost\n127.0.1.1\tzero2\n")
    _write(
        root,
        "etc/NetworkManager/system-connections/presence-hub-join.nmconnection",
        f"[connection]\nid=presence-hub-join\n[wifi-security]\npsk={PSK_MARK}\n",
    )
    _write(
        root,
        "etc/systemd/system/child-csv-to-mqtt.service",
        "[Service]\nUser=pi\nWorkingDirectory=/home/pi\n"
        "ExecStart=/usr/bin/python3 /home/pi/child-csv-to-mqtt.py\n",
    )
    _write(
        root,
        "etc/systemd/system/child-csv-to-mqtt.service.d/10-hub-gw.conf",
        "[Service]\nEnvironment=MQTT_HOST=10.42.1.1\n",
    )
    if outbox:
        _write(root, "home/pi/outbox/a.csv",
               "20261018120000,H,T,1,1\n20261018120001,H,T,1,2\n20261018120002,H,T,1,1\n")
        _write(root, "home/pi/outbox/note.txt", "memo\n")
    if nacked:
        _write(root, "home/pi/nacked/x.csv", "20261018120000,H,T,1,9\n")
        _write(root, "home/pi/nacked/x.csv.nack.jsonl", '{"reason":"bad"}\n')
    if ackdb_pending is not None:
        make_ack_db(home / "ack.db", pending=ackdb_pending)
    if send_logs:
        # 完全 5 行 + 改行なしの書きかけ 1 行。カーソルは 2 → 未送信は 3 行
        _write(root, f"home/pi/send_logs/{SEND_LOG_NAME}",
               "".join(f"2026101812000{i},H,T,1,{i}\n" for i in range(5)) + "20261018120009,H,T")
        _write(root, "home/pi/send_target_state.json",
               f'{{"sent_lines": {{"{SEND_LOG_NAME}": 2}}}}')
    stamp(root)
    return root


def stamp(root: Path) -> None:
    """全ファイル・ディレクトリの mtime を固定時刻にそろえる。"""
    for dp, dns, fns in os.walk(root, followlinks=False):
        for n in fns + dns:
            p = os.path.join(dp, n)
            if not os.path.islink(p):
                os.utime(p, ns=(FIXED_NS, FIXED_NS))


def _file_sig(p: Path):
    st = p.lstat()
    h = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() and not p.is_symlink() else ""
    return (h, st.st_mtime_ns, st.st_mode, st.st_uid)


def snapshot(root: Path, keep_paths) -> dict:
    """各パスの (sha256, mtime_ns, mode, uid)。ディレクトリは中のファイルすべて。"""
    out: dict = {}
    for rel in keep_paths:
        p = root / rel
        if not p.exists() and not p.is_symlink():
            out[rel] = None
        elif p.is_dir() and not p.is_symlink():
            for dp, _dns, fns in os.walk(p):
                for n in fns:
                    q = Path(dp) / n
                    out[str(q.relative_to(root))] = _file_sig(q)
        else:
            out[rel] = _file_sig(p)
    return out


def tree_signature(root: Path) -> dict:
    """木全体(ファイル内容・mtime・mode・ディレクトリ構成)。plan が何も変えないことの確認用。"""
    out: dict = {}
    for dp, dns, fns in os.walk(root):
        for n in fns:
            q = Path(dp) / n
            out[str(q.relative_to(root))] = _file_sig(q)
        for n in dns:
            q = Path(dp) / n
            st = q.lstat()
            out[str(q.relative_to(root)) + "/"] = (st.st_mtime_ns, st.st_mode)
    return out


class FakeChildHost:
    """SSH の向こうの子を模す。child_reset.py は本物を、疑似ツリー(tmp_path)に対して動かす。

    ssh の argv を渡すと、中身(旧親経由の入れ子 ssh でも直接でも)が子のリセット関連の
    コマンドなら実行して標準出力を返す。それ以外は None(呼び出し側の他の処理へ回す)。
    本物の ssh・実機には触れない。
    """

    def __init__(self, root: Path | None = None, *, stop_fails: bool = False, start_fails: bool = False,  # noqa: E501
                 regrow: bool = False, truncate: tuple = (), services: str = "active"):
        self.root = root
        self.stop_fails = stop_fails
        self.start_fails = start_fails
        self.regrow = regrow  # apply の直後に、生きている書き手が outbox へ書き戻す
        self.truncate = set(truncate)  # この操作の出力は途中で切れる(番兵が最終行に来ない)
        self.states = {"picamera": services, "web_server": services,
                       "child-csv-to-mqtt": services}
        self.calls: list[tuple[str, str]] = []
        self.stdin_seen: list[str] = []

    def _states(self) -> str:
        return "".join(f"SERVICE_STATE={u}={s}\n" for u, s in self.states.items())

    @staticmethod
    def inner(cmd: list[str]) -> str:
        remote = cmd[-1] if cmd else ""
        if remote.startswith("ssh "):
            return shlex.split(remote)[-1]
        return remote

    def handle_cmd(self, cmd: list[str], input_text: str | None = None) -> str | None:
        return self.handle(self.inner(cmd), input_text)

    def handle(self, inner: str, input_text: str | None = None) -> str | None:
        if inner.startswith("python3 - "):
            parts = inner.split()
            action = parts[2]
            if action not in ("plan", "apply", "verify"):
                return None
            if self.root is None:  # 既存テスト用: 何も溜まっていない子として成功を返す
                self.calls.append((action, inner))
                self.stdin_seen.append(input_text or "")
                out = {
                    "plan": "TOTAL=0\nCHILD_RESET_PLAN_OK\n",
                    "apply": "TOTAL=0\nCHILD_RESET_APPLIED\n",
                    "verify": "REMAINING=0\nTOTAL=0\nCHILD_RESET_VERIFIED\n",
                }[action]
                if action in self.truncate:
                    out = out.rstrip("\n").rsplit("\n", 1)[0] + "\n"
                return out
            extra = [p for p in parts[3:] if p not in ("--live",)]
            # --root / → 疑似ツリー。--live は外す(`/` 以外では拒否されるため)
            argv, skip = [], False
            for tok in extra:
                if skip:
                    argv.append(str(self.root))
                    skip = False
                else:
                    argv.append(tok)
                    skip = tok == "--root"
            self.calls.append((action, inner))
            self.stdin_seen.append(input_text or "")
            env = dict(os.environ)
            env.setdefault("CHILD_RESET_TEST_JAIL", str(self.root.parent))
            r = subprocess.run(  # noqa: S603 (fixed argv)
                [sys.executable, "-", action, *argv],
                input=input_text, capture_output=True, text=True, env=env, check=False,
            )
            if action == "apply" and self.regrow:
                (self.root / "home" / "pi" / "outbox").mkdir(exist_ok=True)
                (self.root / "home" / "pi" / "outbox" / "late.csv").write_text(
                    "20261018130000,H,T,1,1\n", encoding="utf-8")
            out = r.stdout
            if action in self.truncate:
                out = out.rstrip("\n").rsplit("\n", 1)[0] + "\n"
            return out
        if "systemctl stop picamera" in inner:
            self.calls.append(("stop", inner))
            if not self.stop_fails:
                self.states = {u: "inactive" for u in self.states}
            return self._states()
        if "systemctl start picamera" in inner:
            self.calls.append(("start", inner))
            if not self.start_fails:
                self.states = {u: "active" for u in self.states}
            return self._states()
        return None

    def kinds(self) -> list[str]:
        return [k for k, _ in self.calls]
