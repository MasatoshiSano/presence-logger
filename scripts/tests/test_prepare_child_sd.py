"""クローンした子SDへ、このハブの鍵と AP を書く処理の検証。

旧親が居ない／別工場だと入れ子 SSH は使えない。ホスト名と局番号は残す。
"""
import os
import re

import pytest

from scripts.tests import nm_vectors
from scripts.tests.child_tree import (
    KEEP_BY_ID,
    PASSWORD_MARK,
    PSK_MARK,
    SEND_LOG_NAME,
    make_child_tree,
    snapshot,
    tree_signature,
)
from scripts.tests.nm_readback import (
    assert_glib_roundtrip,
    assert_nm_roundtrip,
    assert_roundtrip,
    nm_read,
)
from scripts.tests.shellhelp import run_bash

SOURCE = "source scripts/prepare-child-sd.sh"
# ssh-keygen が鍵として読める、ダミー(秘密鍵は無い)の公開鍵。
NEWHUB = (
    "ssh-ed25519 "
    "AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoFKLy+9YVJVGGDwGNIC2k3rJSq"
    " newhub"
)


@pytest.fixture(autouse=True)
def _jail(tmp_path, monkeypatch):
    """child_reset が tmp_path の外(実機の SD・/home/pi)を向いたら拒否される柵。"""
    monkeypatch.setenv("CHILD_RESET_TEST_JAIL", str(tmp_path))


def _env(extra=None):
    env = dict(os.environ)
    if extra:
        env.update(extra)
    return env


def _child_root(tmp_path):
    root = tmp_path / "rootfs"
    home = root / "home" / "pi"
    home.mkdir(parents=True)
    (home / "id_names_config.json").write_text(
        '{"id_names":{"1":["H","T","1"]}}\n', encoding="utf-8"
    )
    (home / "hostname-keep").write_text("zero2\n", encoding="utf-8")
    return root


def _wifi_path(root):
    return (
        root / "etc" / "NetworkManager" / "system-connections" / "presence-hub-join.nmconnection"
    )


def _write_wifi(root, ssid, psk, *, check=True):
    """値は環境変数で渡す(TAB・引用符・末尾空白をシェルの引用に頼らず届ける)。"""
    return run_bash(
        f'{SOURCE}; child_sd_write_wifi "{root}" "$T_SSID" "$T_PSK"',
        env=_env({"T_SSID": ssid, "T_PSK": psk}),
        check=check,
    )


def test_find_root_from_media_tree(tmp_path):
    media = tmp_path / "media" / "usb"
    root = media / "rootfs"
    (root / "home" / "pi").mkdir(parents=True)
    (root / "home" / "pi" / "id_names_config.json").write_text("{}\n", encoding="utf-8")
    found = run_bash(
        f'{SOURCE}; child_sd_find_root "{tmp_path / "media"}"',
        env=_env(),
    ).stdout.strip()
    assert found == str(root)


def test_hub_sd_is_rejected(tmp_path):
    root = _child_root(tmp_path)
    etc = root / "etc" / "presence-logger"
    etc.mkdir(parents=True)
    (etc / "profiles.yaml").write_text("profiles: {}\n", encoding="utf-8")
    proc = run_bash(
        f'{SOURCE}; child_sd_is_child_root "{root}"',
        env=_env(),
        check=False,
    )
    assert proc.returncode != 0
    assert "ハブ" in proc.stderr


def test_prepare_writes_key_and_wifi_keeps_identity(tmp_path):
    root = _child_root(tmp_path)
    pub = tmp_path / "id_ed25519.pub"
    pub.write_text(f"{NEWHUB}\n", encoding="utf-8")
    run_bash(
        f'{SOURCE}; child_sd_prepare "{root}" "{pub}" sibling-hub ap-secret9',
        env=_env(),
    )
    keys = (root / "home" / "pi" / ".ssh" / "authorized_keys").read_text(encoding="utf-8")
    assert NEWHUB in keys
    wifi = (
        root / "etc" / "NetworkManager" / "system-connections"
        / "presence-hub-join.nmconnection"
    )
    # A-R1: 文字列一致ではなく、NM と GLib の読み手で元の値に読み戻せること。
    assert_roundtrip(wifi, "sibling-hub", "ap-secret9")
    assert nm_read(wifi)["ssid"] == "sibling-hub"
    assert "autoconnect-priority=200" in wifi.read_text(encoding="utf-8")
    assert oct(wifi.stat().st_mode & 0o777) == "0o600"
    assert (root / "home" / "pi" / "id_names_config.json").read_text(encoding="utf-8") == (
        '{"id_names":{"1":["H","T","1"]}}\n'
    )
    assert not (root / "etc" / "hostname").exists()


def test_prepare_does_not_duplicate_pubkey(tmp_path):
    root = _child_root(tmp_path)
    pub = tmp_path / "id_ed25519.pub"
    pub.write_text(f"{NEWHUB}\n", encoding="utf-8")
    run_bash(
        f'{SOURCE}; child_sd_install_pubkey "{root}" "{pub}"; '
        f'child_sd_install_pubkey "{root}" "{pub}"',
        env=_env(),
    )
    keys = (root / "home" / "pi" / ".ssh" / "authorized_keys").read_text(encoding="utf-8")
    assert keys.count(NEWHUB) == 1


@pytest.mark.parametrize(("ssid", "psk"), nm_vectors.OK)
def test_prepare_psk_with_hash_reads_back_intact(tmp_path, ssid, psk):
    """A-R2/R4/R5: `#` `;` `\\` `"` 先頭空白・末尾空白・非ASCII SSID・16進64桁。

    引用符で囲むと引用符ごと値になる(2026-09-25)。未引用でも `#` はコメントにならない。"""
    root = _child_root(tmp_path)
    _write_wifi(root, ssid, psk)
    assert_roundtrip(_wifi_path(root), ssid, psk)


@pytest.mark.parametrize(("ssid", "psk"), nm_vectors.OK)
def test_prepare_ssid_psk_lines_are_not_quoted(tmp_path, ssid, psk):
    """A-R3: 引用符で囲まない(再発防止。読み戻しの補助)。"""
    root = _child_root(tmp_path)
    _write_wifi(root, ssid, psk)
    lines = _wifi_path(root).read_text(encoding="utf-8").splitlines()
    for key in ("ssid=", "psk="):
        (line,) = [ln for ln in lines if ln.startswith(key)]
        if not (ssid.startswith('"') or psk.startswith('"')):
            assert not line[len(key):].startswith('"'), line


