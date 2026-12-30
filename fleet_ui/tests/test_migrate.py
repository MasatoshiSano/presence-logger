"""既存の子を旧ハブからこのハブへ付け替える処理の検証。

新機登録ウィザード(STA_NO を空にする / 改名)を流すと、稼働中の子の記録が止まる。
引っ越しはホスト名と局番号を残し、WiFi と SSH 鍵とインベントリだけを付け替える。
"""
import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

from fleet_ui.migrate import (
    CAT_OK,
    KEY_OK,
    WIFI_INSTALL,
    WIFI_OK,
    inventory_name,
    list_children_payload,
    list_remote_children,
    load_ap_join,
    migrate_status,
    nm_escape_psk,
    nm_join_keyfile,
    nm_ssid,
    parse_children_conf,
    psk_valid,
    read_pubkey,
    strip_inventory_entry,
    take_child,
    validate_old_host,
)
from scripts.tests import nm_vectors
from scripts.tests.child_tree import FakeChildHost, make_child_tree, tree_signature
from scripts.tests.nm_readback import _nmcli, _pick, assert_roundtrip
from scripts.tests.shellhelp import run_bash


@pytest.fixture(autouse=True)
def _no_real_ssh(tmp_path, monkeypatch):
    """本物の ssh / nmcli が走ったら即失敗。child_reset も tmp_path の外は拒否する。

    take_child 系のテストは必ず偽 runner を渡す。渡し忘れて既定の run_cmd_long に落ちたら、
    実機の子や旧親へ SSH してしまう。既定引数は定義時に束縛されるので関数の差し替えでは
    防げない。subprocess.run 側で、ネットワーク・特権系のコマンドだけ止める。"""
    monkeypatch.setenv("CHILD_RESET_TEST_JAIL", str(tmp_path))
    real_run = subprocess.run
    blocked = {"ssh", "ssh-keyscan", "scp", "rsync", "sudo", "systemctl", "systemd-run", "ip"}

    def guarded(cmd, *a, **k):
        argv0 = os.path.basename(cmd[0]) if isinstance(cmd, list | tuple) and cmd else ""
        if argv0 in blocked:
            raise AssertionError(f"本物の {argv0} を呼ぼうとした")
        return real_run(cmd, *a, **k)

    monkeypatch.setattr(subprocess, "run", guarded)


def test_parse_children_conf_skips_comments_and_blank_lines():
    text = "# header\nzero2\n\npizero2w-2.local  # note\n"
    assert parse_children_conf(text) == ["zero2", "pizero2w-2.local"]


def test_strip_inventory_entry_keeps_comments_and_other_hosts():
    text = "# header\nzero2\npizero2w-2.local\n"
    out = strip_inventory_entry(text, "zero2")
    assert "zero2" not in [ln.split("#", 1)[0].strip() for ln in out.splitlines() if ln.strip()]
    assert "pizero2w-2.local" in out
    assert "# header" in out


def test_inventory_name_adds_local_suffix_when_missing():
    assert inventory_name("zero2") == "zero2.local"
    assert inventory_name("pizero2w-2.local") == "pizero2w-2.local"


def test_validate_old_host_accepts_ipv4_and_mdns():
    assert validate_old_host("172.22.13.17") is None
    assert validate_old_host("raspberrypi5.local") is None


def test_validate_old_host_rejects_injection():
    assert validate_old_host("-oProxyCommand=x") is not None
    assert validate_old_host("host; rm -rf /") is not None
    assert validate_old_host("pi@172.22.13.17") is not None
    assert validate_old_host("") is not None


def test_load_ap_join_reads_kit_file_not_oracle_password(tmp_path):
    kit = tmp_path / ".kit"
    kit.mkdir()
    (kit / "ap-join.env").write_text(
        "AP_SSID=sibling-hub\nWIFI_AP_PSK=secret-ap-9\n", encoding="utf-8"
    )
    (tmp_path / "site.env").write_text("AP_SSID=from-site\n", encoding="utf-8")
    ssid, psk = load_ap_join(tmp_path)
    assert ssid == "sibling-hub"
    assert psk == "secret-ap-9"


def test_load_ap_join_falls_back_to_site_env_and_kit_secrets(tmp_path):
    kit = tmp_path / ".kit"
    kit.mkdir()
    (kit / "secrets.env").write_text(
        "ORACLE_PASSWORD_HHC=nope\nWIFI_AP_PSK=from-secrets\n", encoding="utf-8"
    )
    (tmp_path / "site.env").write_text("AP_SSID=presence-hub-2\n", encoding="utf-8")
    ssid, psk = load_ap_join(tmp_path)
    assert ssid == "presence-hub-2"
    assert psk == "from-secrets"


def test_load_ap_join_keeps_hash_inside_psk(tmp_path):
    kit = tmp_path / ".kit"
    kit.mkdir()
    (kit / "ap-join.env").write_text(
        "AP_SSID=sibling-hub\nWIFI_AP_PSK=sec#ret99\n", encoding="utf-8"
    )
    ssid, psk = load_ap_join(tmp_path)
    assert ssid == "sibling-hub"
    assert psk == "sec#ret99"


def test_migrate_status_never_returns_the_psk(tmp_path):
    kit = tmp_path / ".kit"
    kit.mkdir()
    (kit / "ap-join.env").write_text(
        "AP_SSID=sibling-hub\nWIFI_AP_PSK=secret-ap-9\n", encoding="utf-8"
    )
    pub = tmp_path / "id_ed25519.pub"
    pub.write_text("ssh-ed25519 AAAA comment\n", encoding="utf-8")
    st = migrate_status(repo=tmp_path, pubkey_path=pub)
    assert set(st) == {"pubkey", "ap_ssid", "has_psk", "factory_ssid"}
    assert st["ap_ssid"] == "sibling-hub"
    assert st["has_psk"] is True
    assert st["pubkey"] == "ssh-ed25519 AAAA comment"
    assert "secret-ap-9" not in str(st)


def test_read_pubkey_returns_stripped_line(tmp_path):
    p = tmp_path / "id_ed25519.pub"
    p.write_text("ssh-ed25519 AAAA comment\n", encoding="utf-8")
    assert read_pubkey(p) == "ssh-ed25519 AAAA comment"


_ALIGN_GW_RE = re.compile(r'python3 - "\$f" (\S+) <<')


