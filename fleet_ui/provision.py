"""新しい子の登録6工程。

docs/DEPLOY.md の10工程のうち、1(既存確認)は一覧表示そのもの、2(電源投入)は物理作業、
9-10(STA_NO設定と掃除)は本UIの非ゴールなので、ここが担うのは6工程。

対象は必ずIPで指定する。SDカードのコピーで増設すると2台が同名になるため、
ホスト名で指定するとどちらを操作しているか判別できない。
"""
from __future__ import annotations

import re
import shlex
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from fleet_ui import child_reset_remote
from fleet_ui.discovery import current_ap_dev, parse_neigh, run_cmd
from fleet_ui.hostname import validate_hostname
from fleet_ui.send_target import align_send_target, load_ap_gw_ip

# ホスト名として安全な形。sed/printf へ素で埋め込むため、ここを緩めてはいけない。
_SAFE_HOSTNAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?\Z")

INVENTORY = Path("fleet/children.conf")

STEPS: list[tuple[str, str]] = [
    ("stop", "送信を止める"),
    ("blank", "STA_NO を退避して空にする"),
    ("rename", "ホスト名を変更して再起動"),
    ("mdns", "mDNS を正常化"),
    ("hostkey", "host key を登録"),
    ("inventory", "インベントリに追加"),
]


@dataclass(frozen=True)
class StepResult:
    ok: bool
    message: str
    output: str = ""


def _ssh(ip: str, remote: str, runner: Callable[[list[str]], str]) -> str:
    return runner([
        "ssh",
        "-o", "ConnectTimeout=8",
        "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=accept-new",
        f"pi@{ip}",
        remote,
    ])


def _guarded(fn: Callable[[], str], ok_msg: str) -> StepResult:
    """失敗を例外で飛ばさず StepResult に畳む。自動では次へ進ませないため。"""
    try:
        out = fn()
    except Exception as e:  # 外部コマンドの失敗は例外にせず画面へ出す
        return StepResult(ok=False, message=f"失敗: {e}", output="")
    return StepResult(ok=True, message=ok_msg, output=out)


def stop_publisher(ip: str, *, runner: Callable[[list[str]], str] = run_cmd) -> StepResult:
    """工程1: 送信を止める。

    クローンだと MQTT の client_id が既存機と同一になり、ブローカーが
    既存接続を切断するため2台が互いを蹴り合う。まずこれを止める。
    """
    return _guarded(
        lambda: _ssh(ip, "sudo systemctl stop child-csv-to-mqtt.service", runner),
        "送信を停止しました",
    )


def _reset_send(ip: str, runner: Callable[..., str]):
    """子のリセット用の send(このハブから直接 SSH)。標準入力に child_reset.py の本文を流す。

    既定の run_cmd は標準入力を受けられず 10 秒で切れるので、標準入力対応の実行に差し替える。
    受けられない runner に標準入力を黙って落とさせない(空を返す = 番兵が無い = 失敗)。"""
    use = child_reset_remote.run_cmd_stdin if runner is run_cmd else runner

    def send(remote: str, input_text: str | None = None) -> str:
        cmd = [
            "ssh",
            "-o", "ConnectTimeout=8",
            "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=accept-new",
            f"pi@{ip}",
            remote,
        ]
        return child_reset_remote.call_with_stdin(use, cmd, input_text)

    return send


def reset_plan_payload(ip: str, *, runner: Callable[..., str] = run_cmd) -> dict:
    """子の未送信の記録を数えるだけ(何も変えない)。取り込み・クローンの確認表示用。"""
    if not ip or any(c in ip for c in " ;|&$()`<>\"'\\"):
        return child_reset_remote.plan_payload(False, "子の IP が不正です", "")
    step = child_reset_remote.run_plan(_reset_send(ip, runner))
    msg = child_reset_remote.summarize(child_reset_remote.counts_from(step.parsed)) \
        if step.ok else step.message
    return child_reset_remote.plan_payload(step.ok, msg, step.output)


def blank_sta_no(ip: str, *, runner: Callable[[list[str]], str] = run_cmd) -> StepResult:
    """工程2: STA_NO を退避して空にする。

    誤った局番号のまま送信させないため。現場の値が決まるまでは無記録が安全。
    """
    remote = (
        "cp -a ~/id_names_config.json ~/id_names_config.json.clone-backup && "
        "python3 -c \"import json;p='/home/pi/id_names_config.json';"
        "d=json.load(open(p));"
        "json.dump({'id_names':{k:['','',''] for k in d['id_names']}},open(p,'w'))\""
    )
    return _guarded(lambda: _ssh(ip, remote, runner), "STA_NO を空にしました")