def test_prepare_writes_bytes_form_for_non_ascii_ssid(tmp_path):
    """A-R4: 非ASCII は NM 自身と同じバイト列形式。"""
    root = _child_root(tmp_path)
    _write_wifi(root, "工場-hub", "plain-pass-1")
    body = _wifi_path(root).read_text(encoding="utf-8")
    assert "ssid=229;183;165;229;160;180;45;104;117;98;\n" in body
    assert_nm_roundtrip(_wifi_path(root), "工場-hub", "plain-pass-1")


def test_prepare_semicolon_in_ssid_is_escaped_like_nm(tmp_path):
    """A-R5: セミコロンは二重バックスラッシュ付きで書く(NM と同じ)。

    片方だけだと NM が SSID ごと落とす。"""
    root = _child_root(tmp_path)
    _write_wifi(root, "a;b", "plain-pass-1")
    body = _wifi_path(root).read_text(encoding="utf-8")
    assert "ssid=a\\\\;b\n" in body
    assert_roundtrip(_wifi_path(root), "a;b", "plain-pass-1")


def test_nm_reads_hand_written_bytes_form_ssid(tmp_path):
    """A-R6: ヘルパ自体の前提。手書きのバイト列形式を NM が `trail ` として読む。"""
    f = tmp_path / "hand.nmconnection"
    f.write_text(
        "[connection]\nid=presence-hub-join\ntype=wifi\n\n"
        "[wifi]\nmode=infrastructure\nssid=116;114;97;105;108;32;\n\n"
        "[wifi-security]\nkey-mgmt=wpa-psk\npsk=plain-pass-1\n",
        encoding="utf-8",
    )
    assert nm_read(f)["ssid"] == "trail "
    assert_glib_roundtrip(f, "trail ", "plain-pass-1")


@pytest.mark.parametrize("bad", nm_vectors.BAD_PSK)
def test_prepare_rejects_psk_wpa_forbids(tmp_path, bad):
    """A-R7: 書く前に拒否。前のファイルを壊さない。エラー文に PSK を含めない。"""
    root = _child_root(tmp_path)
    _write_wifi(root, "sibling-hub", "ap-secret9")
    before = _wifi_path(root).read_bytes()
    proc = _write_wifi(root, "sibling-hub", bad, check=False)
    assert proc.returncode != 0
    assert _wifi_path(root).read_bytes() == before
    assert bad not in proc.stdout + proc.stderr


def test_prepare_bad_psk_creates_no_file(tmp_path):
    """A-R7: 前のファイルが無いときは、ファイルを作らない。"""
    root = _child_root(tmp_path)
    proc = _write_wifi(root, "sibling-hub", "short12", check=False)
    assert proc.returncode != 0
    assert not _wifi_path(root).exists()


@pytest.mark.parametrize("bad", nm_vectors.BAD_SSID)
def test_prepare_rejects_ssid_outside_1_to_32_bytes(tmp_path, bad):
    """A-R8: 空、33 バイト以上(非ASCII はバイト数で数える)。"""
    root = _child_root(tmp_path)
    if bad == "":
        # ssid="${2:?}" が空を止めるので、関数へは空文字を明示的に渡す形で確認する
        proc = run_bash(
            f'{SOURCE}; child_sd_write_wifi "{root}" "" "plain-pass-1"',
            env=_env(),
            check=False,
        )
    else:
        proc = _write_wifi(root, bad, "plain-pass-1", check=False)
    assert proc.returncode != 0
    assert not _wifi_path(root).exists()


def test_prepare_reports_and_repairs_legacy_quoted_profile(tmp_path):
    """A-R9: 旧書式(引用符つき)の SD は上書きで直り、直したことを表示する。"""
    root = _child_root(tmp_path)
    wifi = _wifi_path(root)
    wifi.parent.mkdir(parents=True)
    wifi.write_text(
        "[connection]\nid=presence-hub-join\ntype=wifi\n\n"
        '[wifi]\nmode=infrastructure\nssid="sibling-hub"\n\n'
        '[wifi-security]\nkey-mgmt=wpa-psk\npsk="ap-secret9"\n',
        encoding="utf-8",
    )
    proc = _write_wifi(root, "sibling-hub", "ap-secret9")
    assert "以前の書式（引用符つき）" in proc.stdout
    assert_roundtrip(wifi, "sibling-hub", "ap-secret9")


def test_prepare_says_nothing_about_legacy_when_profile_is_clean(tmp_path):
    root = _child_root(tmp_path)
    _write_wifi(root, "sibling-hub", "ap-secret9")
    proc = _write_wifi(root, "sibling-hub", "ap-secret9")  # 2回目: 新書式が既にある
    assert "以前の書式" not in proc.stdout
    fresh = _write_wifi(_child_root(tmp_path / "other"), "sibling-hub", "ap-secret9")
    assert "以前の書式" not in fresh.stdout


def test_sudo_reexec_passes_pubkey_and_home():
    from pathlib import Path
    text = Path("scripts/prepare-child-sd.sh").read_text(encoding="utf-8")
    assert 'sudo env CHILD_SD_PUBKEY="$pub" HOME="$HOME"' in text
    assert 'sudo bash "$PREPARE_REPO_DIR/scripts/prepare-child-sd.sh" "$root"' not in text
    assert "トップの番号 3 はありません" in text
    assert "1) すでに動いている子を移す" in text


def test_prepare_disables_old_wifi_autoconnect(tmp_path):
    root = _child_root(tmp_path)
    conn = root / "etc" / "NetworkManager" / "system-connections"
    conn.mkdir(parents=True)
    old = conn / "old-hub.nmconnection"
    old.write_text(
        "[connection]\nid=presence-hub\ntype=wifi\nautoconnect=true\n",
        encoding="utf-8",
    )
    pub = tmp_path / "id_ed25519.pub"
    pub.write_text(f"{NEWHUB}\n", encoding="utf-8")
    run_bash(
        f'{SOURCE}; child_sd_prepare "{root}" "{pub}" sibling-hub ap-secret9',
        env=_env(),
    )
    body = old.read_text(encoding="utf-8")
    assert "autoconnect=false" in body
    assert "autoconnect=true" not in body