def _align_readback(gw, *, host_now=None, env_now=None, active="active"):
    """子の上で読み直した値(send_target.align_remote_script の出力形式)。"""
    if env_now is None:
        env_now = "" if gw == "10.42.0.1" else f"MQTT_HOST={gw}"
    proc_host = "" if gw == "10.42.0.1" else gw
    return (
        "PID_BEFORE=100\nPID_NOW=200\nPROC_ENV=ok\n"
        f"PROC_MQTT_HOST={proc_host}\n"
        f"HOST_NOW={host_now or gw}\nENV_NOW={env_now}\nACTIVE_NOW={active}\n"
        "JOIN_PROFILE=ok\n"
    )


def _recorder(script, *, align=None, child=None):
    """ssh の remote 文字列を見て、stdout を返す偽 runner。

    記録の送り先を揃える ssh(send_target)は script より先に受けて、既定では
    成功の読み戻しを返す。align=callable(gw) で読み戻しを差し替えられる。
    子のリセット関連(plan/apply/verify・停止・再開)は child(FakeChildHost)が受ける。
    既定は「何も溜まっていない子」で、すべて成功を返す。
    """
    child = child or FakeChildHost()
    calls = []
    inputs = []
    align_calls = []

    def run(cmd, input_text=None):
        calls.append(cmd)
        inputs.append(input_text or "")
        remote = cmd[-1] if cmd else ""
        joined = " ".join(cmd)
        reply = child.handle_cmd(cmd, input_text)
        if reply is not None:
            return reply
        if "send_target_config.json" in remote:
            m = _ALIGN_GW_RE.search(remote)
            gw = m.group(1) if m else "?"
            align_calls.append(cmd)
            return align(gw) if align else _align_readback(gw)
        return script(joined, remote)

    run.calls = calls
    run.inputs = inputs
    run.align_calls = align_calls
    run.child = child
    return run


def test_take_child_installs_key_switches_wifi_keeps_identity(tmp_path):
    """STA_NO を空にしたり hostnamectl したりしない。"""
    repo = tmp_path / "new"
    repo.mkdir()
    (repo / ".kit").mkdir()
    (repo / ".kit" / "ap-join.env").write_text(
        "AP_SSID=sibling-hub\nWIFI_AP_PSK=pskpskpsk\n", encoding="utf-8"
    )
    inv = repo / "fleet" / "children.conf"
    inv.parent.mkdir()
    inv.write_text("# empty\n", encoding="utf-8")
    old_inv = ["# old\n", "zero2\n", "other.local\n"]
    old_inv_text = {"body": "".join(old_inv)}

    def script(joined, remote):
        if joined.startswith("ssh") and "cat " in remote and "children.conf" in remote:
            return old_inv_text["body"] + f"{CAT_OK}\n"
        if "wlan0/address" in remote or "wlan0/address" in joined:
            return "aa:bb:cc:dd:ee:ff\n"
        if "authorized_keys" in remote:
            return f"{KEY_OK}\n"
        if "presence-hub-join" in remote or "connection up" in remote:
            return f"{WIFI_OK}\n"
        if "printf" in remote and "children.conf" in remote:
            # write-back of stripped inventory
            return ""
        if "ssh-keyscan" in joined:
            return "hostkey-line\n"
        return ""

    runner = _recorder(script)
    waited = []

    def wait_fn(mac, **kwargs):
        waited.append(mac)
        from fleet_ui.provision import StepResult
        return StepResult(ok=True, message="復帰", output="10.42.0.9")

    known = tmp_path / "known_hosts"
    known.write_text("", encoding="utf-8")

    res = take_child(
        old_host="172.22.13.17",
        entry="zero2",
        repo=repo,
        pubkey="ssh-ed25519 AAAA newhub",
        runner=runner,
        wait_fn=wait_fn,
        known_hosts=known,
        inventory_path=inv,
        remote_inventory="~/projects/presence-logger/fleet/children.conf",
    )
    assert res.ok, res.message
    joined = "\n".join(" ".join(c) for c in runner.calls)
    assert "id_names_config" not in joined
    assert "hostnamectl" not in joined
    assert "blank" not in joined
    assert "authorized_keys" in joined
    assert "ssh-ed25519 AAAA newhub" in joined
    assert KEY_OK in joined
    assert "presence-hub-join" in joined
    assert "password" not in joined
    assert "pskpskpsk" not in joined
    assert any("pskpskpsk" in blob for blob in runner.inputs)
    # A-M6: 標準入力の keyfile を NM / GLib で読み戻して、SSID・PSK が元の値になること。
    (keyfile,) = [blob for blob in runner.inputs if "[wifi]" in blob]
    written = tmp_path / "stdin.nmconnection"
    written.write_text(keyfile, encoding="utf-8")
    assert_roundtrip(written, "sibling-hub", "pskpskpsk")
    assert waited == ["aa:bb:cc:dd:ee:ff"]
    body = inv.read_text(encoding="utf-8")
    assert "zero2.local" in body


def test_take_child_rejects_unsafe_old_host():
    from fleet_ui.provision import StepResult
    res = take_child(
        old_host="host; rm",
        entry="zero2",
        repo=Path("."),
        pubkey="ssh-ed25519 AAAA x",
        runner=lambda cmd: "",
        wait_fn=lambda mac, **k: StepResult(ok=True, message=""),
    )
    assert not res.ok
    assert "旧親" in res.message or "ホスト" in res.message


def test_list_children_payload_returns_entries_without_psk():
    def run(cmd):
        return f"zero2\nother.local\n{CAT_OK}\n"

    payload = list_children_payload("172.22.13.17", runner=run)
    assert payload["ok"] is True
    assert [c["entry"] for c in payload["children"]] == ["zero2", "other.local"]
    assert payload["children"][0]["name"] == "zero2.local"
    assert "psk" not in payload


def test_list_remote_children_comments_only_is_ok():
    def run(cmd):
        return f"# header\n\n{CAT_OK}\n"

    res = list_remote_children("172.22.13.17", runner=run)
    assert res.ok
    assert res.message == "0 台"


def test_list_remote_children_without_sentinel_is_ssh_failure():
    res = list_remote_children("172.22.13.17", runner=lambda cmd: "")
    assert not res.ok
    assert "子一覧" in res.message


def test_take_child_rejects_name_already_on_this_hub(tmp_path):
    repo = tmp_path / "new"
    repo.mkdir()
    (repo / ".kit").mkdir()
    (repo / ".kit" / "ap-join.env").write_text(
        "AP_SSID=sibling-hub\nWIFI_AP_PSK=pskpskpsk\n", encoding="utf-8"
    )
    inv = repo / "fleet" / "children.conf"
    inv.parent.mkdir()
    inv.write_text("zero2.local\n", encoding="utf-8")
    from fleet_ui.provision import StepResult
    res = take_child(
        old_host="172.22.13.17",
        entry="zero2",
        repo=repo,
        pubkey="ssh-ed25519 AAAA newhub",
        runner=lambda cmd: "",
        wait_fn=lambda mac, **k: StepResult(ok=True, message=""),
        inventory_path=inv,
    )
    assert not res.ok
    assert "既に使われています" in res.message