def rename_and_reboot(
    ip: str, new_hostname: str, *, runner: Callable[[list[str]], str] = run_cmd
) -> StepResult:
    """工程3: ホスト名を変更して再起動する。

    ホスト名が device_id と MQTT client_id の両方を決める。ここが分かれれば競合は終わる。
    """
    # 呼び出し側の検証に依存せず、この関数自身で不正な値を弾く。
    # new_hostname は sed の置換文字列と printf の中へ *素で* 埋め込まれるため、
    # 引用符やスラッシュが混ざると子の上で任意のコマンドが走る。
    # (例: `x/"; touch /tmp/PWNED; echo "` は sed の二重引用符から抜ける)
    # server.py は validate_hostname で先に弾くが、公開関数として自衛しておく。
    if not _SAFE_HOSTNAME_RE.match(new_hostname):
        return StepResult(
            ok=False,
            message=f"ホスト名に使えない文字が含まれています: {new_hostname!r}",
        )
    q = shlex.quote(new_hostname)
    # /etc/hosts は「127.0.1.1 の行を丸ごと差し替える」形で更新する。
    #
    # 旧ホスト名を使って置換してはいけない。`\b` はハイフンの手前でも単語境界に
    # なるため、旧名 pizero2w の置換が pizero2w-2 の行にも当たり
    # pizero2w-3-2 のように別ホストの行を壊す(ローカルで再現済み)。
    # 127.0.1.1 行はローカルホスト名専用なので、丸ごと置き換えれば旧名に依存せず、
    # set-hostname との順序も問題にならない。
    remote = (
        f"sudo hostnamectl set-hostname {q} && "
        "if grep -q '^127\\.0\\.1\\.1[[:space:]]' /etc/hosts; then "
        f'sudo sed -i "s/^127\\.0\\.1\\.1[[:space:]].*/127.0.1.1\\t{new_hostname}/" /etc/hosts; '
        "else "
        f"printf '127.0.1.1\\t{new_hostname}\\n' | sudo tee -a /etc/hosts >/dev/null; "
        "fi; "
        "sudo reboot"
    )
    return _guarded(lambda: _ssh(ip, remote, runner), f"{new_hostname} へ変更し再起動しました")


def _ssh_alive(ip: str, *, runner: Callable[[list[str]], str] = run_cmd) -> bool:
    """この鍵で SSH が通るか。通れば相手は起動しきっている。"""
    try:
        runner([
            "ssh", "-o", "ConnectTimeout=5", "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=accept-new", f"pi@{ip}", "true",
        ])
    except Exception:
        return False
    return True


def wait_for_return(
    mac: str,
    *,
    timeout_s: int = 180,
    runner: Callable[[list[str]], str] = run_cmd,
    sleeper: Callable[[float], None] = time.sleep,
    prober: Callable[[str], bool] | None = None,
) -> StepResult:
    """工程3の後: MACで再出現を待つ。

    再起動でDHCPのIPが変わり得るため、IPやホスト名では追えない。MACだけが頼り。

    ただし ARP に載っていることは復帰の証拠にならない。再起動を命じた直後も
    古い記録はしばらく残るので、それを復帰と読むと、まだ落ちていない相手に
    対して後続の工程が走り、何もせずに成功したように見える(2026-09-23 に実機で
    再現)。MAC で引き当てたうえで、その相手が実際に応答することまで確かめる。
    """
    mac = mac.lower()
    probe = prober or (lambda ip: _ssh_alive(ip, runner=runner))
    waited = 0
    last_ip = ""
    while waited < timeout_s:
        for n in parse_neigh(runner(["ip", "-4", "neigh", "show", "dev", current_ap_dev()])):
            if n.mac == mac:
                last_ip = n.ip
                if probe(n.ip):
                    return StepResult(ok=True, message=f"復帰を確認しました ({n.ip})", output=n.ip)
                break
        sleeper(5)
        waited += 5
    seen = f"（{last_ip} は見えていますが応答しません）" if last_ip else ""
    return StepResult(ok=False, message=f"{timeout_s}秒待っても復帰しませんでした{seen}")