def test_sd_wifi_profile_never_gives_up_reconnecting(tmp_path):
    """NetworkManager の既定は4回で自動接続を諦める。子には無限再試行が要る。

    2026-09-23 の AP パスワード切替で、既定のまま4回失敗した子2台が
    自動接続を放棄し、電波が正しく戻っても再試行しなくなった。復旧には
    物理的な電源再投入が必要だった。SD に書くプロファイルも同じ穴を持つ。
    """
    root = _child_root(tmp_path)
    _write_wifi(root, "sibling-hub", "ap-secret9")
    # A-R10: NM 自身の読み手が autoconnect-retries=0 として読むこと。
    from scripts.tests.nm_readback import _nmcli, _pick

    proc = _nmcli(
        ["connection", "modify", "connection.autoconnect-priority", "200"],
        stdin=_wifi_path(root).read_text(encoding="utf-8"),
    )
    assert _pick(proc.stdout)["autoconnect-retries"] == "0", "4回で諦めると電源再投入が要る"


# --- B2: 記録の送り先を付け替え先ハブの AP_GW_IP に揃える(設計 §2.4 (ii)) ----------------


def _send_target(root):
    return root / "home" / "pi" / "send_target_config.json"


def _dropin(root):
    return (
        root / "etc" / "systemd" / "system" / "child-csv-to-mqtt.service.d" / "10-hub-gw.conf"
    )


def _prepare_with_gw(root, tmp_path, gw, *, check=True):
    pub = tmp_path / "id_ed25519.pub"
    pub.write_text(f"{NEWHUB}\n", encoding="utf-8")
    return run_bash(
        f'{SOURCE}; child_sd_prepare "{root}" "{pub}" sibling-hub ap-secret9 "{gw}"',
        env=_env(),
        check=check,
    )


def test_prepare_aligns_json_host_and_writes_dropin_for_non_default_gw(tmp_path):
    """B2-T12: host だけが変わり、他のキー・所有者・モードは保たれる。"""
    import json
    import stat

    root = _child_root(tmp_path)
    original = {"host": "10.42.0.1", "password": "dummy-pass", "enabled": True, "port": 1883}
    cfg = _send_target(root)
    cfg.write_text(json.dumps(original), encoding="utf-8")
    cfg.chmod(0o640)
    before = cfg.stat()
    proc = _prepare_with_gw(root, tmp_path, "10.42.1.1")
    assert json.loads(cfg.read_text(encoding="utf-8")) == {**original, "host": "10.42.1.1"}
    after = cfg.stat()
    assert stat.S_IMODE(after.st_mode) == 0o640
    assert (after.st_uid, after.st_gid) == (before.st_uid, before.st_gid)
    assert _dropin(root).read_text(encoding="utf-8") == (
        "[Service]\nEnvironment=MQTT_HOST=10.42.1.1\n"
    )
    assert stat.S_IMODE(_dropin(root).stat().st_mode) == 0o644
    assert "10.42.0.1" in proc.stdout  # 「旧 → 新」を表示
    assert "10.42.1.1" in proc.stdout


def test_prepare_default_gw_resets_host_and_removes_existing_dropin(tmp_path):
    """B2-T13: 既定のハブへ戻す向き。"""
    import json

    root = _child_root(tmp_path)
    _send_target(root).write_text('{"host": "10.42.1.1", "password": "x"}', encoding="utf-8")
    _dropin(root).parent.mkdir(parents=True)
    _dropin(root).write_text("[Service]\nEnvironment=MQTT_HOST=10.42.1.1\n", encoding="utf-8")
    _prepare_with_gw(root, tmp_path, "10.42.0.1")
    assert json.loads(_send_target(root).read_text(encoding="utf-8")) == {
        "host": "10.42.0.1", "password": "x",
    }
    assert not _dropin(root).exists()


def test_prepare_default_gw_without_dropin_is_fine(tmp_path):
    root = _child_root(tmp_path)
    _prepare_with_gw(root, tmp_path, "10.42.0.1")
    assert not _dropin(root).exists()


def test_prepare_without_json_creates_only_host(tmp_path):
    """B2-T14: enabled を足さない(勝手に送信を始めない)。"""
    import json

    root = _child_root(tmp_path)
    assert not _send_target(root).exists()
    _prepare_with_gw(root, tmp_path, "10.42.1.1")
    assert json.loads(_send_target(root).read_text(encoding="utf-8")) == {"host": "10.42.1.1"}


def test_prepare_default_arg_is_default_gw(tmp_path):
    """既存の4引数呼び出しは既定(10.42.0.1)に揃える。"""
    import json

    root = _child_root(tmp_path)
    pub = tmp_path / "id_ed25519.pub"
    pub.write_text(f"{NEWHUB}\n", encoding="utf-8")
    run_bash(
        f'{SOURCE}; child_sd_prepare "{root}" "{pub}" sibling-hub ap-secret9',
        env=_env(),
    )
    assert json.loads(_send_target(root).read_text(encoding="utf-8")) == {"host": "10.42.0.1"}


def test_prepare_broken_json_is_not_overwritten_and_no_dropin(tmp_path):
    root = _child_root(tmp_path)
    _send_target(root).write_text("{broken", encoding="utf-8")
    proc = _prepare_with_gw(root, tmp_path, "10.42.1.1", check=False)
    assert proc.returncode != 0
    assert "壊れている" in proc.stderr
    assert _send_target(root).read_text(encoding="utf-8") == "{broken"
    assert not _dropin(root).exists()


def _snapshot(root):
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


@pytest.mark.parametrize("broken", ["{broken", "[1, 2]"])
def test_prepare_broken_json_changes_nothing_on_the_sd(tmp_path, broken):
    """JSON の検査は何かを書く前。壊れていたら鍵・Wi-Fi・他 Wi-Fi・drop-in のどれも変えない。"""
    root = _child_root(tmp_path)
    conn = root / "etc" / "NetworkManager" / "system-connections"
    conn.mkdir(parents=True)
    (conn / "old-hub.nmconnection").write_text(
        "[connection]\nid=presence-hub\ntype=wifi\nautoconnect=true\n", encoding="utf-8"
    )
    _send_target(root).write_text(broken, encoding="utf-8")
    before = _snapshot(root)
    proc = _prepare_with_gw(root, tmp_path, "10.42.1.1", check=False)
    assert proc.returncode != 0
    assert "壊れている" in proc.stderr
    assert _snapshot(root) == before
    assert not _wifi_path(root).exists()
    assert not (root / "home" / "pi" / ".ssh" / "authorized_keys").exists()
    assert not _dropin(root).exists()


@pytest.mark.parametrize("bad", ["10.42.1", "10.42.1.256", "10.42.01.1", "10.42.1.1; rm", "x"])
def test_prepare_rejects_non_ipv4_gw_and_writes_nothing(tmp_path, bad):
    root = _child_root(tmp_path)
    proc = _prepare_with_gw(root, tmp_path, bad, check=False)
    assert proc.returncode != 0
    assert "AP_GW_IP" in proc.stderr
    assert not _send_target(root).exists()
    assert not _dropin(root).exists()