def _take_repo(tmp_path):
    repo = tmp_path / "new"
    repo.mkdir()
    (repo / ".kit").mkdir()
    (repo / ".kit" / "ap-join.env").write_text(
        "AP_SSID=sibling-hub\nWIFI_AP_PSK=pskpskpsk\n", encoding="utf-8"
    )
    inv = repo / "fleet" / "children.conf"
    inv.parent.mkdir()
    inv.write_text("# empty\n", encoding="utf-8")
    return repo, inv


def test_take_child_does_not_switch_wifi_without_key_ok(tmp_path):
    repo, inv = _take_repo(tmp_path)

    def script(joined, remote):
        if "wlan0/address" in remote or "wlan0/address" in joined:
            return "aa:bb:cc:dd:ee:ff\n"
        if "authorized_keys" in remote:
            return "permission denied\n"
        return ""

    runner = _recorder(script)
    from fleet_ui.provision import StepResult
    res = take_child(
        old_host="172.22.13.17",
        entry="zero2",
        repo=repo,
        pubkey="ssh-ed25519 AAAA newhub",
        runner=runner,
        wait_fn=lambda mac, **k: StepResult(ok=True, message=""),
        inventory_path=inv,
    )
    assert not res.ok
    assert "公開鍵" in res.message
    joined = "\n".join(" ".join(c) for c in runner.calls)
    assert "nmcli" not in joined
    assert "zero2.local" not in inv.read_text(encoding="utf-8")


def test_take_child_does_not_wipe_old_inventory_when_cat_fails(tmp_path):
    repo, inv = _take_repo(tmp_path)
    writes = []

    def script(joined, remote):
        if "wlan0/address" in remote or "wlan0/address" in joined:
            return "aa:bb:cc:dd:ee:ff\n"
        if "authorized_keys" in remote:
            return f"{KEY_OK}\n"
        if "presence-hub-join" in remote or "connection up" in remote:
            return f"{WIFI_OK}\n"
        if " > " in remote and "children.conf" in remote:
            writes.append(remote)
            return ""
        if "children.conf" in remote:
            return ""
        if "ssh-keyscan" in joined:
            return "hostkey-line\n"
        return ""

    runner = _recorder(script)
    known = tmp_path / "known_hosts"
    known.write_text("", encoding="utf-8")
    from fleet_ui.provision import StepResult
    res = take_child(
        old_host="172.22.13.17",
        entry="zero2",
        repo=repo,
        pubkey="ssh-ed25519 AAAA newhub",
        runner=runner,
        wait_fn=lambda mac, **k: StepResult(ok=True, message="復帰", output="10.42.0.9"),
        known_hosts=known,
        inventory_path=inv,
        remote_inventory="~/projects/presence-logger/fleet/children.conf",
    )
    assert res.ok, res.message
    assert writes == []
    assert "手動削除" in res.message
    assert "zero2.local" in inv.read_text(encoding="utf-8")


def test_take_child_keyscans_ip_when_hostname_mdns_is_empty(tmp_path):
    repo, inv = _take_repo(tmp_path)
    scanned = []

    def script(joined, remote):
        if "wlan0/address" in remote or "wlan0/address" in joined:
            return "aa:bb:cc:dd:ee:ff\n"
        if "authorized_keys" in remote:
            return f"{KEY_OK}\n"
        if "presence-hub-join" in remote or "connection up" in remote:
            return f"{WIFI_OK}\n"
        if "cat " in remote and "children.conf" in remote:
            return f"zero2\n{CAT_OK}\n"
        if "ssh-keyscan" in joined:
            scanned.append(joined)
            if "10.42.0.9" in joined:
                return "ip-hostkey\n"
            return ""
        return ""

    runner = _recorder(script)
    known = tmp_path / "known_hosts"
    known.write_text("", encoding="utf-8")
    from fleet_ui.provision import StepResult
    res = take_child(
        old_host="172.22.13.17",
        entry="zero2",
        repo=repo,
        pubkey="ssh-ed25519 AAAA newhub",
        runner=runner,
        wait_fn=lambda mac, **k: StepResult(ok=True, message="復帰", output="10.42.0.9"),
        known_hosts=known,
        inventory_path=inv,
        remote_inventory="~/projects/presence-logger/fleet/children.conf",
    )
    assert res.ok, res.message
    assert any("10.42.0.9" in s for s in scanned)
    assert "ip-hostkey" in known.read_text(encoding="utf-8")


def test_take_child_wifi_ack_missing_still_waits_for_mac(tmp_path):
    repo, inv = _take_repo(tmp_path)
    waited = []

    def script(joined, remote):
        if "wlan0/address" in remote or "wlan0/address" in joined:
            return "aa:bb:cc:dd:ee:ff\n"
        if "authorized_keys" in remote:
            return f"{KEY_OK}\n"
        if "children.conf" in remote and "cat " in remote:
            return f"zero2\n{CAT_OK}\n"
        if "ssh-keyscan" in joined:
            return "hostkey-line\n"
        return ""

    runner = _recorder(script)
    from fleet_ui.provision import StepResult
    res = take_child(
        old_host="172.22.13.17",
        entry="zero2",
        repo=repo,
        pubkey="ssh-ed25519 AAAA newhub",
        runner=runner,
        wait_fn=lambda mac, **k: waited.append(mac) or StepResult(
            ok=True, message="復帰", output="10.42.0.9"
        ),
        inventory_path=inv,
        known_hosts=tmp_path / "known_hosts",
        remote_inventory="~/projects/presence-logger/fleet/children.conf",
    )
    assert res.ok, res.message
    assert waited == ["aa:bb:cc:dd:ee:ff"]
    assert "zero2.local" in inv.read_text(encoding="utf-8")


def test_take_child_wifi_failure_does_not_wait_or_inventory(tmp_path):
    repo, inv = _take_repo(tmp_path)
    waited = []

    def script(joined, remote):
        if "wlan0/address" in remote or "wlan0/address" in joined:
            return "aa:bb:cc:dd:ee:ff\n"
        if "authorized_keys" in remote:
            return f"{KEY_OK}\n"
        return ""

    runner = _recorder(script)
    from fleet_ui.provision import StepResult
    res = take_child(
        old_host="172.22.13.17",
        entry="zero2",
        repo=repo,
        pubkey="ssh-ed25519 AAAA newhub",
        runner=runner,
        wait_fn=lambda mac, **k: waited.append(mac) or StepResult(
            ok=False, message="180秒待っても復帰しませんでした"
        ),
        inventory_path=inv,
    )
    assert not res.ok
    assert "AP" in res.message
    assert "1 → 2" in res.message
    assert waited == ["aa:bb:cc:dd:ee:ff"]
    assert "zero2.local" not in inv.read_text(encoding="utf-8")


