"""ターミナルから子の付け替えを呼び出す。

フリート管理の HTTP は使わない。SSH とインベントリの操作は migrate / provision に任せる。
PSK は標準出力へ出さない。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from fleet_ui import child_reset_remote, migrate, provision, send_target
from fleet_ui.discovery import (
    classify,
    load_known_macs,
    read_neighbors,
    resolve_inventory_ips,
)
from fleet_ui.hostname import read_hub_hostname, suggest_hostname, validate_hostname

REPO = Path(__file__).resolve().parents[1]
INVENTORY = REPO / "fleet" / "children.conf"


def _emit(obj: dict) -> int:
    json.dump(obj, sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")
    return 0 if obj.get("ok", True) else 1


def _inventory_entries() -> list[str]:
    if not INVENTORY.exists():
        return []
    out = []
    for line in INVENTORY.read_text(encoding="utf-8").splitlines():
        s = line.split("#", 1)[0].strip()
        if s:
            out.append(s)
    return out


def cmd_status(_args: list[str]) -> int:
    st = migrate.migrate_status(repo=REPO)
    return _emit({"ok": True, **st})


def cmd_pubkey(_args: list[str]) -> int:
    key = migrate.read_pubkey()
    return _emit({"ok": bool(key), "pubkey": key})


def cmd_list(args: list[str]) -> int:
    if not args:
        return _emit({"ok": False, "message": "旧親のアドレスを指定してください", "children": []})
    return _emit(migrate.list_children_payload(args[0]))


def cmd_take(args: list[str]) -> int:
    """take <旧親> <子の名前> [--keep-unsent|--discard-unsent]

    未送信の記録の扱いは必ず呼び出し側が決める(既定は消す側。迷ったら漏らさない)。"""
    flags = [a for a in args if a.startswith("--")]
    pos = [a for a in args if not a.startswith("--")]
    if len(pos) < 2:
        return _emit({"ok": False, "message": "旧親と子の名前を指定してください"})
    unknown = [f for f in flags if f not in ("--keep-unsent", "--discard-unsent")]
    if unknown or len(flags) > 1:
        return _emit({
            "ok": False,
            "message": "未送信の記録の扱いは --keep-unsent か --discard-unsent のどちらか1つです",
        })
    unsent = "keep" if flags == ["--keep-unsent"] else "discard"
    return _emit(migrate.take_payload(pos[0], pos[1], repo=REPO, unsent=unsent))


def cmd_judge_site(args: list[str]) -> int:
    """judge-site <旧親>  旧親の工場 Wi-Fi 名がこのハブと同じかを調べるだけ(何も変えない)。"""
    if not args:
        return _emit(
            {"ok": False, "verdict": "unknown", "message": "旧親のアドレスを指定してください"}
        )
    return _emit(migrate.judge_old_site(args[0], repo=REPO))


def cmd_reset_plan(args: list[str]) -> int:
    """子に溜まった未送信の記録を数えるだけ(何も変えない)。ウィザードが確認の前に表示する。

    reset-plan <旧親> <子の名前>   旧親経由で数える(付け替え)
    reset-plan --direct <子の IP>  このハブから直接数える(クローン増設・取り込み)
    測れなければ total は null、summary は「件数は確認できません」(推測の数字は出さない)。"""
    if args[:1] == ["--direct"]:
        if len(args) < 2:
            return _emit(child_reset_remote.plan_payload(False, "子の IP を指定してください", ""))
        return _emit(provision.reset_plan_payload(args[1]))
    if len(args) < 2:
        return _emit(
            child_reset_remote.plan_payload(False, "旧親と子の名前を指定してください", "")
        )
    return _emit(migrate.reset_plan_payload(args[0], args[1]))


def cmd_candidates(_args: list[str]) -> int:
    entries = _inventory_entries()
    inventory_ips = resolve_inventory_ips(entries)
    known = load_known_macs()
    rows = []
    for r in classify(read_neighbors(), inventory_ips, known):
        if r.kind != "new":
            continue
        host = provision.probe_hostname(r.ip) if r.ip else ""
        rows.append({
            "mac": r.mac,
            "ip": r.ip,
            "ssh_ok": bool(host),
            "hostname": host or None,
            "kind": r.kind,
        })
    return _emit({"ok": True, "candidates": rows})


def _hub_hostname() -> str:
    return read_hub_hostname(REPO / "site.env")


def cmd_suggest(_args: list[str]) -> int:
    return _emit({
        "ok": True,
        "hostname": suggest_hostname(_inventory_entries(), hub=_hub_hostname()),
    })


def cmd_register(args: list[str]) -> int:
    if len(args) < 3:
        return _emit({"ok": False, "message": "IP と MAC と新しいホスト名を指定してください"})
    err = validate_hostname(args[2], _inventory_entries())
    if err:
        return _emit({"ok": False, "message": err})
    r = provision.register_new_child(
        args[0],
        args[1],
        args[2],
        existing=_inventory_entries(),
        inventory_path=INVENTORY,
        repo=REPO,
    )
    return _emit({"ok": r.ok, "message": r.message, "output": r.output})


def cmd_adopt(args: list[str]) -> int:
    if not args:
        return _emit({"ok": False, "message": "子の IP を指定してください"})
    r = provision.adopt_keeping_identity(
        args[0], existing=_inventory_entries(), inventory_path=INVENTORY, repo=REPO
    )
    return _emit({"ok": r.ok, "message": r.message, "output": r.output})


def cmd_align(args: list[str]) -> int:
    """既存の子の記録の送り先を、このハブの AP_GW_IP に揃えて点検する。

    引数なしならインベントリ全台。各子の HOST_NOW/ENV_NOW と、presence-hub-join が引用符つき
    (2026-09-25 の不具合版の書式)かを報告する。引用符つきは報告だけで直さない
    (PSK をフリート全体へ流す操作を増やさないため)。
    """
    try:
        gw = send_target.load_ap_gw_ip(REPO)
    except ValueError as e:
        return _emit({"ok": False, "message": f"{e}。site.env を確認してください", "children": []})
    entries = [migrate.inventory_name(a) for a in args] if args else _inventory_entries()
    if not entries:
        return _emit({"ok": False, "message": "対象の子がありません", "gw": gw, "children": []})
    rows = []
    for entry in entries:
        r = send_target.align_send_target(entry, gw, runner=migrate.run_cmd_long)
        got = send_target.parse_align_output(r.output)
        rows.append({
            "entry": entry,
            "ok": r.ok,
            "host_now": got["host_now"],
            "env_now": got["env_now"],
            "active_now": got["active_now"],
            "join_profile": got["join_profile"],
            "message": r.message,
        })
        sys.stderr.write(
            f"{entry}: {'OK' if r.ok else 'NG'} host={got['host_now'] or '?'} "
            f"env={got['env_now'] or '(なし)'} "
            f"service={got['active_now'] or '?'} presence-hub-join={got['join_profile'] or '?'}\n"
        )
    quoted = [r["entry"] for r in rows if r["join_profile"] == "quoted"]
    failed = [r["entry"] for r in rows if not r["ok"]]
    notes = []
    if failed:
        notes.append(f"揃えられなかった子: {', '.join(failed)}")
    if quoted:
        notes.append(
            f"引用符つきの presence-hub-join(以前の不具合版)が残っている子: {', '.join(quoted)}。"
            "自動では直しません。take をやり直すか、SD を prepare-child-sd.sh で書き直してください"
        )
    return _emit({
        "ok": not failed,
        "message": " / ".join(notes) or f"{len(rows)} 台の送り先を {gw} に揃えました",
        "gw": gw,
        "children": rows,
    })


COMMANDS = {
    "status": cmd_status,
    "pubkey": cmd_pubkey,
    "list": cmd_list,
    "take": cmd_take,
    "reset-plan": cmd_reset_plan,
    "judge-site": cmd_judge_site,
    "candidates": cmd_candidates,
    "suggest": cmd_suggest,
    "register": cmd_register,
    "adopt": cmd_adopt,
    "align": cmd_align,
}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print(
            "usage: python3 -m fleet_ui.child_cli "
            "{status|pubkey|list|take|reset-plan|judge-site|candidates|suggest|register"
            "|adopt|align} ...",
            file=sys.stderr,
        )
        return 2
    cmd = argv[0]
    fn = COMMANDS.get(cmd)
    if fn is None:
        return _emit({"ok": False, "message": f"不明なコマンド: {cmd}"})
    return fn(argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