def test_align_send_target_keeps_non_ascii_values_intact(tmp_path):
    import json

    root = _child_root(tmp_path)
    _send_target(root).write_text(
        json.dumps({"host": "10.42.0.1", "note": "工場A"}, ensure_ascii=False), encoding="utf-8"
    )
    run_bash(f'{SOURCE}; child_sd_align_send_target "{root}" 10.42.1.1', env=_env())
    assert json.loads(_send_target(root).read_text(encoding="utf-8"))["note"] == "工場A"


def _site_env_repo(tmp_path, text):
    repo = tmp_path / "hub"
    repo.mkdir(exist_ok=True)
    if text is not None:
        (repo / "site.env").write_text(text, encoding="utf-8")
    return repo


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("AP_SSID=x\nAP_GW_IP=10.42.1.1\n", "10.42.1.1"),
        ('AP_GW_IP="10.42.2.1"\n', "10.42.2.1"),
        ("AP_SSID=x\n", "10.42.0.1"),
        ("AP_GW_IP=\n", "10.42.0.1"),
        (None, "10.42.0.1"),  # site.env が無い
    ],
)
def test_hub_gw_ip_reads_site_env_or_defaults(tmp_path, text, expected):
    """B2-T1(bash 側): python の load_ap_gw_ip と同じ表。"""
    repo = _site_env_repo(tmp_path, text)
    out = run_bash(f'{SOURCE}; child_sd_hub_gw_ip "{repo}"', env=_env()).stdout.strip()
    assert out == expected


@pytest.mark.parametrize("bad", ["10.42.1", "10.42.1.256", "10.42.01.1", "10.42.1.1/24", "abc"])
def test_hub_gw_ip_rejects_invalid(tmp_path, bad):
    repo = _site_env_repo(tmp_path, f"AP_GW_IP={bad}\n")
    proc = run_bash(f'{SOURCE}; child_sd_hub_gw_ip "{repo}"', env=_env(), check=False)
    assert proc.returncode != 0
    assert "AP_GW_IP" in proc.stderr


def test_hub_gw_ip_matches_python_loader(tmp_path):
    """bash と python の二重実装がずれていない。"""
    from fleet_ui.send_target import load_ap_gw_ip

    for text in ("AP_GW_IP=10.42.1.1\n", "AP_SSID=x\n", 'AP_GW_IP="10.42.9.1"\n'):
        repo = _site_env_repo(tmp_path, text)
        out = run_bash(f'{SOURCE}; child_sd_hub_gw_ip "{repo}"', env=_env()).stdout.strip()
        assert out == load_ap_gw_ip(repo)


def test_main_reads_site_env_gw_and_passes_it_to_the_sudo_reexec():
    """B2-T15: 値は1回だけ読み、sudo env の再実行へ引数で渡す(site.env を再読しない)。"""
    from pathlib import Path

    text = Path("scripts/prepare-child-sd.sh").read_text(encoding="utf-8")
    assert 'child_sd_hub_gw_ip "$PREPARE_REPO_DIR"' in text
    assert 'sudo env CHILD_SD_PUBKEY="$pub" HOME="$HOME"' in text
    assert '"$PREPARE_REPO_DIR/scripts/prepare-child-sd.sh" "$root" "$gw"' in text
    assert 'child_sd_prepare "$root" "$pub" "$ssid" "$psk" "$gw"' in text


# --- 子に溜まった未送信の記録のリセット(Wi-Fi・鍵より先に空にする) ---------------------------

# prepare が意図して書き換えるもの(K4 の host、K6 Wi-Fi、K7 鍵、K8 drop-in)以外は 1 バイトも変わらない  # noqa: E501
_PREPARE_WRITES = {"K4", "K6", "K7", "K8"}


def _untouched_paths():
    return [p for k, paths in KEEP_BY_ID.items() if k not in _PREPARE_WRITES for p in paths]


def _pub(tmp_path):
    pub = tmp_path / "id_ed25519.pub"
    pub.write_text(f"{NEWHUB}\n", encoding="utf-8")
    return pub