# --- 引用符バグ(2026-09-25): 読み手で読み戻す --------------------------------------


@pytest.mark.parametrize(("ssid", "psk"), nm_vectors.OK)
def test_nm_join_keyfile_reads_back_intact(tmp_path, ssid, psk):
    """A-M1: nm_vectors 全組で NM と GLib の読み戻しが元の値に一致する。"""
    f = tmp_path / "join.nmconnection"
    f.write_text(nm_join_keyfile(ssid, psk), encoding="utf-8")
    assert_roundtrip(f, ssid, psk)


def test_nm_join_keyfile_never_gives_up_reconnecting():
    """A-M2: 既定の4回で諦めると電源再投入まで戻らない(2026-09-23)。NM が 0 として読む。"""
    proc = _nmcli(
        ["connection", "modify", "connection.autoconnect-priority", "200"],
        stdin=nm_join_keyfile("sibling-hub", "pskpskpsk"),
    )
    assert proc.returncode == 0, proc.stderr
    assert _pick(proc.stdout)["autoconnect-retries"] == "0"


@pytest.mark.parametrize(("ssid", "psk"), nm_vectors.OK)
def test_nm_escape_matches_the_bash_implementation(ssid, psk):
    """A-M3: 二重実装のずれ検出。同じ入力から bash 版と python 版が同じ出力を返す。"""
    src = "source scripts/prepare-child-sd.sh; "
    env = {**os.environ, "T_SSID": ssid, "T_PSK": psk}
    bash_ssid = run_bash(src + 'child_sd_nm_ssid "$T_SSID"', env=env).stdout
    bash_psk = run_bash(src + 'child_sd_nm_escape_psk "$T_PSK"', env=env).stdout
    assert nm_ssid(ssid) == bash_ssid
    assert nm_escape_psk(psk) == bash_psk


@pytest.mark.parametrize("psk", [p for _, p in nm_vectors.OK])
def test_psk_valid_accepts_wpa_values_like_bash(psk):
    env = {**os.environ, "T_PSK": psk}
    proc = run_bash(
        'source scripts/prepare-child-sd.sh; child_sd_psk_valid "$T_PSK"', env=env, check=False
    )
    assert psk_valid(psk)
    assert proc.returncode == 0


@pytest.mark.parametrize("psk", nm_vectors.BAD_PSK)
def test_psk_valid_rejects_what_wpa_forbids_like_bash(psk):
    env = {**os.environ, "T_PSK": psk}
    proc = run_bash(
        'source scripts/prepare-child-sd.sh; child_sd_psk_valid "$T_PSK"', env=env, check=False
    )
    assert not psk_valid(psk)
    assert proc.returncode != 0


@pytest.mark.parametrize("bad", nm_vectors.BAD_SSID)
def test_nm_ssid_rejects_outside_1_to_32_bytes(bad):
    with pytest.raises(ValueError, match="ssid"):
        nm_ssid(bad)


@pytest.mark.parametrize("bad", nm_vectors.BAD_PSK)
def test_take_child_rejects_bad_psk_without_touching_ssh(tmp_path, bad):
    """A-M4: PSK が WPA の規則を外れたら SSH を1回も呼ばず、メッセージに PSK を含めない。"""
    repo, inv = _take_repo(tmp_path)
    (repo / ".kit" / "ap-join.env").write_text(
        f"AP_SSID=sibling-hub\nWIFI_AP_PSK={bad}\n", encoding="utf-8"
    )
    runner = _recorder(lambda joined, remote: "")
    from fleet_ui.provision import StepResult
    res = take_child(
        old_host="172.22.13.17",
        entry="zero2",
        repo=repo,
        pubkey="ssh-ed25519 AAAA newhub",
        runner=runner,
        wait_fn=lambda mac, **k: StepResult(ok=True, message=""),
        inventory_path=inv,
    )
    assert not res.ok
    assert runner.calls == []
    assert bad not in res.message + res.output


def test_take_child_rejects_bad_ssid_without_touching_ssh(tmp_path):
    repo, inv = _take_repo(tmp_path)
    (repo / ".kit" / "ap-join.env").write_text(
        "AP_SSID=" + "s" * 33 + "\nWIFI_AP_PSK=pskpskpsk\n", encoding="utf-8"
    )
    runner = _recorder(lambda joined, remote: "")
    from fleet_ui.provision import StepResult
    res = take_child(
        old_host="172.22.13.17",
        entry="zero2",
        repo=repo,
        pubkey="ssh-ed25519 AAAA newhub",
        runner=runner,
        wait_fn=lambda mac, **k: StepResult(ok=True, message=""),
        inventory_path=inv,
    )
    assert not res.ok
    assert runner.calls == []


@pytest.mark.parametrize("bad", ["a\x00b", "\x00", "abc\x00"])
def test_nm_ssid_rejects_nul_without_echoing_value(bad):
    """設計 §1.2: SSID に NUL を含むなら書かずにエラー。メッセージに値を出さない。"""
    with pytest.raises(ValueError, match="ssid") as ei:
        nm_ssid(bad)
    assert "\x00" not in str(ei.value)


def test_nm_join_keyfile_rejects_nul_ssid():
    with pytest.raises(ValueError, match="ssid"):
        nm_join_keyfile("a\x00b", "pskpskpsk")


def test_take_child_rejects_nul_ssid_without_touching_ssh(tmp_path):
    repo, inv = _take_repo(tmp_path)
    (repo / ".kit" / "ap-join.env").write_text(
        "AP_SSID=a\x00b\nWIFI_AP_PSK=pskpskpsk\n", encoding="utf-8"
    )
    runner = _recorder(lambda joined, remote: "")
    from fleet_ui.provision import StepResult
    res = take_child(
        old_host="172.22.13.17",
        entry="zero2",
        repo=repo,
        pubkey="ssh-ed25519 AAAA newhub",
        runner=runner,
        wait_fn=lambda mac, **k: StepResult(ok=True, message=""),
        inventory_path=inv,
    )
    assert not res.ok
    assert runner.calls == []


# --- WIFI_INSTALL の順序(A-M5): up 成功を確認してから他を切る ---------------------


