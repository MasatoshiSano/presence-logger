# ruff: noqa: T201
"""子Pi の滞留データ(未送信の記録)を全部リセットする。標準ライブラリだけの単一ファイル。

子Pi を別の親へ付け替える/子SDを更新するとき、旧拠点の未送信の記録が新しい親へ流れないよう、
送り元を空にする。ハブの AP_GW_IP は既定で全ハブ 10.42.0.1 なので、子の送信台帳の宛先キー
("{MQTT_HOST}:{PORT}/{TOPIC}")は旧親と新親で同じになり、Wi-Fi が切り替わった瞬間に旧拠点の
未送信が新拠点の Oracle へ流れる。ここで消す。

  plan    何も変えずに件数を数える
  apply   消す / カーソルを進める
  verify  apply とは別プロセスで再走査し、残りが 0 のときだけ成功

動く場所は2つ。SD 経路はハブ上で `--root <rootfs のマウント先>`、SSH 経路は子の上で
`python3 - apply --root / --live`(この本文を標準入力で流す。子には何も置かない)。

出力は 1 行 1 項目の KEY=VALUE と、最終行の番兵(CHILD_RESET_PLAN_OK / _APPLIED / _VERIFIED)。
呼び出し側は番兵が無ければ失敗とみなす(ssh は終了コードを運ばないことがある)。

終了コード: 0 OK / 2 子の rootfs でない / 3 想定外の構造・設定 / 4 I/O エラー /
5 verify で残りあり / 64 使い方の誤り / 97 テスト用の柵違反 / 98 `/` に --live が無い
(または --live なのに `/` でない)。

消すもの(すべて /home/pi 配下):
  R1 outbox/*.csv        R2 ack.db と -wal -shm -journal       R3 nacked/ 直下のファイル
  R4 send_logs/*.csv の未送信行(既定: カーソルを進めて送信済み扱い。ファイルは残す)
消さないもの: ホスト名(device_id = MQTT client_id)、局番号、各種設定、モデル、Wi-Fi、鍵、
  sent/、logs/ images/ ほか(event_id と現場の調整を壊さないため)。通常の deploy では呼ばない。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import tempfile

# 消す(R)/ 消さない(K)対象の ID。表示の定義(scripts/lib/choice_effects.py)とテストが参照する。
# R は do_apply が実際に触る対象と一対一。K は触らないと保証する対象。
RESET_IDS = {
    "R1": "outbox/*.csv",
    "R2": "ack.db / ack.db-wal / ack.db-shm / ack.db-journal",
    "R3": "nacked/ 直下のファイル",
    "R4": "send_logs/*.csv の未送信行(カーソルを進める。ファイルは残す)",
}
KEEP_IDS = {
    "K1": "etc/hostname, etc/hosts(device_id = MQTT client_id)",
    "K2": "id_names_config.json(局番号)",
    "K3": "判定・カメラの設定 json 一式",
    "K4": "send_target_config.json(送り先。host は別工程が揃える)",
    "K5": "object_detection/ signal_tower/(モデル)",
    "K6": "etc/NetworkManager/system-connections/(Wi-Fi)",
    "K7": ".ssh/(管理用の鍵)",
    "K8": "etc/systemd/system/ の unit と drop-in",
    "K9": "プログラム本体と .deploy-backups/",
    "K10": "sent/(ACK済みの控え)",
    "K11": "logs/ images/ raw_images/",
    "K12": "/tmp/model_status.json",  # noqa: S108 (子の上の一時ファイル名を説明するだけ。作らない)
}

SENTINEL_PLAN = "CHILD_RESET_PLAN_OK"
SENTINEL_APPLIED = "CHILD_RESET_APPLIED"
SENTINEL_VERIFIED = "CHILD_RESET_VERIFIED"

EXIT_NOT_CHILD = 2
EXIT_UNEXPECTED = 3
EXIT_IO = 4
EXIT_REMAINING = 5
EXIT_USAGE = 64
EXIT_JAIL = 97
EXIT_LIVE = 98

# 実機のテストを実機データに向けないための柵。設定すると、その下にある root しか受け付けない。
JAIL_ENV = "CHILD_RESET_TEST_JAIL"

HOME_PARTS = ("home", "pi")
ACK_DB_NAMES = ("ack.db", "ack.db-wal", "ack.db-shm", "ack.db-journal")
# 先に WAL/journal、最後に本体(途中で落ちて再実行しても、残った WAL が新しい DB を壊さない)
ACK_DB_DELETE_ORDER = ("ack.db-journal", "ack.db-wal", "ack.db-shm", "ack.db")
STATE_NAME = "send_target_state.json"
UNIT_NAME = "child-csv-to-mqtt.service"
_HOME_OK = ("/home/pi", "/home/pi/", "~")
_OVERRIDE_RE = re.compile(r"\b(WATCH_DIR|ACK_DB|NACKED_DIR)\b")


class Abort(Exception):  # noqa: N818 (中断の合図。エラー名にしない)
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # argparse の既定 exit 2 は「子でない」と衝突する
        raise Abort(EXIT_USAGE, message)


# --- 安全な走査 ----------------------------------------------------------------------


def _rel(root: str, path: str) -> str:
    return os.path.relpath(path, root)


def _lstat(path: str):
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as e:
        raise Abort(EXIT_IO, f"{path} を調べられません: {e}") from e


def _walk_dirs(root: str, parts) -> str | None:
    """root/parts… の全階層が実ディレクトリならそのパス。無ければ None。

    リンクや非ディレクトリがあれば Abort(3)。SD 経路は root 権限で動くので、rootfs の中の
    絶対パスのリンクはハブ自身のファイルを指す。辿らないことが必須の防御になる。"""
    cur = root
    for p in parts:
        cur = os.path.join(cur, p)
        st = _lstat(cur)
        if st is None:
            return None
        if not stat.S_ISDIR(st.st_mode):
            raise Abort(
                EXIT_UNEXPECTED,
                f"{_rel(root, cur)} がディレクトリではありません(リンクの可能性があるので辿りません)",  # noqa: E501
            )
    return cur


def _check_name(root: str, path: str) -> None:
    name = os.path.basename(path)
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise Abort(EXIT_UNEXPECTED, f"{_rel(root, path)} のファイル名に制御文字があります")


def _regular(root: str, path: str):
    """通常ファイルなら lstat。無ければ None。リンク・特殊ファイル・ディレクトリは Abort(3)。"""
    st = _lstat(path)
    if st is None:
        return None
    _check_name(root, path)
    if not stat.S_ISREG(st.st_mode):
        raise Abort(
            EXIT_UNEXPECTED,
            f"{_rel(root, path)} が通常ファイルではありません(リンクや特殊ファイルは触りません)",
        )
    return st


def _list(root: str, d: str):
    try:
        return sorted(os.listdir(d))
    except OSError as e:
        raise Abort(EXIT_IO, f"{_rel(root, d)} を読めません: {e}") from e


def _count_lines(path: str) -> int:
    """表示用の行数(最後の改行なしの行も 1 行と数える)。"""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        raise Abort(EXIT_IO, f"{path} を読めません: {e}") from e
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


# --- カメラ内蔵送信(child/web_server.py)と同じ規則 ------------------------------------


def _read_complete_lines(filepath: str):
    """web_server._read_complete_lines と同じ。末尾が改行で終わる完全な行だけ。"""
    try:
        with open(filepath, encoding="utf-8") as f:
            content = f.read()
    except (OSError, ValueError) as exc:
        raise Abort(EXIT_IO, f"{filepath} を読めません: {exc}") from exc
    if not content:
        return []
    return content.split("\n")[:-1]


def _load_send_state(path: str):
    """web_server.load_send_state と同じ。読めなければ空。"""
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f) or {}
            result = {}
            for k, v in (data.get("sent_lines", {}) or {}).items():
                try:
                    result[str(k)] = int(v)
                except (ValueError, TypeError):
                    pass
            return result
        except Exception:  # noqa: S110 (読めない台帳は「未完了は確認できない」として扱う)
            pass
    return {}


# --- 走査 ----------------------------------------------------------------------------


class Scan:
    """子の rootfs を調べた結果。plan / apply / verify が共通で使う。"""

    def __init__(self, root: str) -> None:
        self.root = root
        self.home = ""
        self.outbox: list[tuple[str, int]] = []  # (絶対パス, 行数)
        self.outbox_other = 0
        self.ackdb: list[tuple[str, int]] = []  # (絶対パス, サイズ) ※削除順
        self.ackdb_pending: int | None = 0
        self.nacked: list[tuple[str, int]] = []
        self.sendlogs: list[tuple[str, int, int]] = []  # (絶対パス, 完全行数, 未送信行数)
        self.state_path = ""
        self.state_exists = False
        self.sendlog_dir_exists = False

    @property
    def sendlog_pending(self) -> int:
        return sum(p for _, _, p in self.sendlogs)

    @property
    def total(self) -> int:
        """消す対象の合計(台帳と outbox は重なるので件数ではなく「0 かどうか」の判定用)。"""
        ack = self.ackdb_pending if self.ackdb_pending is not None else (1 if self.ackdb else 0)
        return len(self.outbox) + len(self.nacked) + self.sendlog_pending + ack

    @property
    def remaining(self) -> int:
        return len(self.outbox) + len(self.nacked) + len(self.ackdb) + self.sendlog_pending


def _check_unit_config(root: str) -> None:
    """実際に読まれる場所と消す場所がずれる設定を見つけたら止める(沈黙の成功を避ける)。"""
    base = os.path.join(root, "etc", "systemd", "system")
    paths = [os.path.join(base, UNIT_NAME)]
    dropin = os.path.join(base, UNIT_NAME[: -len(".service")] + ".service.d")
    dst = _lstat(dropin)
    if dst is not None and stat.S_ISDIR(dst.st_mode):
        paths += [os.path.join(dropin, n) for n in _list(root, dropin) if n.endswith(".conf")]
    for p in paths:
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                lines = f.read().splitlines()
        except FileNotFoundError:
            continue
        except OSError as e:
            raise Abort(EXIT_IO, f"{_rel(root, p)} を読めません: {e}") from e
        for raw in lines:
            line = raw.strip()
            if not line or line[0] in "#;":
                continue
            if _OVERRIDE_RE.search(line):
                raise Abort(
                    EXIT_UNEXPECTED,
                    f"{_rel(root, p)} が WATCH_DIR / ACK_DB / NACKED_DIR を上書きしています。"
                    "消す場所と実際に読まれる場所がずれるので止めます",
                )
            key, _, val = line.partition("=")
            key = key.strip()
            if key == "EnvironmentFile":
                raise Abort(
                    EXIT_UNEXPECTED,
                    f"{_rel(root, p)} が EnvironmentFile を使っています。"
                    "中身を確認できないので止めます",
                )
            if key == "WorkingDirectory" and val.strip() not in _HOME_OK:
                raise Abort(
                    EXIT_UNEXPECTED,
                    f"{_rel(root, p)} の WorkingDirectory が /home/pi ではありません。"
                    "消す場所がずれるので止めます",
                )


def _ack_pending(files, tmp_parent: str | None = None) -> int | None:
    """台帳の pending 件数。元の WAL を触らないよう、一式を一時ディレクトリへコピーして読む。"""
    names = {os.path.basename(p): p for p, _ in files}
    if "ack.db" not in names:
        return None if names else 0
    tmp = tempfile.mkdtemp(prefix="child-reset-ack-", dir=tmp_parent)
    try:
        for n, p in names.items():
            shutil.copyfile(p, os.path.join(tmp, n))
        conn = sqlite3.connect(os.path.join(tmp, "ack.db"))
        try:
            row = conn.execute("SELECT COUNT(*) FROM delivery WHERE status = 'pending'").fetchone()
        finally:
            conn.close()
        return int(row[0])
    except Exception:
        return None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def scan(root: str) -> Scan:
    s = Scan(root)
    home = _walk_dirs(root, HOME_PARTS)
    if home is None:
        raise Abort(EXIT_NOT_CHILD, "子Piのrootfsではありません(home/pi が無い)")
    s.home = home
    if _lstat(os.path.join(home, "id_names_config.json")) is None:
        raise Abort(EXIT_NOT_CHILD, "子Piのrootfsではありません(id_names_config.json が無い)")
    if os.path.lexists(os.path.join(root, "etc", "presence-logger", "profiles.yaml")):
        raise Abort(EXIT_NOT_CHILD, "これはハブの rootfs です(子Piではありません)")
    _check_unit_config(root)

    # R1 outbox
    ob = _walk_dirs(root, HOME_PARTS + ("outbox",))
    if ob is not None:
        for name in _list(root, ob):
            p = os.path.join(ob, name)
            if name.endswith(".csv"):
                _regular(root, p)
                s.outbox.append((p, _count_lines(p)))
            else:
                s.outbox_other += 1

    # R3 nacked(直下の通常ファイルだけ。サブディレクトリ・リンクは想定外)
    nk = _walk_dirs(root, HOME_PARTS + ("nacked",))
    if nk is not None:
        for name in _list(root, nk):
            p = os.path.join(nk, name)
            st = _regular(root, p)
            s.nacked.append((p, st.st_size))

    # R2 台帳(削除順に並べる)
    for name in ACK_DB_DELETE_ORDER:
        p = os.path.join(home, name)
        st = _regular(root, p)
        if st is not None:
            s.ackdb.append((p, st.st_size))
    s.ackdb_pending = _ack_pending(s.ackdb)

    # R4 send_logs と カーソル
    s.state_path = os.path.join(home, STATE_NAME)
    s.state_exists = _regular(root, s.state_path) is not None
    sl = _walk_dirs(root, HOME_PARTS + ("send_logs",))
    if sl is not None:
        s.sendlog_dir_exists = True
        try:
            with open(s.state_path, encoding="utf-8") as history_file:
                history = json.load(history_file)
        except FileNotFoundError:
            history = {}
        except (OSError, ValueError) as exc:
            raise Abort(EXIT_IO, f"配送履歴を読めません: {exc}") from exc
        if not isinstance(history, dict) or not isinstance(history.get("reset_excluded", {}), dict):
            raise Abort(EXIT_IO, "配送履歴の形式が不正です")
        for name in _list(root, sl):
            # web_server は glob.glob('*.csv') で読む。ドットで始まる名前は対象外。
            if not name.endswith(".csv") or name.startswith("."):
                continue
            p = os.path.join(sl, name)
            _regular(root, p)
            lines = _read_complete_lines(p)
            n = len(lines)
            marker = history.get("reset_excluded", {}).get(name, {})
            if not isinstance(marker, dict):
                raise Abort(EXIT_IO, "リセット除外の形式が不正です")
            count = marker.get("lines", 0)
            if type(count) is not int or count < 0:
                raise Abort(EXIT_IO, "リセット除外の行数が不正です")
            digest = hashlib.sha256(("\n".join(lines[:count]) + "\n").encode()).hexdigest()
            excluded = count if count <= n and marker.get("sha256") == digest else 0
            s.sendlogs.append((p, n, n - excluded))
    return s


# --- 出力 ----------------------------------------------------------------------------


def _items(s: Scan, send_logs: str):
    """(KEY, VALUE) のリストと、FILE 行のリスト。"""
    kv = [
        ("OUTBOX_FILES", len(s.outbox)),
        ("OUTBOX_LINES", sum(n for _, n in s.outbox)),
        ("OUTBOX_OTHER", s.outbox_other),
        ("ACKDB_FILES", len(s.ackdb)),
        ("ACKDB_PENDING", "unknown" if s.ackdb_pending is None else s.ackdb_pending),
        ("NACKED_FILES", len(s.nacked)),
        ("SENDLOG_FILES", len(s.sendlogs)),
        ("SENDLOG_PENDING_LINES", s.sendlog_pending),
        ("SENDLOG_MODE", send_logs),
        ("TOTAL", s.total),
    ]
    files = []
    for p, n in s.outbox:
        files.append((_rel(s.root, p), "delete", n))
    for p, n in s.nacked:
        files.append((_rel(s.root, p), "delete", n))
    for p, n in s.ackdb:
        files.append((_rel(s.root, p), "delete", n))
    for p, _n, pend in s.sendlogs:
        if send_logs == "delete":
            files.append((_rel(s.root, p), "delete", pend))
        elif pend:
            files.append((_rel(s.root, p), "mark-sent", pend))
    return kv, files


def _emit(kv, files, sentinel: str, as_json: bool) -> None:
    if as_json:
        data = {k.lower(): v for k, v in kv}
        data["files"] = [{"path": p, "action": a, "count": n} for p, a, n in files]
        print(json.dumps(data, ensure_ascii=False))
    else:
        for k, v in kv:
            print(f"{k}={v}")
        for p, a, n in files:
            print(f"FILE={p}\t{a}\t{n}")
    print(sentinel)


# --- 操作 ----------------------------------------------------------------------------


def _unlink(path: str) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError as e:
        raise Abort(EXIT_IO, f"{path} を消せません: {e}") from e


def _write_state(s: Scan) -> None:
    """カーソルを各 CSV の完全行数まで進める(web_server.save_send_state と同じ形式)。

    CSV 本体は1バイトも変えない。既存の所有者と権限を保つ。tmp + os.replace。"""
    new = {os.path.basename(p): n for p, n, _ in s.sendlogs}
    excluded = {
        os.path.basename(p): {
            "lines": n,
            "sha256": hashlib.sha256(
                ("\n".join(_read_complete_lines(p)) + "\n").encode()
            ).hexdigest(),
        } for p, n, _ in s.sendlogs
    }
    if s.state_exists:
        st = os.lstat(s.state_path)
        mode, uid, gid = stat.S_IMODE(st.st_mode), st.st_uid, st.st_gid
    else:
        hst = os.stat(s.home)
        mode, uid, gid = 0o644, hst.st_uid, hst.st_gid
    fd, tmp = tempfile.mkstemp(dir=s.home, prefix="." + STATE_NAME + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"sent_lines": new, "reset_excluded": excluded}, f, ensure_ascii=False)
        os.chmod(tmp, mode)
        try:
            os.chown(tmp, uid, gid)
        except OSError:
            pass  # root でない環境(テスト等)。mode は上で揃えた
        os.replace(tmp, s.state_path)
    except OSError as e:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise Abort(EXIT_IO, f"{STATE_NAME} を書けません: {e}") from e


def do_apply(s: Scan, send_logs: str) -> None:
    for p, _ in s.outbox:  # R1
        _unlink(p)
    for p, _ in s.nacked:  # R3
        _unlink(p)
    for p, _ in s.ackdb:  # R2
        _unlink(p)
    if send_logs == "delete":  # R4
        for p, _n, _pend in s.sendlogs:
            _unlink(p)
        if s.state_exists:
            _unlink(s.state_path)
    elif s.sendlog_pending:
        _write_state(s)


# --- 入口 ----------------------------------------------------------------------------


def _check_root(root: str, live: bool) -> str:
    root = os.path.abspath(root)
    is_slash = os.path.normpath(root) == "/"
    if is_slash and not live:
        raise Abort(EXIT_LIVE, "root が / のときは --live が必要です")
    if live and not is_slash:
        raise Abort(EXIT_LIVE, "--live は root が / のときだけ使えます")
    jail = os.environ.get(JAIL_ENV)
    if jail:
        jr = os.path.realpath(jail)
        rr = os.path.realpath(root)
        if live or os.path.commonpath([jr, rr]) != jr:
            raise Abort(EXIT_JAIL, f"{JAIL_ENV} の外(または --live)は拒否します")
    return root


def main(argv=None) -> int:
    ap = _Parser(prog="child_reset.py", description=__doc__.splitlines()[0])
    ap.add_argument("action", choices=["plan", "apply", "verify"])
    ap.add_argument("--root", required=True)
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--send-logs", choices=["mark-sent", "delete"], default="mark-sent")
    ap.add_argument("--json", action="store_true")
    try:
        args = ap.parse_args(sys.argv[1:] if argv is None else argv)
        root = _check_root(args.root, args.live)
        s = scan(root)
        kv, files = _items(s, args.send_logs)
        if args.action == "plan":
            _emit(kv, files, SENTINEL_PLAN, args.json)
            return 0
        if args.action == "apply":
            do_apply(s, args.send_logs)
            _emit(kv, files, SENTINEL_APPLIED, args.json)
            return 0
        # verify は apply の結果ではなく、いま見えるものを数え直す
        kv = [("REMAINING", s.remaining)] + kv
        if s.remaining:
            for k, v in kv:
                print(f"{k}={v}")
            for p, a, n in files:
                print(f"FILE={p}\t{a}\t{n}")
            return EXIT_REMAINING
        _emit(kv, files, SENTINEL_VERIFIED, args.json)
        return 0
    except Abort as e:
        print(f"ERROR={e.message}")
        return e.code


if __name__ == "__main__":
    raise SystemExit(main())