def restart_mdns(ips: list[str], *, runner: Callable[[list[str]], str] = run_cmd) -> StepResult:
    """工程4: mDNS を正常化する。

    クローンが既存の名前を奪うと、既存機の avahi が衝突回避で自分を自動改名する。
    全機を再announceさせて元に戻す。
    """
    def _do() -> str:
        outs = []
        for ip in ips:
            outs.append(_ssh(ip, "sudo systemctl restart avahi-daemon", runner))
        return "\n".join(outs)

    return _guarded(_do, f"{len(ips)}台の mDNS を再announceしました")


def register_host_key(
    hostname: str, *, runner: Callable[[list[str]], str] = run_cmd,
    known_hosts: Path | None = None,
) -> StepResult:
    """工程5: host key を登録する(親側のみ、sudo不要)。

    登録しないと fleet-status.sh が「到達できません」になる。
    """
    dest = known_hosts or (Path.home() / ".ssh" / "known_hosts")

    def _do() -> str:
        out = runner(["ssh-keyscan", "-H", hostname])
        if out.strip():
            with dest.open("a", encoding="utf-8") as f:
                f.write(out if out.endswith("\n") else out + "\n")
        return out

    return _guarded(_do, f"{hostname} の host key を登録しました")


def add_to_inventory(entry: str, *, path: Path = INVENTORY) -> StepResult:
    """工程6: インベントリへ追記する(親側のみ、sudo不要)。

    既に載っていれば何もしない。二重登録すると同じ子へ二重配布してしまう。
    """
    def _do() -> str:
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        lines = [ln.split("#", 1)[0].strip() for ln in existing.splitlines()]
        if entry in lines:
            return "既に登録済みです"
        sep = "" if existing.endswith("\n") or not existing else "\n"
        with path.open("a", encoding="utf-8") as f:
            f.write(f"{sep}{entry}\n")
        return f"{entry} を追加しました"

    return _guarded(_do, "インベントリを更新しました")


def _align_after_join(
    host: str, inv_name: str, gw: str, *, runner: Callable[[list[str]], str]
) -> StepResult:
    """インベントリ追加のあと、記録の送り先(JSON の host と MQTT_HOST)をこのハブの値へ揃える。

    揃えられないまま成功と言うと、記録が旧 IP へ流れ続けて0件になる(黙って届かない)。
    """
    aligned = align_send_target(host, gw, runner=runner)
    if aligned.ok:
        return aligned
    return StepResult(
        ok=False,
        message=(
            f"{inv_name} はこのハブへ取り込みましたが、記録の送り先を {gw} に揃えられませんでした。"
            " このままでは記録が届きません。"
            f" python3 -m fleet_ui.child_cli align {inv_name} を実行してください。"
            f" {aligned.message}"
        ),
        output=aligned.output,
    )


def probe_hostname(
    ip: str, *, runner: Callable[[list[str]], str] = run_cmd
) -> str:
    """このハブの鍵で SSH できるか。できなければ空文字。

    未登録のクローンは known_hosts に居ないので accept-new にする。
    """
    if not ip or any(c in ip for c in " ;|&$()`<>\"'\\"):
        return ""
    return runner([
        "ssh",
        "-o", "ConnectTimeout=3",
        "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=accept-new",
        f"pi@{ip}",
        "hostname",
    ]).strip()