def _fake_bin(tmp_path, *, up_ok: bool):
    """sudo / systemd-run / install / nmcli の偽物。呼び出しを log に残す(実機は触らない)。"""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls.log"
    up_exit = 0 if up_ok else 4
    scripts = {
        "sudo": 'exec "$@"\n',
        # systemd-run のオプションを飛ばして、残りをその場で同期実行する
        "systemd-run": 'while [[ "${1:-}" == --* ]]; do shift; done\nexec "$@"\n',
        "install": f'echo "install $*" >> "{log}"\n',
        "nmcli": (
            f'echo "nmcli $*" >> "{log}"\n'
            'case "$*" in\n'
            f'  *"connection up presence-hub-join"*) exit {up_exit} ;;\n'
            "  *--active*) printf 'old-hub:802-11-wireless\\n' ;;\n"
            '  *"connection show"*) printf '
            "'old-hub:802-11-wireless\\npresence-hub-join:802-11-wireless"
            "\\neth0:802-3-ethernet\\n' ;;\n"
            "esac\n"
        ),
    }
    for name, body in scripts.items():
        f = bindir / name
        f.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
        f.chmod(f.stat().st_mode | stat.S_IXUSR)
    return bindir, log


def _run_wifi_install(tmp_path, *, up_ok: bool) -> list[str]:
    bindir, log = _fake_bin(tmp_path, up_ok=up_ok)
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "TMPDIR": str(tmp_path)}
    proc = subprocess.run(  # noqa: S603 (fixed argv, fake bins only)
        ["bash", "-c", WIFI_INSTALL],  # noqa: S607
        input="[connection]\nid=x\n",
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return log.read_text(encoding="utf-8").splitlines()


def test_wifi_install_disables_others_only_after_up_succeeds(tmp_path):
    """A-M5: up が成功するまで他プロファイルの自動接続を切らない(失敗しても孤立させない)。"""
    calls = _run_wifi_install(tmp_path, up_ok=True)
    up = calls.index("nmcli -w 15 connection up presence-hub-join")
    off = calls.index("nmcli connection modify old-hub connection.autoconnect no")
    assert up < off
    assert not any("modify presence-hub-join" in c for c in calls)
    assert not any("connection up old-hub" in c for c in calls)


def test_wifi_install_falls_back_to_previous_profile_when_up_fails(tmp_path):
    """A-M5: up が失敗したら、新プロファイルの自動接続を切り、元の Wi-Fi に戻す。"""
    calls = _run_wifi_install(tmp_path, up_ok=False)
    assert "nmcli connection modify presence-hub-join connection.autoconnect no" in calls
    assert "nmcli -w 15 connection up old-hub" in calls
    assert not any("modify old-hub" in c for c in calls)


def test_wifi_install_runs_switch_in_its_own_unit():
    """A-M5: SSH が切れてもシェルが止まらないよう、切替は systemd-run の独立ユニットで走らせる。"""
    assert "systemd-run --unit=presence-hub-join-switch --collect" in WIFI_INSTALL
    syntax = subprocess.run(  # noqa: S603
        ["bash", "-n"],  # noqa: S607
        input=WIFI_INSTALL,
        text=True,
        capture_output=True,
        check=False,
    )
    assert syntax.returncode == 0, syntax.stderr


# --- B2: 付け替え先ハブの AP_GW_IP へ子の送り先を揃える(設計 §2.4 (i)) ---------------------


def _take_script(joined, remote):
    if "wlan0/address" in remote:
        return "aa:bb:cc:dd:ee:ff\n"
    if "authorized_keys" in remote:
        return f"{KEY_OK}\n"
    if "cat " in remote and "children.conf" in remote:
        return f"zero2\n{CAT_OK}\n"
    if "ssh-keyscan" in joined:
        return "hostkey-line\n"
    if "presence-hub-join-switch" in remote:
        return f"{WIFI_OK}\n"
    return ""


def _take(tmp_path, runner, *, ip="10.42.0.9", gw_line=None, wait_ok=True, **extra):
    from fleet_ui.provision import StepResult

    repo, inv = _take_repo(tmp_path)
    if gw_line is not None:
        (repo / "site.env").write_text(gw_line + "\n", encoding="utf-8")
    res = take_child(
        old_host="172.22.13.17",
        entry="zero2",
        repo=repo,
        pubkey="ssh-ed25519 AAAA newhub",
        runner=runner,
        wait_fn=lambda mac, **k: StepResult(ok=wait_ok, message="復帰", output=ip),
        known_hosts=tmp_path / "known_hosts",
        inventory_path=inv,
        remote_inventory="~/projects/presence-logger/fleet/children.conf",
        **extra,
    )
    return res, inv


def test_take_child_aligns_send_target_directly_from_this_hub(tmp_path):
    """B2-T8: WIFI_INSTALL の後、このハブから子の IP へ直接 1 回。旧親経由の入れ子ではない。"""
    runner = _recorder(_take_script)
    res, _inv = _take(tmp_path, runner, ip="10.42.1.9", gw_line="AP_GW_IP=10.42.1.1")
    assert res.ok, res.message
    (align_cmd,) = runner.align_calls
    assert align_cmd[0] == "ssh"
    assert "pi@10.42.1.9" in align_cmd
    assert "172.22.13.17" not in " ".join(align_cmd)  # 旧親を経由しない
    assert "ssh -o" not in align_cmd[-1]  # 入れ子 SSH ではない
    assert "10.42.1.1" in align_cmd[-1]
    assert "MQTT_HOST" in align_cmd[-1]
    idx = {id(c): i for i, c in enumerate(runner.calls)}
    wifi = [i for i, c in enumerate(runner.calls) if "presence-hub-join-switch" in c[-1]]
    assert wifi
    assert idx[id(align_cmd)] > max(wifi)


def test_take_child_aligns_to_default_gw_without_site_env(tmp_path):
    runner = _recorder(_take_script)
    res, _inv = _take(tmp_path, runner)
    assert res.ok, res.message
    (align_cmd,) = runner.align_calls
    assert "rm -f" in align_cmd[-1]  # 既定へ戻す向きも同じ処理(drop-in を消す)


def test_take_child_fails_with_guidance_when_align_fails(tmp_path):
    """B2-T9: 記録が届かない状態を成功と言わない。インベントリには入っている。"""
    runner = _recorder(
        _take_script, align=lambda gw: _align_readback(gw, host_now="10.42.0.1")
    )
    res, inv = _take(tmp_path, runner, ip="10.42.1.9", gw_line="AP_GW_IP=10.42.1.1")
    assert not res.ok
    assert "記録が届きません" in res.message
    assert "python3 -m fleet_ui.child_cli align zero2.local" in res.message
    assert "10.42.1.1" in res.message
    assert "zero2.local" in inv.read_text(encoding="utf-8")


def test_take_child_fails_when_child_ip_is_outside_hub_ap_range(tmp_path):
    """B2-T10: site.env の AP_GW_IP と実際の AP が食い違っている。"""
    runner = _recorder(_take_script)
    res, _inv = _take(tmp_path, runner, ip="10.42.0.9", gw_line="AP_GW_IP=10.42.1.1")
    assert not res.ok
    assert "10.42.1.1/24" in res.message
    assert "10.42.0.9" in res.message
    assert "bootstrap-hub.sh 50" in res.message
    assert runner.align_calls == []


def test_take_child_rejects_bad_site_env_gw_before_touching_ssh(tmp_path):
    """揃える先が決まらないまま Wi-Fi を切り替えると、子が届かない状態で孤立する。"""
    runner = _recorder(_take_script)
    res, _inv = _take(tmp_path, runner, gw_line="AP_GW_IP=10.42.1.1; rm")
    assert not res.ok
    assert "AP_GW_IP" in res.message
    assert runner.calls == []


def test_take_child_align_uses_inventory_name_when_ip_unknown(tmp_path):
    runner = _recorder(_take_script)
    res, _inv = _take(tmp_path, runner, ip="")
    assert res.ok, res.message
    (align_cmd,) = runner.align_calls
    assert "pi@zero2.local" in align_cmd


# --- 子の滞留データのリセット(Wi-Fi 切替の前に空にする) ---------------------------------------


def _kind(cmd):
    """記録された ssh を工程名に分類する。"""
    if cmd[0] == "ssh-keyscan":
        return "keyscan"
    inner = FakeChildHost.inner(cmd)
    for needle, name in (
        ("python3 - plan", "plan"),
        ("python3 - apply", "apply"),
        ("python3 - verify", "verify"),
        ("systemctl stop picamera", "stop"),
        ("systemctl start picamera", "start"),
        ("authorized_keys", "key"),
        ("presence-hub-join-switch", "wifi"),
        ("send_target_config.json", "align"),
        ("wlan0/address", "mac"),
    ):
        if needle in inner:
            return name
    return "other"


def _kinds(runner):
    return [_kind(c) for c in runner.calls]


def _nested(cmd):
    """旧親経由の入れ子 SSH か(旧親へ ssh し、中でさらに ssh)。"""
    return "172.22.13.17" in " ".join(cmd) and cmd[-1].startswith("ssh ")


def test_take_child_resets_before_wifi_and_resumes_after_align(tmp_path):
    """鍵 → plan → 停止(読み戻し)→ apply → verify(別呼び出し)→ Wi-Fi → align → 再開。"""
    root = make_child_tree(tmp_path)
    runner = _recorder(_take_script, child=FakeChildHost(root))
    res, _inv = _take(tmp_path, runner, ip="10.42.0.9")
    assert res.ok, res.message
    k = _kinds(runner)
    order = [x for x in k if x in ("key", "plan", "stop", "apply", "verify", "wifi", "align", "start")]  # noqa: E501
    assert order == ["key", "plan", "stop", "apply", "verify", "wifi", "align", "start"]
    # 消去系は旧親経由(Wi-Fi 切替の前なので旧親から届く)。再開は移ったあとなので直接。
    for name in ("plan", "stop", "apply", "verify"):
        (c,) = [c for c in runner.calls if _kind(c) == name]
        assert _nested(c), f"{name} は旧親経由であるべき"
    (resume,) = [c for c in runner.calls if _kind(c) == "start"]
    assert "pi@10.42.0.9" in resume
    assert not _nested(resume)
    # stdin は child_reset.py の本文。plan/apply/verify は別々の呼び出し
    assert runner.child.stdin_seen == [crr_script()] * 3
    # 疑似の子は実際に空になり、K は残る
    assert not (root / "home" / "pi" / "outbox" / "a.csv").exists()
    assert (root / "home" / "pi" / "sent" / "old.csv").exists()
    assert runner.child.states == {u: "active" for u in runner.child.states}


def crr_script():
    from fleet_ui import child_reset_remote

    return child_reset_remote.load_script()


def test_take_child_success_message_has_measured_counts(tmp_path):
    root = make_child_tree(tmp_path)
    runner = _recorder(_take_script, child=FakeChildHost(root))
    res, _inv = _take(tmp_path, runner)
    assert res.ok, res.message
    assert "未送信の記録を消しました" in res.message
    assert "3 行" in res.message  # plan の実測。推測の数字ではない


def test_take_child_with_nothing_to_reset_still_succeeds(tmp_path):
    root = make_child_tree(
        tmp_path, outbox=False, nacked=False, ackdb_pending=None, send_logs=False
    )
    runner = _recorder(_take_script, child=FakeChildHost(root))
    res, inv = _take(tmp_path, runner)
    assert res.ok, res.message
    assert "なし" in res.message
    assert "zero2.local" in inv.read_text(encoding="utf-8")


def test_take_child_does_not_switch_wifi_when_verify_finds_leftovers(tmp_path):
    root = make_child_tree(tmp_path)
    child = FakeChildHost(root, regrow=True)  # 消した直後に書き手が書き戻す
    runner = _recorder(_take_script, child=child)
    res, inv = _take(tmp_path, runner)
    assert not res.ok
    k = _kinds(runner)
    assert "wifi" not in k
    assert "align" not in k
    assert "keyscan" not in k
    assert k[-1] == "start"
    assert _nested(runner.calls[-1])  # まだ旧親の側に居るので旧親経由で戻す
    assert "Wi-Fi は切り替えていません" in res.message
    assert "記録の一部は消えている可能性" in res.message
    assert "zero2.local" not in inv.read_text(encoding="utf-8")


def test_take_child_does_not_apply_when_stop_is_not_confirmed(tmp_path):
    root = make_child_tree(tmp_path)
    before = sorted(p.name for p in (root / "home" / "pi" / "outbox").iterdir())
    runner = _recorder(_take_script, child=FakeChildHost(root, stop_fails=True))
    res, _inv = _take(tmp_path, runner)
    assert not res.ok
    k = _kinds(runner)
    assert "apply" not in k
    assert "verify" not in k
    assert "wifi" not in k
    assert "送信を止められませんでした" in res.message
    assert sorted(p.name for p in (root / "home" / "pi" / "outbox").iterdir()) == before


def test_take_child_plan_failure_stops_before_touching_services_or_wifi(tmp_path):
    root = make_child_tree(tmp_path)
    runner = _recorder(_take_script, child=FakeChildHost(root, truncate=("plan",)))
    res, _inv = _take(tmp_path, runner)
    assert not res.ok
    k = _kinds(runner)
    assert "stop" not in k
    assert "wifi" not in k
    assert "Wi-Fi は切り替えていません" in res.message


def test_take_child_wifi_failure_resumes_via_old_parent_and_says_records_are_gone(tmp_path):
    root = make_child_tree(tmp_path)
    runner = _recorder(_take_script, child=FakeChildHost(root))
    res, _inv = _take(tmp_path, runner, wait_ok=False)
    assert not res.ok
    k = _kinds(runner)
    assert k.index("verify") < k.index("wifi") < len(k) - 1
    assert k[-1] == "start"
    assert _nested(runner.calls[-1])
    assert "消去済み" in res.message
    assert "1 → 2" in res.message


def test_take_child_wifi_failure_and_resume_failure_says_power_cycle(tmp_path):
    root = make_child_tree(tmp_path)
    child = FakeChildHost(root, start_fails=True)
    runner = _recorder(_take_script, child=child)
    res, _inv = _take(tmp_path, runner, wait_ok=False)
    assert not res.ok
    assert "消去済み" in res.message
    assert "電源を入れ直せば撮影は再開" in res.message


def test_take_child_resumes_services_even_when_align_fails(tmp_path):
    root = make_child_tree(tmp_path)
    child = FakeChildHost(root)
    runner = _recorder(
        _take_script, child=child, align=lambda gw: _align_readback(gw, host_now="10.42.0.1")
    )
    res, _inv = _take(tmp_path, runner, ip="10.42.1.9", gw_line="AP_GW_IP=10.42.1.1")
    assert not res.ok
    assert "記録が届きません" in res.message
    assert _kinds(runner)[-1] == "start"  # 撮影を止めたままにしない
    assert not _nested(runner.calls[-1])


def test_take_child_fails_when_services_do_not_come_back_after_move(tmp_path):
    root = make_child_tree(tmp_path)
    child = FakeChildHost(root)
    runner = _recorder(_take_script, child=child)
    orig = child.handle

    def handle(inner, input_text=None):
        if "systemctl start picamera" in inner:
            child.calls.append(("start", inner))
            return "".join(f"SERVICE_STATE={u}=failed\n" for u in child.states)
        return orig(inner, input_text)

    child.handle = handle
    res, _inv = _take(tmp_path, runner)
    assert not res.ok
    assert "撮影と送信が止まっています" in res.message
    assert "電源を入れ直して" in res.message
    assert "消しました" in res.message  # 消去できたこと自体は伝える


def test_reset_plan_sends_only_the_plan_and_nothing_that_changes(tmp_path):
    root = make_child_tree(tmp_path)
    runner = _recorder(_take_script, child=FakeChildHost(root))
    from fleet_ui.migrate import reset_plan, reset_plan_payload

    r = reset_plan("172.22.13.17", "zero2", runner=runner)
    assert r.ok, r.message
    assert _kinds(runner) == ["plan"]
    assert all(
        w not in " ".join(c) for c in runner.calls
        for w in ("systemctl", "apply", "verify", "rm ", "nmcli", "authorized_keys")
    )
    assert "3 行" in r.message
    payload = reset_plan_payload("172.22.13.17", "zero2", runner=runner)
    assert payload["ok"]
    assert payload["total"] > 0
    assert payload["plan"]["OUTBOX_LINES"] == "3"
    assert any(f["action"] == "mark-sent" for f in payload["files"])
    # 木は 1 バイトも変わっていない
    assert (root / "home" / "pi" / "outbox" / "a.csv").exists()


def test_reset_plan_payload_when_unreadable_does_not_guess_a_number(tmp_path):
    root = make_child_tree(tmp_path)
    runner = _recorder(_take_script, child=FakeChildHost(root, truncate=("plan",)))
    from fleet_ui.migrate import reset_plan_payload

    payload = reset_plan_payload("172.22.13.17", "zero2", runner=runner)
    assert payload["ok"] is False
    assert payload["total"] is None
    assert payload["summary"] == "件数は確認できません"


def test_reset_plan_rejects_unsafe_input_without_ssh():
    from fleet_ui.migrate import reset_plan

    calls = []
    assert not reset_plan("-oProxyCommand=x", "zero2", runner=lambda c: calls.append(c)).ok
    assert not reset_plan("172.22.13.17", "z; rm", runner=lambda c: calls.append(c)).ok
    assert calls == []


# --- 別の拠点か: 工場のWi-Fi名で自動判定 / 同じ拠点なら未送信の記録を引き継ぐ ---------------------------  # noqa: E501


def _profiles_yaml(*keys):
    body = "".join(f"  {k}:\n    description: x\n" for k in keys)
    return "profiles:\n" + body


@pytest.mark.parametrize(
    ("keys", "hub", "want"),
    [
        (["FAC-A"], "FAC-A", "same"),
        (["FAC-B"], "FAC-A", "different"),
        (["fac-a"], "FAC-A", "different"),  # SSID は大文字小文字を区別する
        (["FAC-A", "FAC-B"], "FAC-A", "unknown"),  # キーが複数なら決められない
        ([], "FAC-A", "unknown"),
        (None, "FAC-A", "unknown"),  # 読めない
        (["FAC-A"], "", "unknown"),  # このハブ側が読めない
    ],
)
def test_judge_site_rule(keys, hub, want):
    from fleet_ui.migrate import judge_site

    assert judge_site(keys, hub) == want


def test_profile_keys_reads_only_the_profiles_mapping():
    from fleet_ui.migrate import profile_keys

    assert profile_keys(_profiles_yaml("FAC-A")) == ["FAC-A"]
    assert profile_keys(_profiles_yaml("A", "B")) == ["A", "B"]
    for bad in ("", "not: [valid", "- a\n- b\n", "profiles: 3\n", "other: {}\n"):
        assert profile_keys(bad) is None


def _judge(tmp_path, reply, *, hub_line="FACTORY_SSID=FAC-A"):
    from fleet_ui.migrate import judge_old_site

    repo = tmp_path / "hub"
    repo.mkdir(exist_ok=True)
    if hub_line is not None:
        (repo / "site.env").write_text(hub_line + "\n", encoding="utf-8")
    calls = []

    def runner(cmd, input_text=None):
        calls.append(cmd)
        return reply

    return judge_old_site("172.22.13.17", repo=repo, runner=runner), calls


def test_judge_old_site_same_and_different(tmp_path):
    got, calls = _judge(tmp_path, _profiles_yaml("FAC-A"))
    assert got["verdict"] == "same"
    assert got["hub_ssid"] == "FAC-A"
    # 読むだけ。旧親の設定ファイルを cat する 1 回の ssh しか出さない
    assert len(calls) == 1
    assert "profiles.yaml" in calls[0][-1]
    cmd = calls[0][-1].replace("2>/dev/null", "")
    assert "rm " not in cmd
    assert ">" not in cmd
    got, _ = _judge(tmp_path, _profiles_yaml("FAC-B"))
    assert got["verdict"] == "different"
    assert got["old_keys"] == ["FAC-B"]


@pytest.mark.parametrize("reply", ["", "garbage: [", _profiles_yaml("A", "B")])
def test_judge_old_site_unreadable_or_ambiguous_is_unknown(tmp_path, reply):
    got, _ = _judge(tmp_path, reply)
    assert got["ok"] is True
    assert got["verdict"] == "unknown"


def test_judge_old_site_without_hub_factory_ssid_is_unknown(tmp_path):
    got, _ = _judge(tmp_path, _profiles_yaml("FAC-A"), hub_line="AP_SSID=x")
    assert got["verdict"] == "unknown"
    assert got["hub_ssid"] == ""
    assert "FACTORY_SSID" in got["message"]


def test_judge_old_site_rejects_unsafe_host_without_ssh():
    from fleet_ui.migrate import judge_old_site

    got = judge_old_site("host; rm -rf /", runner=lambda *a, **k: pytest.fail("ssh を呼んだ"))
    assert got["ok"] is False
    assert got["verdict"] == "unknown"


def test_take_child_keep_does_not_stop_erase_or_restart_anything(tmp_path):
    """同じ拠点(keep): plan も停止も消去も再開もしない。未送信の記録はそのまま。"""
    root = make_child_tree(tmp_path)
    before = tree_signature(root)
    runner = _recorder(_take_script, child=FakeChildHost(root))
    res, inv = _take(tmp_path, runner, ip="10.42.0.9", unsent="keep")
    assert res.ok, res.message
    k = _kinds(runner)
    assert not {"plan", "stop", "apply", "verify", "start"} & set(k)
    order = [x for x in k if x in ("key", "wifi", "align")]
    assert order == ["key", "wifi", "align"]
    assert runner.child.stdin_seen == []  # child_reset.py の本文を子へ流していない
    assert tree_signature(root) == before  # 疑似の子は 1 バイトも変わらない
    assert "未送信の記録も引き継ぎました" in res.message
    assert "zero2.local" in inv.read_text(encoding="utf-8")


def test_take_child_keep_wifi_failure_says_records_were_not_touched(tmp_path):
    root = make_child_tree(tmp_path)
    runner = _recorder(_take_script, child=FakeChildHost(root))
    res, _inv = _take(tmp_path, runner, unsent="keep", wait_ok=False)
    assert not res.ok
    assert "未送信の記録は消していません" in res.message
    assert "start" not in _kinds(runner)


def test_take_child_default_is_discard_and_bad_value_is_refused(tmp_path):
    root = make_child_tree(tmp_path)
    runner = _recorder(_take_script, child=FakeChildHost(root))
    res, _inv = _take(tmp_path, runner)  # 指定なし = 消す側(迷ったら漏らさない)
    assert res.ok
    assert "apply" in _kinds(runner)
    runner = _recorder(_take_script, child=FakeChildHost(root))
    (tmp_path / "second").mkdir()
    res, _inv = _take(tmp_path / "second", runner, unsent="whatever")
    assert not res.ok
    assert runner.calls == []


# --- 子の authorized_keys の末尾が改行でないとき(新旧どちらの鍵も無効になる) ---------------------


def _key_inner_for(tmp_path, pubkey):
    """take_child が子へ送るシェルの1行(入れ子 ssh の引数)を取り出す。"""
    import shlex

    repo = tmp_path / "new"
    (repo / ".kit").mkdir(parents=True)
    (repo / ".kit" / "ap-join.env").write_text(
        "AP_SSID=sibling-hub\nWIFI_AP_PSK=pskpskpsk\n", encoding="utf-8"
    )
    inv = repo / "fleet" / "children.conf"
    inv.parent.mkdir()
    inv.write_text("# empty\n", encoding="utf-8")

    def script(joined, remote):
        if joined.startswith("ssh") and "cat " in remote and "children.conf" in remote:
            return f"zero2\n{CAT_OK}\n"
        if "wlan0/address" in remote or "wlan0/address" in joined:
            return "aa:bb:cc:dd:ee:ff\n"
        if "authorized_keys" in remote:
            return f"{KEY_OK}\n"
        if "presence-hub-join" in remote or "connection up" in remote:
            return f"{WIFI_OK}\n"
        return ""

    runner = _recorder(script)
    known = tmp_path / "known_hosts"
    known.write_text("", encoding="utf-8")
    take_child(
        old_host="172.22.13.17", entry="zero2", repo=repo, pubkey=pubkey, runner=runner,
        wait_fn=lambda mac, **kw: __import__("fleet_ui.provision", fromlist=["x"]).StepResult(
            ok=True, message="復帰", output="10.42.0.9"),
        known_hosts=known, inventory_path=inv,
        remote_inventory="~/projects/presence-logger/fleet/children.conf",
    )
    for c in runner.calls:
        remote = c[-1]
        if "authorized_keys" in remote and "umask 077" in remote:
            # 外側の ssh ... 'ssh ... pi@zero2 <inner>' の <inner> を取り出す
            return shlex.split(remote)[-1]
    raise AssertionError("鍵を入れるシェルが送られていない")


def _run_key_inner(inner, home):
    import os
    import subprocess

    env = dict(os.environ, HOME=str(home))
    return subprocess.run(  # noqa: S603, S607
        ["bash", "-c", inner], env=env, capture_output=True, text=True  # noqa: S607
    )


@pytest.mark.parametrize("existing", [None, "", "ssh-ed25519 AAAA old1\nssh-ed25519 AAAA old2",
                                      "ssh-ed25519 AAAA old1\n"])
@pytest.mark.parametrize("pubkey", ["ssh-ed25519 AAAA newhub", "ssh-ed25519 AAAA it's #1 \"x\" $y"])
def test_key_shell_keeps_one_key_per_line(tmp_path, existing, pubkey):
    inner = _key_inner_for(tmp_path / "w", pubkey)
    home = tmp_path / "home"
    home.mkdir()
    keys = home / ".ssh" / "authorized_keys"
    if existing is not None:
        keys.parent.mkdir()
        keys.write_text(existing, encoding="utf-8")
    for _ in range(2):  # 冪等
        proc = _run_key_inner(inner, home)
        assert KEY_OK in proc.stdout, proc.stderr
    lines = keys.read_text("utf-8").split("\n")
    assert lines[-1] == ""
    want = [x for x in (existing or "").split("\n") if x] + [pubkey]
    assert lines[:-1] == want