def test_prepare_resets_before_wifi_and_keeps_everything_else(tmp_path):
    root = make_child_tree(tmp_path)
    keep_before = snapshot(root, _untouched_paths())
    proc = run_bash(
        f'{SOURCE}; child_sd_prepare "{root}" "{_pub(tmp_path)}" sibling-hub ap-secret9 10.42.1.1',
        env=_env(),
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    h = root / "home" / "pi"
    # R1〜R4 が空
    assert not (h / "outbox" / "a.csv").exists()
    assert not list(h.glob("ack.db*"))
    assert not list((h / "nacked").iterdir())
    assert f'"{SEND_LOG_NAME}": 5' in (h / "send_target_state.json").read_text("utf-8")
    # K は一致。sent/ と outbox の *.csv 以外も残る
    assert snapshot(root, _untouched_paths()) == keep_before
    assert (h / "sent" / "old.csv").exists()
    assert (h / "outbox" / "note.txt").exists()
    # Wi-Fi・鍵・送り先は従来どおり
    wifi = _wifi_path(root)
    assert_roundtrip(wifi, "sibling-hub", "ap-secret9")
    assert NEWHUB in (h / ".ssh" / "authorized_keys").read_text("utf-8")
    cfg = (h / "send_target_config.json").read_text("utf-8")
    assert "10.42.1.1" in cfg
    assert PASSWORD_MARK in cfg
    assert PSK_MARK not in proc.stdout + proc.stderr
    assert "ap-secret9" not in proc.stdout + proc.stderr


def test_prepare_writes_no_wifi_or_key_when_reset_fails(tmp_path):
    """リセットが失敗した木(outbox がリンク)では、AP も鍵も書かない。"""
    root = make_child_tree(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.csv").write_text("precious\n", encoding="utf-8")
    ob = root / "home" / "pi" / "outbox"
    for p in ob.iterdir():
        p.unlink()
    ob.rmdir()
    ob.symlink_to(outside)
    wifi = _wifi_path(root)
    keys = root / "home" / "pi" / ".ssh" / "authorized_keys"
    wifi_before, keys_before = wifi.read_text("utf-8"), keys.read_text("utf-8")
    before = tree_signature(root)
    proc = run_bash(
        f'{SOURCE}; child_sd_prepare "{root}" "{_pub(tmp_path)}" sibling-hub ap-secret9',
        env=_env(),
        check=False,
    )
    assert proc.returncode != 0
    assert wifi.read_text("utf-8") == wifi_before  # 新しい AP は書かれていない
    assert keys.read_text("utf-8") == keys_before
    assert "sibling-hub" not in wifi.read_text("utf-8")
    assert (outside / "keep.csv").read_text("utf-8") == "precious\n"
    assert tree_signature(root) == before


def test_prepare_on_a_tree_with_nothing_to_reset_still_works(tmp_path):
    root = _child_root(tmp_path)  # 既存テストと同じ最小の木
    proc = run_bash(
        f'{SOURCE}; child_sd_prepare "{root}" "{_pub(tmp_path)}" sibling-hub ap-secret9',
        env=_env(),
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not (root / "home" / "pi" / "send_target_state.json").exists()  # 勝手に作らない


def test_confirm_with_nothing_to_erase_does_not_ask(tmp_path):
    root = make_child_tree(
        tmp_path, outbox=False, nacked=False, ackdb_pending=None, send_logs=False
    )
    proc = run_bash(f'{SOURCE}; child_sd_reset_confirm "{root}"', env=_env(), check=False)
    assert proc.returncode == 0, proc.stderr
    assert "消すものはありません" in proc.stdout
    assert "消える: なし" in proc.stdout


def test_confirm_without_tty_or_yes_refuses_and_changes_nothing(tmp_path):
    root = make_child_tree(tmp_path)
    before = tree_signature(root)
    proc = run_bash(f'{SOURCE}; child_sd_reset_confirm "{root}"', env=_env(), check=False,
                    stdin="y\n")
    assert proc.returncode != 0
    assert "CHILD_SD_RESET_YES=1" in proc.stderr
    assert tree_signature(root) == before
    # 件数と 4 区分は表示される(実測の数字)
    assert "引き継ぐ:" in proc.stdout
    assert "消える:" in proc.stdout
    assert "変わる:" in proc.stdout
    assert "変わらない:" in proc.stdout
    assert "3 行" in proc.stdout


def test_confirm_with_yes_env_proceeds_without_reading(tmp_path):
    root = make_child_tree(tmp_path)
    proc = run_bash(
        f'{SOURCE}; child_sd_reset_confirm "{root}"',
        env=_env({"CHILD_SD_RESET_YES": "1"}),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "確認なしで消します" in proc.stdout


@pytest.mark.parametrize(("answer", "rc_zero"), [("y\n", True), ("Y\n", True), ("n\n", False),
                                                ("\n", False), ("", False)])
def test_confirm_reads_y_from_a_terminal_only(tmp_path, answer, rc_zero):
    root = make_child_tree(tmp_path)
    before = tree_signature(root)
    proc = run_bash(
        f'{SOURCE}; child_sd_reset_is_tty() {{ return 0; }}; child_sd_reset_confirm "{root}"',
        env=_env(),
        check=False,
        stdin=answer,
    )
    assert (proc.returncode == 0) is rc_zero
    assert tree_signature(root) == before  # 確認だけでは何も消さない


def test_confirm_fails_when_plan_cannot_be_taken(tmp_path):
    root = make_child_tree(tmp_path)
    hub = root / "etc" / "presence-logger"
    hub.mkdir(parents=True)
    (hub / "profiles.yaml").write_text("x", encoding="utf-8")
    proc = run_bash(f'{SOURCE}; child_sd_reset_confirm "{root}"', env=_env(), check=False)
    assert proc.returncode != 0
    assert "数えられませんでした" in proc.stderr


def test_verify_is_a_separate_process_and_a_no_op_apply_is_caught(tmp_path):
    """apply が何もしない版にすり替わっても、別プロセスの verify が残りを見つけて失敗する。"""
    root = make_child_tree(tmp_path)
    script = f"""{SOURCE}
child_sd_reset_run() {{
    if [ "$1" = apply ]; then
        echo "$1" >> "{tmp_path}/actions.log"
        echo CHILD_RESET_APPLIED        # 何も消さずに成功と言う
        return 0
    fi
    echo "$1" >> "{tmp_path}/actions.log"
    python3 scripts/lib/child_reset.py "$@"
}}
child_sd_reset_apply "{root}"
"""
    proc = run_bash(script, env=_env(), check=False)
    assert proc.returncode != 0
    assert "読み戻しで空を確認できませんでした" in proc.stderr
    assert (tmp_path / "actions.log").read_text("utf-8").split() == ["apply", "verify"]
    assert (root / "home" / "pi" / "outbox" / "a.csv").exists()


def test_reset_apply_runs_apply_then_verify_as_two_runs(tmp_path):
    root = make_child_tree(tmp_path)
    script = f"""{SOURCE}
child_sd_reset_run() {{
    echo "$1" >> "{tmp_path}/actions.log"
    python3 scripts/lib/child_reset.py "$@"
}}
child_sd_reset_apply "{root}"
"""
    proc = run_bash(script, env=_env(), check=False)
    assert proc.returncode == 0, proc.stderr
    assert (tmp_path / "actions.log").read_text("utf-8").split() == ["apply", "verify"]


def test_reset_apply_without_sentinel_is_failure(tmp_path):
    """終了コード 0 でも、最終行が番兵でなければ成功にしない。"""
    root = make_child_tree(tmp_path)
    proc = run_bash(
        f'{SOURCE}; child_sd_reset_run() {{ echo "ok"; return 0; }}; '
        f'child_sd_reset_apply "{root}"',
        env=_env(),
        check=False,
    )
    assert proc.returncode != 0
    assert "Wi-Fi 情報は書いていません" in proc.stderr


def test_main_confirms_before_it_writes_anything():
    """root で動く分岐では、確認(件数つき)→ 準備(消去 → 鍵 → Wi-Fi)の順。"""
    from scripts.tests.shellhelp import REPO_ROOT

    src = (REPO_ROOT / "scripts" / "prepare-child-sd.sh").read_text(encoding="utf-8")
    main = src[src.index("\nmain() {"):]
    assert main.index('child_sd_reset_confirm "$root"') < main.index('child_sd_prepare "$root"')
    prep = src[src.index("\nchild_sd_prepare() {"):src.index("\nmain() {")]
    order = ["child_sd_check_send_target", "child_sd_reset_apply", "child_sd_install_pubkey",
             "child_sd_write_wifi", "child_sd_align_send_target"]
    idx = [prep.index(f) for f in order]
    assert idx == sorted(idx)


def test_script_does_not_leak_psk_in_reset_messages(tmp_path):
    root = make_child_tree(tmp_path)
    proc = run_bash(
        f'{SOURCE}; child_sd_reset_confirm "{root}"; child_sd_reset_apply "{root}"',
        env=_env({"CHILD_SD_RESET_YES": "1"}),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert PSK_MARK not in proc.stdout + proc.stderr
    assert PASSWORD_MARK not in proc.stdout + proc.stderr


# --- 同じ工場Wi-Fiの拠点の子(CHILD_SD_CARRY_OVER=1): 未送信の記録を消さずに引き継ぐ ----------------  # noqa: E501


def test_carry_over_prepare_writes_wifi_and_key_but_leaves_every_record(tmp_path):
    root = make_child_tree(tmp_path)
    h = root / "home" / "pi"
    records_before = snapshot(root, [
        "home/pi/outbox/a.csv", "home/pi/ack.db", "home/pi/nacked/x.csv",
        "home/pi/send_target_state.json",
    ])
    proc = run_bash(
        f'{SOURCE}; child_sd_prepare "{root}" "{_pub(tmp_path)}" sibling-hub ap-secret9 10.42.1.1',
        env=_env({"CHILD_SD_CARRY_OVER": "1"}),
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert snapshot(root, [
        "home/pi/outbox/a.csv", "home/pi/ack.db", "home/pi/nacked/x.csv",
        "home/pi/send_target_state.json",
    ]) == records_before  # 1 バイトも・mtime も変わらない
    assert_roundtrip(_wifi_path(root), "sibling-hub", "ap-secret9")  # Wi-Fi と鍵は従来どおり
    assert NEWHUB in (h / ".ssh" / "authorized_keys").read_text("utf-8")


def test_carry_over_is_off_unless_exactly_one(tmp_path):
    for value in ("0", "", "yes", "true"):
        root = make_child_tree(tmp_path / f"v{value or 'empty'}")
        proc = run_bash(
            f'{SOURCE}; child_sd_prepare "{root}" "{_pub(tmp_path)}" sibling-hub ap-secret9',
            env=_env({"CHILD_SD_CARRY_OVER": value}),
            check=False,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert not (root / "home" / "pi" / "outbox" / "a.csv").exists(), f"{value!r} で消えていない"


def test_carry_over_notice_says_nothing_is_erased_and_shows_the_measured_count(tmp_path):
    root = make_child_tree(tmp_path)
    proc = run_bash(f'{SOURCE}; child_sd_carry_notice "{root}"', env=_env(), check=False)
    assert proc.returncode == 0, proc.stderr
    assert "消える: なし" in proc.stdout
    assert "未送信の記録も引き継ぎます" in proc.stdout
    assert (root / "home" / "pi" / "outbox" / "a.csv").exists()


def test_carry_over_notice_with_unreadable_tree_does_not_guess_a_count(tmp_path):
    proc = run_bash(f'{SOURCE}; child_sd_carry_notice "{tmp_path / "nope"}"', env=_env(), check=False)  # noqa: E501
    assert proc.returncode == 0, proc.stderr
    assert "消える: なし" in proc.stdout
    assert not re.search(r"\d+ 行", proc.stdout)


def test_confirm_shows_files_and_reason_with_count_before_asking(tmp_path):
    root = make_child_tree(tmp_path)
    proc = run_bash(
        f'{SOURCE}; child_sd_reset_is_tty() {{ return 0; }}; child_sd_reset_confirm "{root}"',
        env=_env(), check=False, stdin="n\n",
    )
    out = proc.stdout
    assert proc.returncode != 0  # n で止まる
    assert "対象のファイル:" in out
    assert "/home/pi/outbox/a.csv → 消す" in out
    assert "別の拠点の記録を、この拠点のOracleへ送らないため、未送信の記録" in out
    assert "件を消します" in out
    assert out.index("対象のファイル:") < out.index("件を消します")
    assert (root / "home" / "pi" / "outbox" / "a.csv").exists()  # 答える前も後も消えていない


def test_main_skips_the_erase_prompt_only_when_carrying_over():
    from scripts.tests.shellhelp import REPO_ROOT

    src = (REPO_ROOT / "scripts" / "prepare-child-sd.sh").read_text(encoding="utf-8")
    main = src[src.index("\nmain() {"):]
    assert main.index("child_sd_carry_notice") < main.index('child_sd_prepare "$root"')
    assert main.index('child_sd_reset_confirm "$root"') < main.index('child_sd_prepare "$root"')
    assert "CHILD_SD_CARRY_OVER" in main  # sudo の再実行にも引き継ぐ


# --- authorized_keys の末尾が改行でないとき(2026-11-12 実機: 新旧どちらの鍵も無効になった) ---

import shutil  # noqa: E402
import subprocess  # noqa: E402

_needs_keygen = pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="ssh-keygen が無い")


def _gen_pubs(tmp_path, n):
    """ダミーの本物の ed25519 公開鍵(tmp の中だけ。実機の ~/.ssh には触れない)。"""
    out = []
    for i in range(n):
        base = tmp_path / f"dummy{i}"
        subprocess.run(  # noqa: S603
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", f"dummy{i}", "-f", str(base)],  # noqa: S607
            check=True,
        )
        out.append(base.with_suffix(".pub").read_text("utf-8").strip())
    return out


def _keys_path(root):
    return root / "home" / "pi" / ".ssh" / "authorized_keys"


def _install(root, pub, env=None):
    return run_bash(
        f'{SOURCE}; child_sd_install_pubkey "{root}" "{pub}"',
        env=env or _env(),
        check=False,
    )


def _assert_each_line_valid(path, expected):
    lines = path.read_text("utf-8").split("\n")
    assert lines[-1] == ""  # 最後は改行で終わる
    lines = lines[:-1]
    assert lines == expected  # 連結も余計な空行も無い
    for ln in lines:
        subprocess.run(  # noqa: S603, S607
            ["ssh-keygen", "-lf", "/dev/stdin"],  # noqa: S607
            input=ln, text=True, capture_output=True, check=True,
        )


@_needs_keygen
def test_append_to_file_without_trailing_newline(tmp_path):
    root = _child_root(tmp_path)
    old = _gen_pubs(tmp_path, 4)
    new, olds = old[3], old[:3]
    keys = _keys_path(root)
    keys.parent.mkdir(parents=True)
    keys.write_text("\n".join(olds), encoding="utf-8")  # 3行・末尾の改行なし
    pub = tmp_path / "new.pub"
    pub.write_text(new + "\n", encoding="utf-8")
    proc = _install(root, pub)
    assert proc.returncode == 0, proc.stderr
    _assert_each_line_valid(keys, [*olds, new])


@_needs_keygen
def test_append_to_file_with_trailing_newline_adds_no_blank_line(tmp_path):
    root = _child_root(tmp_path)
    old = _gen_pubs(tmp_path, 3)
    keys = _keys_path(root)
    keys.parent.mkdir(parents=True)
    keys.write_text("\n".join(old[:2]) + "\n", encoding="utf-8")
    pub = tmp_path / "new.pub"
    pub.write_text(old[2] + "\n", encoding="utf-8")
    assert _install(root, pub).returncode == 0
    _assert_each_line_valid(keys, old)


@_needs_keygen
@pytest.mark.parametrize("existing", [None, ""])
def test_append_to_missing_or_empty_file(tmp_path, existing):
    root = _child_root(tmp_path)
    (new,) = _gen_pubs(tmp_path, 1)
    keys = _keys_path(root)
    if existing is not None:
        keys.parent.mkdir(parents=True)
        keys.write_text(existing, encoding="utf-8")
    pub = tmp_path / "new.pub"
    pub.write_text(new + "\n", encoding="utf-8")
    assert _install(root, pub).returncode == 0
    _assert_each_line_valid(keys, [new])


@_needs_keygen
def test_already_present_key_is_not_appended_even_without_newline_or_with_crlf(tmp_path):
    root = _child_root(tmp_path)
    a, b = _gen_pubs(tmp_path, 2)
    keys = _keys_path(root)
    keys.parent.mkdir(parents=True)
    keys.write_text(f"{a}\r\n{b}", encoding="utf-8")  # CRLF + 末尾改行なし
    pub = tmp_path / "new.pub"
    pub.write_text(f"  {b}  \r\n", encoding="utf-8")  # 前後の空白と CR
    before = keys.read_bytes()
    proc = _install(root, pub)
    assert proc.returncode == 0, proc.stderr
    assert keys.read_bytes() == before
    assert "既に入っています" in proc.stdout


@_needs_keygen
def test_crlf_pubkey_file_is_written_without_cr_and_is_idempotent(tmp_path):
    root = _child_root(tmp_path)
    old = _gen_pubs(tmp_path, 2)
    keys = _keys_path(root)
    keys.parent.mkdir(parents=True)
    keys.write_text(old[0], encoding="utf-8")
    pub = tmp_path / "new.pub"
    pub.write_bytes(f"  {old[1]}  \r\n".encode())
    assert _install(root, pub).returncode == 0
    assert _install(root, pub).returncode == 0  # 2回目で行が増えない
    _assert_each_line_valid(keys, old)
    assert b"\r" not in keys.read_bytes()


def test_unreadable_readback_fails_and_does_not_claim_success(tmp_path):
    """読み戻しが失敗する(ssh-keygen が全部落ちる)ときは非0で『書きました』と言わない。"""
    root = _child_root(tmp_path)
    fake = tmp_path / "fakebin"
    fake.mkdir()
    (fake / "ssh-keygen").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    (fake / "ssh-keygen").chmod(0o755)
    proc = _install(root, _pub(tmp_path),
                    env=_env({"PATH": f"{fake}:{os.environ['PATH']}"}))
    assert proc.returncode != 0
    assert "公開鍵の書き込みを確認できませんでした" in proc.stderr
    assert "足しました" not in proc.stdout


@_needs_keygen
def test_broken_existing_line_is_reported_not_success(tmp_path):
    root = _child_root(tmp_path)
    (new,) = _gen_pubs(tmp_path, 1)
    keys = _keys_path(root)
    keys.parent.mkdir(parents=True)
    keys.write_text("ssh-ed25519 not-a-valid-key broken\n", encoding="utf-8")
    pub = tmp_path / "new.pub"
    pub.write_text(new + "\n", encoding="utf-8")
    proc = _install(root, pub)
    assert proc.returncode != 0
    assert "確認できませんでした" in proc.stderr
    assert "足しました" not in proc.stdout


# --- NUL バイト対策(2026-11-12 実機)と、書き込み完了の保証 ---

# 3e01ca6 時点の child_sd_verify_pubkey(NUL を見ない版)。回帰テストが効く証拠として残す。
_LEGACY_VERIFY = r'''
legacy_verify() {
    local dest="${1:?}" key="${2:?}" line n=0 found=0
    command -v ssh-keygen >/dev/null 2>&1 || return 1
    while IFS= read -r line || [ -n "$line" ]; do
        n=$((n + 1))
        line="$(printf '%s' "$line" | child_sd_trim_lines)"
        case "$line" in '' | '#'*) continue ;; esac
        if ! ssh-keygen -lf /dev/stdin <<<"$line" >/dev/null 2>&1; then
            return 1
        fi
        [ "$line" = "$key" ] && found=1
    done < "$dest"
    [ "$found" -eq 1 ]
}
'''


def _nul_keys_file(root, tmp_path):
    """4行目(最後の鍵)の行頭に NUL が92個付いた authorized_keys。(ファイル, 鍵4本)"""
    olds = _gen_pubs(tmp_path, 4)
    keys = _keys_path(root)
    keys.parent.mkdir(parents=True)
    body = "\n".join(olds[:3]).encode() + b"\n" + b"\0" * 92 + olds[3].encode() + b"\n"
    keys.write_bytes(body)
    return keys, olds


@_needs_keygen
def test_nul_in_existing_file_is_detected_stripped_and_backed_up(tmp_path):
    root = _child_root(tmp_path)
    keys, olds = _nul_keys_file(root, tmp_path)
    original = keys.read_bytes()
    pub = tmp_path / "new.pub"
    pub.write_text(NEWHUB + "\n", encoding="utf-8")
    proc = _install(root, pub)
    assert proc.returncode == 0, proc.stderr
    assert "NUL" in proc.stderr  # 警告
    assert b"\0" not in keys.read_bytes()
    _assert_each_line_valid(keys, [*olds, NEWHUB])
    baks = list(keys.parent.glob("authorized_keys.bak-*"))
    assert len(baks) == 1
    assert re.fullmatch(r"authorized_keys\.bak-\d{14}", baks[0].name)
    assert baks[0].read_bytes() == original  # 控えは元のバイト列のまま


@_needs_keygen
def test_clean_file_leaves_no_backup(tmp_path):
    root = _child_root(tmp_path)
    old = _gen_pubs(tmp_path, 1)
    keys = _keys_path(root)
    keys.parent.mkdir(parents=True)
    keys.write_text(old[0] + "\n", encoding="utf-8")
    pub = tmp_path / "new.pub"
    pub.write_text(NEWHUB + "\n", encoding="utf-8")
    assert _install(root, pub).returncode == 0
    assert list(keys.parent.glob("authorized_keys.bak-*")) == []


@_needs_keygen
def test_readback_fails_on_nul_even_if_every_line_looks_valid(tmp_path):
    root = _child_root(tmp_path)
    keys, olds = _nul_keys_file(root, tmp_path)
    proc = run_bash(
        f'{SOURCE}; child_sd_verify_pubkey "{keys}" "{olds[3]}"',
        env=_env(), check=False,
    )
    assert proc.returncode != 0
    assert "NUL" in proc.stderr


@_needs_keygen
def test_readback_rejects_line_not_starting_with_key_type(tmp_path):
    root = _child_root(tmp_path)
    (new,) = _gen_pubs(tmp_path, 1)
    keys = _keys_path(root)
    keys.parent.mkdir(parents=True)
    keys.write_text(f"{new}\ngarbage {new}\n", encoding="utf-8")
    proc = run_bash(
        f'{SOURCE}; child_sd_verify_pubkey "{keys}" "{new}"',
        env=_env(), check=False,
    )
    assert proc.returncode != 0


@_needs_keygen
def test_legacy_verify_missed_the_nul_so_the_regression_test_bites(tmp_path):
    """修正前の読み戻し(3e01ca6)は NUL 付きのファイルを『問題なし』と判定していた。"""
    root = _child_root(tmp_path)
    keys, olds = _nul_keys_file(root, tmp_path)
    legacy = run_bash(
        f'{SOURCE}; {_LEGACY_VERIFY} legacy_verify "{keys}" "{olds[3]}"',
        env=_env(), check=False,
    )
    assert legacy.returncode == 0  # 見逃す
    fixed = run_bash(
        f'{SOURCE}; child_sd_verify_pubkey "{keys}" "{olds[3]}"',
        env=_env(), check=False,
    )
    assert fixed.returncode != 0  # 今は見逃さない


def _fake_runner_bin(tmp_path, *, umount_ok=True, mounted_after=False):
    """sync / mountpoint / findmnt / udisksctl / umount の疑似。呼び出し順を calls.log へ。"""
    d = tmp_path / "runnerbin"
    d.mkdir(exist_ok=True)
    log = tmp_path / "calls.log"
    state = tmp_path / "unmounted"

    def w(name, body):
        p = d / name
        p.write_text("#!/bin/sh\n" + body, encoding="utf-8")
        p.chmod(0o755)

    w("sync", f'echo sync >> "{log}"\n')
    w("findmnt", 'echo /dev/fakesd2\n')
    # マウント済み。アンマウント成功後は(mounted_after でなければ)マウントでなくなる。
    w("mountpoint", f'[ -e "{state}" ] && exit 1\nexit 0\n')
    ok = f': > "{state}"\n' if not mounted_after else ""
    ret = "exit 0\n" if umount_ok else "exit 1\n"
    w("udisksctl", f'echo "udisksctl $*" >> "{log}"\n' + (ok if umount_ok else "") + ret)
    w("umount", f'echo "umount $*" >> "{log}"\n' + (ok if umount_ok else "") + ret)
    return d, log


def _finish(tmp_path, root, bin_dir, *, drop=()):
    # drop: PATH から見えなくする疑似コマンド(例: udisksctl が無い環境)
    for name in drop:
        (bin_dir / name).unlink()
    return run_bash(
        f'{SOURCE}; child_sd_finish_write "{root}"',
        env=_env({"PATH": f"{bin_dir}:{os.environ['PATH']}"}),
        check=False,
    )


def test_finish_syncs_then_unmounts(tmp_path):
    root = _child_root(tmp_path)
    bin_dir, log = _fake_runner_bin(tmp_path)
    proc = _finish(tmp_path, root, bin_dir)
    assert proc.returncode == 0, proc.stderr
    assert log.read_text("utf-8").split("\n")[:2] == ["sync", "udisksctl unmount -b /dev/fakesd2"]


def test_finish_falls_back_to_umount_without_udisksctl(tmp_path):
    root = _child_root(tmp_path)
    bin_dir, log = _fake_runner_bin(tmp_path)
    (bin_dir / "udisksctl").unlink()
    # 実機の udisksctl が見えないよう、PATH は疑似の置き場だけ(必要な道具は symlink で足す)。
    for tool in ("dirname", "cat", "sed", "tr", "grep", "head", "cut", "find", "id", "env", "bash"):
        real = shutil.which(tool)
        if real and not (bin_dir / tool).exists():
            (bin_dir / tool).symlink_to(real)
    proc = run_bash(
        f'{SOURCE}; child_sd_finish_write "{root}"',
        env=_env({"PATH": str(bin_dir)}),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert log.read_text("utf-8").split("\n")[:2] == ["sync", f"umount {root}"]


def test_unmount_failure_says_not_yet_and_fails(tmp_path):
    root = _child_root(tmp_path)
    bin_dir, log = _fake_runner_bin(tmp_path, umount_ok=False)
    proc = _finish(tmp_path, root, bin_dir)
    assert proc.returncode != 0
    assert "まだ外さないでください" in proc.stderr
    assert "外してよい" not in proc.stdout


def test_finish_with_failed_sync_fails(tmp_path):
    root = _child_root(tmp_path)
    bin_dir, log = _fake_runner_bin(tmp_path)
    (bin_dir / "sync").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    proc = _finish(tmp_path, root, bin_dir)
    assert proc.returncode != 0
    assert "まだ外さないでください" in proc.stderr
    assert "udisksctl" not in (log.read_text("utf-8") if log.exists() else "")


def test_main_order_is_write_then_sync_umount_then_remove_notice():
    """root で動く分岐では、書き込み → sync/umount → 『外してよい』の案内の順。"""
    from scripts.tests.shellhelp import REPO_ROOT

    src = (REPO_ROOT / "scripts" / "prepare-child-sd.sh").read_text(encoding="utf-8")
    main = src[src.index("\nmain() {"):]
    i_prep = main.index('child_sd_prepare "$root"')
    i_fin = main.index('child_sd_finish_write "$root"')
    i_ok = main.index("✅ 外してよい")
    assert i_prep < i_fin < i_ok
    assert "|| return 1" in main[i_fin:i_fin + 60]  # 失敗したら案内に進まない
    fin = src[src.index("\nchild_sd_finish_write() {"):src.index("\nchild_sd_not_yet() {")]
    assert fin.index("sync") < fin.index("udisksctl unmount") < fin.index("umount")


def test_wizard_tells_user_to_wait_for_ok_to_remove():
    from scripts.tests.shellhelp import REPO_ROOT

    src = (REPO_ROOT / "scripts" / "setup-children-wizard.sh").read_text(encoding="utf-8")
    assert src.count("外してよい") >= 2