def adopt_keeping_identity(
    ip: str,
    *,
    existing: list[str],
    runner: Callable[[list[str]], str] = run_cmd,
    known_hosts: Path | None = None,
    inventory_path: Path | None = None,
    repo: Path | None = None,
) -> StepResult:
    """AP に既に居る子を、ホスト名と局番号を変えずに取り込む。

    新機登録ウィザードはクローン増設向け（STA_NO を空にする / 改名）。
    既存の子のSDを別ハブへ持ってきたときはそれを流してはいけない。
    取り込んだら、記録の送り先をこのハブの AP_GW_IP に揃える(SD を旧コードで準備した子や、
    手で繋いだ子はここで揃う)。
    """
    try:
        gw = load_ap_gw_ip(repo)
    except ValueError as e:
        return StepResult(ok=False, message=f"{e}。site.env を確認してください")
    hostname = probe_hostname(ip, runner=runner)
    if not hostname:
        return StepResult(
            ok=False,
            message=(
                "このハブの鍵では SSH できません。"
                "旧親が工場網にいるなら「他のハブから引き継ぐ」。"
                "旧親が無い・別工場なら、クローンした子SDを"
                "「子SDをこのハブ用にする」で書いてから起動してください。"
            ),
        )
    err = validate_hostname(hostname, existing)
    if err:
        return StepResult(ok=False, message=err)

    inv_name = hostname if hostname.endswith(".local") else f"{hostname}.local"
    kh = register_host_key(inv_name, runner=runner, known_hosts=known_hosts)
    if not kh.ok:
        return kh
    added = add_to_inventory(inv_name, path=inventory_path or INVENTORY)
    if not added.ok:
        return added
    aligned = _align_after_join(ip, inv_name, gw, runner=runner)
    if not aligned.ok:
        return aligned
    # 取り込みでは消さない(いまの未送信は、このハブ宛ての新しい記録かもしれない)。件数だけ見せる。
    # 数えられなくても取り込みは成功。推測の数字は出さない。
    plan = reset_plan_payload(ip, runner=runner)
    return StepResult(
        ok=True,
        message=(
            f"{hostname} をこのハブへ取り込みました（ホスト名と局番号はそのまま）。"
            f"未送信の記録は消していません({plan['summary']})"
        ),
        output=kh.output,
    )


def register_new_child(
    ip: str,
    mac: str,
    new_hostname: str,
    *,
    existing: list[str],
    runner: Callable[[list[str]], str] = run_cmd,
    wait_fn: Callable[..., StepResult] = wait_for_return,
    known_hosts: Path | None = None,
    inventory_path: Path | None = None,
    repo: Path | None = None,
) -> StepResult:
    """クローン増設向けの6工程。STA_NO を空にし、ホスト名を変える。

    既存の子を別ハブへ移すときは adopt_keeping_identity を使う。
    クローン元の子の送り先を引き継いでいるので、最後にこのハブの AP_GW_IP へ揃える。
    """
    if not ip or any(c in ip for c in " ;|&$()`<>\"'\\"):
        return StepResult(ok=False, message="子の IP が不正です")
    mac = (mac or "").strip().lower()
    if not re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", mac):
        return StepResult(ok=False, message="子の MAC が不正です")
    err = validate_hostname(new_hostname, existing)
    if err:
        return StepResult(ok=False, message=err)
    # 揃える先が決まらないまま再起動まで進めない。
    try:
        gw = load_ap_gw_ip(repo)
    except ValueError as e:
        return StepResult(ok=False, message=f"{e}。site.env を確認してください")

    r = stop_publisher(ip, runner=runner)
    if not r.ok:
        return r
    # クローン元の未送信の記録が残ると、改名で device_id が変わったとき別の event_id になり、
    # 同じ出来事が別機として二重に登録される。改名の前に空にする(空を確認できなければ改名しない)。
    reset = child_reset_remote.run_reset(_reset_send(ip, runner), safe_note="改名はしていません")
    if not reset.ok:
        return StepResult(ok=False, message=reset.message, output=reset.output)
    r = blank_sta_no(ip, runner=runner)
    if not r.ok:
        return r
    r = rename_and_reboot(ip, new_hostname, runner=runner)
    if not r.ok:
        return r
    waited = wait_fn(mac, runner=runner)
    if not waited.ok:
        return waited
    new_ip = (waited.output or "").strip() or ip
    mdns_hosts: list[str] = []
    seen: set[str] = set()
    for e in existing:
        e = (e or "").strip()
        if e and e not in seen:
            seen.add(e)
            mdns_hosts.append(e)
    if new_ip and new_ip not in seen:
        mdns_hosts.append(new_ip)
    r = restart_mdns(mdns_hosts, runner=runner)
    if not r.ok:
        return r
    inv_name = f"{new_hostname}.local"
    kh = register_host_key(inv_name, runner=runner, known_hosts=known_hosts)
    if not kh.ok:
        return kh
    added = add_to_inventory(inv_name, path=inventory_path or INVENTORY)
    if not added.ok:
        return added
    aligned = _align_after_join(new_ip, inv_name, gw, runner=runner)
    if not aligned.ok:
        return aligned
    return StepResult(
        ok=True,
        message=(
            f"{new_hostname} を登録しました。"
            "局番号は空です。子の画面で付けてください。"
            f"{reset.message}。"
        ),
        output=new_ip,
    )
