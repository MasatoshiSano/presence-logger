"""USB キット作成 (pack-hub-usb.sh) の検証。

キットに親の children.conf や Oracle パスワードが乗ると、新機が親と同じ子を
奪い合う / 秘密が USB に残る。載せないものの一覧はテストで固定する。
"""
import os
import stat
import textwrap

import pytest

from scripts.tests.shellhelp import REPO_ROOT, run_bash

SOURCE = "source scripts/pack-hub-usb.sh"


def _env(extra=None):
    env = dict(os.environ)
    # ドライバの有無は test_pack_hub_usb_driver.py で見る。ここの検証が
    # 実行機の ~/8821au の有無で結果を変えないよう、無くても通す。
    env.setdefault("PACK_ALLOW_NO_DRIVER", "1")
    # オフライン部品の作成はネットから約1GBを取る。既存の検証は触らせない
    # （作成を呼ぶ検証は test_pack_offline_* が PACK_OFFLINE_CMD に偽物を入れて見る）。
    env.setdefault("PACK_OFFLINE", "0")
    if extra:
        env.update(extra)
    return env


def test_rsync_excludes_cover_collision_and_secret_sources():
    out = run_bash(f"{SOURCE}; pack_rsync_excludes", env=_env()).stdout.split()
    for item in (
        ".venv",
        "site.env",
        "fleet/children.conf",
        "fleet/known_macs.json",
        "fleet/hidden_children.json",
        "*.db",
    ):
        assert item in out, f"{item} をキットに載せてはいけない"


def test_hub_images_do_not_include_detector():
    out = run_bash(f"{SOURCE}; pack_hub_images", env=_env()).stdout
    assert "mosquitto" in out
    assert "oracle-jdbc" in out
    assert "bridge" in out
    assert "detector" not in out


def test_strip_secrets_drops_oracle_and_ap_psk_keeps_factory_wifi():
    raw = textwrap.dedent("""\
        ORACLE_PASSWORD_HHC=super-secret
        WIFI_PSK_HIMEREAP=factory-psk
        WIFI_AP_PSK=old-ap-psk
        WALLET_PASSWORD_B=wallet
        WIFI_PSK_HOME=home-psk
        """)
    proc = run_bash(
        f"{SOURCE}; pack_strip_secrets",
        env=_env(),
        check=True,
        stdin=raw,
    )
    assert "ORACLE_PASSWORD_HHC" not in proc.stdout
    assert "WIFI_AP_PSK" not in proc.stdout
    assert "WALLET_PASSWORD_B" not in proc.stdout
    assert "WIFI_PSK_HIMEREAP=factory-psk" in proc.stdout
    assert "WIFI_PSK_HOME=home-psk" in proc.stdout


def test_pack_tree_drops_children_and_writes_empty_inventory(tmp_path):
    src = tmp_path / "src"
    dest = tmp_path / "usb"
    (src / "fleet").mkdir(parents=True)
    (src / "fleet" / "children.conf").write_text("zero2\npizero2w-2.local\n", encoding="utf-8")
    (src / "fleet" / "known_macs.json").write_text('{"a":1}\n', encoding="utf-8")
    (src / "fleet" / "hidden_children.json").write_text('{"hidden":[]}\n', encoding="utf-8")
    (src / "site.env").write_text("HUB_HOSTNAME=parent\n", encoding="utf-8")
    (src / ".venv" / "bin").mkdir(parents=True)
    (src / ".venv" / "bin" / "python").write_text("x", encoding="utf-8")
    (src / "keep.txt").write_text("ok\n", encoding="utf-8")
    (src / "inbox.db").write_text("db\n", encoding="utf-8")

    kit = dest / "presence-hub-kit"
    run_bash(
        f'{SOURCE}; pack_copy_tree "{src}" "{kit}/payload/presence-logger"',
        env=_env(),
    )
    payload = kit / "payload" / "presence-logger"
    assert (payload / "keep.txt").read_text(encoding="utf-8") == "ok\n"
    assert not (payload / "site.env").exists()
    assert not (payload / "fleet" / "children.conf").exists()
    assert not (payload / "fleet" / "known_macs.json").exists()
    assert not (payload / "fleet" / "hidden_children.json").exists()
    assert not (payload / ".venv").exists()
    assert not (payload / "inbox.db").exists()

    run_bash(f'{SOURCE}; pack_write_empty_children "{kit}/payload/presence-logger"', env=_env())
    children = (payload / "fleet" / "children.conf").read_text(encoding="utf-8")
    assert "zero2" not in children
    assert "pizero2w-2" not in children


def test_pack_writes_origin_from_parent_site_env(tmp_path):
    site = tmp_path / "site.env"
    site.write_text(
        textwrap.dedent("""\
            HUB_HOSTNAME=raspberrypi5
            FACTORY_IP=172.22.13.17/24
            AP_SSID=presence-hub
            PARENT_STA_NO1=996
            PARENT_STA_NO2=995
            PARENT_STA_NO3=994
            FACTORY_SSID=HIME-H-REAP
            FACTORY_GW=172.22.13.1
            FACTORY_DNS=10.166.1.70,10.166.1.17
            ORACLE_HOST=10.166.5.93
            ORACLE_PORT=1521
            ORACLE_SERVICE=HHC001
            ORACLE_USER=ZHH001
            ORACLE_TABLE=HF1RCM01
            """),
        encoding="utf-8",
    )
    origin = tmp_path / "origin.env"
    run_bash(
        f'{SOURCE}; pack_write_origin "{site}" "{origin}"',
        env=_env(),
    )
    body = origin.read_text(encoding="utf-8")
    assert "ORIGIN_HOSTNAME=raspberrypi5" in body
    assert "ORIGIN_FACTORY_IP=172.22.13.17/24" in body
    assert "ORIGIN_AP_SSID=presence-hub" in body
    assert "ORIGIN_PARENT_STA_NO1=996" in body
    assert "ORIGIN_FACTORY_SSID=HIME-H-REAP" in body
    assert "ORIGIN_FACTORY_GW=172.22.13.1" in body
    assert "ORIGIN_ORACLE_HOST=10.166.5.93" in body
    assert "ORIGIN_ORACLE_PORT=1521" in body


def test_pack_skips_docker_save_when_requested(tmp_path, fake_bin):
    fake_bin(
        "docker",
        'echo docker "$@" >> "$FAKE_LOG"; echo "docker should not run"; exit 1',
    )
    src = tmp_path / "src"
    src.mkdir()
    (src / "keep.txt").write_text("ok\n", encoding="utf-8")
    dest = tmp_path / "usb"
    site = tmp_path / "site.env"
    site.write_text(
        "HUB_HOSTNAME=parent\nFACTORY_IP=172.22.13.17/24\nAP_SSID=presence-hub\n"
        "PARENT_STA_NO1=1\nPARENT_STA_NO2=2\nPARENT_STA_NO3=3\n",
        encoding="utf-8",
    )
    secrets = tmp_path / "secrets.env"
    secrets.write_text("WIFI_PSK_HIMEREAP=x\nORACLE_PASSWORD_HHC=nope\n", encoding="utf-8")
    proc = run_bash(
        f'{SOURCE}; pack_hub_kit "{src}" "{dest}"',
        env=_env({
            "PACK_SKIP_DOCKER": "1",
            "PACK_SITE_ENV": str(site),
            "PACK_SECRETS": str(secrets),
            "PACK_DRIVER_SRC": "",
        }),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    log = (tmp_path / "calls.log").read_text(encoding="utf-8")
    assert "docker save" not in log
    kit = dest / "presence-hub-kit"
    assert "ORACLE_PASSWORD_HHC" not in (kit / ".kit" / "secrets.env.template").read_text(
        encoding="utf-8"
    )
    assert "WIFI_PSK_HIMEREAP=x" in (kit / ".kit" / "secrets.env.template").read_text(
        encoding="utf-8"
    )


def test_pack_copy_helper_is_runnable_with_bash_even_without_exec_bit(tmp_path):
    """FAT の USB は実行ビットが落ちる。bash copy-to-this-pi.sh で動くこと。"""
    src = tmp_path / "src"
    src.mkdir()
    dest = tmp_path / "usb"
    site = tmp_path / "site.env"
    site.write_text(
        "HUB_HOSTNAME=parent\nFACTORY_IP=172.22.13.17/24\nAP_SSID=presence-hub\n"
        "PARENT_STA_NO1=1\nPARENT_STA_NO2=2\nPARENT_STA_NO3=3\n",
        encoding="utf-8",
    )
    run_bash(
        f'{SOURCE}; pack_hub_kit "{src}" "{dest}"',
        env=_env({
            "PACK_SKIP_DOCKER": "1",
            "PACK_SITE_ENV": str(site),
            "PACK_SECRETS": str(tmp_path / "no-secrets"),
            # PSK なしは既定で中止になる。ここで見たいのは実行ビットの話なので明示的に通す。
            "PACK_ALLOW_NO_PSK": "1",
        }),
    )
    helper = dest / "presence-hub-kit" / "copy-to-this-pi.sh"
    assert helper.is_file()
    helper.chmod(helper.stat().st_mode & ~stat.S_IXUSR)
    assert not os.access(helper, os.X_OK)
    # 中身が bash で実行できること（実行ビット無し）
    assert helper.read_text(encoding="utf-8").startswith("#!/usr/bin/env bash")
    desktop = dest / "presence-hub-kit" / "このUSBからコピー.desktop"
    assert desktop.is_file()
    assert "copy-to-this-pi.sh" in desktop.read_text(encoding="utf-8")


def test_pack_does_not_copy_repo_copy_hub_script_as_payload_secret(tmp_path):
    # リポジトリの scripts/ は載せてよい。secrets の実体は載せない。
    src = tmp_path / "src"
    (src / "scripts").mkdir(parents=True)
    dest = tmp_path / "usb"
    site = tmp_path / "site.env"
    site.write_text(
        "HUB_HOSTNAME=parent\nFACTORY_IP=1.2.3.4/24\nAP_SSID=old\n"
        "PARENT_STA_NO1=1\nPARENT_STA_NO2=2\nPARENT_STA_NO3=3\n",
        encoding="utf-8",
    )
    # PACK_SECRETS を固定しないと、実機の /etc/presence-logger/secrets.env を
    # 読みにいく。あの実体は root:docker 600 なので、テストの結果が
    # 「どのマシンで走らせたか」で変わってしまう。
    host_secrets = tmp_path / "secrets.env"
    host_secrets.write_text(
        "ORACLE_PASSWORD_HHC=super-secret\nWIFI_PSK_HIMEREAP=factory-psk\n",
        encoding="utf-8",
    )
    run_bash(
        f'{SOURCE}; pack_hub_kit "{src}" "{dest}"',
        env=_env({
            "PACK_SKIP_DOCKER": "1",
            "PACK_SITE_ENV": str(site),
            "PACK_SECRETS": str(host_secrets),
        }),
    )
    secrets = (dest / "presence-hub-kit" / ".kit" / "secrets.env.template").read_text(
        encoding="utf-8"
    )
    assert "ORACLE_PASSWORD" not in secrets or "ORACLE_PASSWORD_HHC=" not in secrets
    # 実ファイルのパス確認用。REPO_ROOT はテスト実行場所
    assert REPO_ROOT.is_dir()


# --- secrets.env が読めないとき (2026-09-23 実機検証で発見) ---------------
#
# 実機の /etc/presence-logger/secrets.env は root:docker の 600。手順書どおり
# pi で pack すると grep が Permission denied を出すが、`|| true` に吸われて
# 0バイトのテンプレを書いたまま「✅」で終わっていた。工場WiFi の PSK が
# 載らないキットが現場へ出て、新機が工場網へ繋がろうとした段になって初めて
# 失敗する。クラウドのテストは stdin 経由で呼んでいたため永久に緑だった。

_as_root = os.geteuid() == 0
skip_if_root = pytest.mark.skipif(
    _as_root, reason="root は mode 000 も読めるので権限分岐を再現できない"
)


def _unreadable(tmp_path):
    p = tmp_path / "secrets.env"
    p.write_text(
        "ORACLE_PASSWORD_HHC=super-secret\nWIFI_PSK_HIMEREAP=factory-psk\n",
        encoding="utf-8",
    )
    p.chmod(0o000)
    return p


def test_pack_read_secrets_reports_missing_file(tmp_path):
    proc = run_bash(
        f'{SOURCE}; pack_read_secrets "{tmp_path}/none.env"',
        env=_env(),
        check=False,
    )
    assert proc.returncode == 2, "無いファイルと読めないファイルは区別する"


def test_pack_read_secrets_reads_directly_when_permitted(tmp_path):
    p = tmp_path / "secrets.env"
    p.write_text("WIFI_PSK_HIMEREAP=factory-psk\n", encoding="utf-8")
    proc = run_bash(f'{SOURCE}; pack_read_secrets "{p}"', env=_env(), check=True)
    assert "WIFI_PSK_HIMEREAP=factory-psk" in proc.stdout


@skip_if_root
def test_pack_read_secrets_escalates_to_sudo_when_unreadable(tmp_path, fake_bin):
    p = _unreadable(tmp_path)
    # 本物の sudo を呼ばせない。偽 sudo は pi のままなので mode 000 を
    # 読めない。root が読めたときの出力をそのまま返して代役にする。
    fake_bin(
        "sudo",
        'printf "ORACLE_PASSWORD_HHC=super-secret\\nWIFI_PSK_HIMEREAP=factory-psk\\n"',
    )
    proc = run_bash(f'{SOURCE}; pack_read_secrets "{p}"', env=_env(), check=False)
    assert proc.returncode == 0, proc.stderr
    assert "WIFI_PSK_HIMEREAP=factory-psk" in proc.stdout


@skip_if_root
def test_pack_fails_instead_of_writing_empty_secrets_template(tmp_path, fake_bin):
    """sudo も通らないなら、空テンプレの USB を作らずに止まること。"""
    src = tmp_path / "src"
    (src / "scripts").mkdir(parents=True)
    dest = tmp_path / "usb"
    site = tmp_path / "site.env"
    site.write_text(
        "HUB_HOSTNAME=parent\nFACTORY_IP=1.2.3.4/24\nAP_SSID=old\n"
        "PARENT_STA_NO1=1\nPARENT_STA_NO2=2\nPARENT_STA_NO3=3\n",
        encoding="utf-8",
    )
    p = _unreadable(tmp_path)
    fake_bin("sudo", "exit 1")  # sudo が拒否される環境
    proc = run_bash(
        f'{SOURCE}; pack_hub_kit "{src}" "{dest}"',
        env=_env({
            "PACK_SKIP_DOCKER": "1",
            "PACK_SITE_ENV": str(site),
            "PACK_SECRETS": str(p),
        }),
        check=False,
    )
    assert proc.returncode != 0, "読めなかったのに成功で終わってはいけない"
    assert "✅" not in proc.stdout, "失敗したのに成功マークを出してはいけない"
    tmpl = dest / "presence-hub-kit" / ".kit" / "secrets.env.template"
    assert not (tmpl.exists() and tmpl.stat().st_size == 0), \
        "0バイトのテンプレを残すと、壊れたキットが現場へ出る"


def _kit_inputs(tmp_path):
    src = tmp_path / "src"
    (src / "scripts").mkdir(parents=True)
    site = tmp_path / "site.env"
    site.write_text(
        "HUB_HOSTNAME=parent\nFACTORY_IP=1.2.3.4/24\nAP_SSID=old\n"
        "PARENT_STA_NO1=1\nPARENT_STA_NO2=2\nPARENT_STA_NO3=3\n",
        encoding="utf-8",
    )
    return src, site


def test_pack_stops_when_factory_psk_would_not_reach_the_new_hub(tmp_path):
    """PSK の無いキットは、現場で「繋がらない」になるまで誰も気づけない。"""
    src, site = _kit_inputs(tmp_path)
    secrets = tmp_path / "secrets.env"
    secrets.write_text("ORACLE_PASSWORD_HHC=only-oracle\n", encoding="utf-8")
    dest = tmp_path / "usb"
    proc = run_bash(
        f'{SOURCE}; pack_hub_kit "{src}" "{dest}"',
        env=_env({
            "PACK_SKIP_DOCKER": "1",
            "PACK_SITE_ENV": str(site),
            "PACK_SECRETS": str(secrets),
        }),
        check=False,
    )
    assert proc.returncode != 0
    assert "✅" not in proc.stdout


def test_pack_allows_no_psk_when_explicitly_requested(tmp_path):
    """別工場へ持っていくなど、PSK を載せない運用は明示的に通す。"""
    src, site = _kit_inputs(tmp_path)
    secrets = tmp_path / "secrets.env"
    secrets.write_text("ORACLE_PASSWORD_HHC=only-oracle\n", encoding="utf-8")
    dest = tmp_path / "usb"
    proc = run_bash(
        f'{SOURCE}; pack_hub_kit "{src}" "{dest}"',
        env=_env({
            "PACK_SKIP_DOCKER": "1",
            "PACK_SITE_ENV": str(site),
            "PACK_SECRETS": str(secrets),
            "PACK_ALLOW_NO_PSK": "1",
        }),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "PACK_ALLOW_NO_PSK" in proc.stderr


def test_driver_kit_carries_source_but_not_build_artifacts(tmp_path):
    """親機のカーネル向けビルド成果物を新機へ持ち込まない。

    make はソースより新しい .o を見ると再コンパイルを省くので、残留物が
    あると新機のカーネル向けに組み直されず、vermagic 不一致の .ko が出来る。
    """
    src = tmp_path / "8821au"
    (src / "os_dep" / "linux").mkdir(parents=True)
    (src / ".git").mkdir()
    (src / "os_dep" / "linux" / "usb_intf.c").write_text("src\n", encoding="utf-8")
    (src / "Makefile").write_text("all:\n", encoding="utf-8")
    (src / "install-driver.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    (src / "8821au.ko").write_text("stale module\n", encoding="utf-8")
    (src / "8821au.mod.c").write_text("stale\n", encoding="utf-8")
    (src / "Module.symvers").write_text("stale\n", encoding="utf-8")
    (src / "modules.order").write_text("stale\n", encoding="utf-8")
    (src / "os_dep" / "linux" / "usb_intf.o").write_text("stale obj\n", encoding="utf-8")
    (src / "os_dep" / "linux" / ".usb_intf.o.cmd").write_text("stale cmd\n", encoding="utf-8")
    (src / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

    dest = tmp_path / "kit-driver"
    run_bash(f'{SOURCE}; pack_copy_driver "{src}" "{dest}"', env=_env())

    assert (dest / "os_dep" / "linux" / "usb_intf.c").is_file(), "ソースは載せる"
    assert (dest / "Makefile").is_file()
    assert (dest / "install-driver.sh").is_file()
    for stale in (
        "8821au.ko",
        "8821au.mod.c",
        "Module.symvers",
        "modules.order",
        "os_dep/linux/usb_intf.o",
        "os_dep/linux/.usb_intf.o.cmd",
        ".git/HEAD",
    ):
        assert not (dest / stale).exists(), f"{stale} を新機へ持ち込んではいけない"


def test_pack_puts_preflight_at_kit_root(tmp_path):
    """新機にはまだリポジトリが無い。点検はキット直下から bash で走らせる。"""
    src = tmp_path / "src"
    src.mkdir()
    dest = tmp_path / "usb"
    site = tmp_path / "site.env"
    site.write_text(
        "HUB_HOSTNAME=parent\nFACTORY_IP=172.22.13.17/24\nAP_SSID=presence-hub\n"
        "PARENT_STA_NO1=1\nPARENT_STA_NO2=2\nPARENT_STA_NO3=3\n",
        encoding="utf-8",
    )
    run_bash(
        f'{SOURCE}; pack_hub_kit "{src}" "{dest}"',
        env=_env({
            "PACK_SKIP_DOCKER": "1",
            "PACK_SITE_ENV": str(site),
            "PACK_SECRETS": str(tmp_path / "no-secrets"),
            "PACK_ALLOW_NO_PSK": "1",
        }),
    )
    kit = dest / "presence-hub-kit"
    preflight = kit / "preflight-new-hub.sh"
    assert preflight.is_file()
    assert "preflight_docker_verdict" in preflight.read_text(encoding="utf-8")
    readme = (kit / "README.txt").read_text(encoding="utf-8")
    assert "/media/pi/USB8G/presence-hub-kit/preflight-new-hub.sh" in readme
    assert "/media/*/" not in readme


def _readme_after_pack(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    dest = tmp_path / "usb"
    dest.mkdir()
    site = tmp_path / "site.env"
    site.write_text("SITE_ID=x\n", encoding="utf-8")
    run_bash(
        f'{SOURCE}; pack_hub_kit "{src}" "{dest}"',
        env=_env({
            "PACK_SKIP_DOCKER": "1",
            "PACK_SITE_ENV": str(site),
            "PACK_SECRETS": str(tmp_path / "no-secrets"),
            "PACK_ALLOW_NO_PSK": "1",
        }),
    )
    return (dest / "presence-hub-kit" / "README.txt").read_text(encoding="utf-8")


def test_readme_step3_says_wizard_starts_automatically(tmp_path):
    readme = _readme_after_pack(tmp_path)
    assert "自動で始まります" in readme
    assert "始まらないとき" in readme
    assert "デスクトップの「ハブ初期設定」をクリック" in readme


def test_readme_drops_old_click_only_wording(tmp_path):
    assert "現れるのでクリックする" not in _readme_after_pack(tmp_path)


def test_readme_explains_copy_no_wizard(tmp_path):
    assert "COPY_NO_WIZARD=1" in _readme_after_pack(tmp_path)


# ---- このUSBからコピー.desktop を「デスクトップの読み手」で読み戻す ----
# 文字列が期待どおりかだけを見ると、規格違反の Exec を見逃す（実機で発症済み）。
# 検証器・GLib・規格どおりの自前パーサで読み、実際に bash で走らせる。

_GIO_SNIPPET = (
    "import sys, gi; gi.require_version('Gio','2.0'); from gi.repository import Gio;"
    "a = Gio.DesktopAppInfo.new_from_filename(sys.argv[1]);"
    "print((a.get_commandline() if a else None) or '')"
)


@pytest.fixture
def copy_desktop(tmp_path):
    path = tmp_path / "このUSBからコピー.desktop"
    run_bash(f'{SOURCE}; pack_write_copy_desktop "{path}"', env=_env())
    return path


def _desktop_unescape(value):
    """.desktop の string 値のエスケープ (\\\\ \\s \\n \\t \\r) を戻す。"""
    table = {"\\": "\\", "s": " ", "n": "\n", "t": "\t", "r": "\r"}
    out, i = [], 0
    while i < len(value):
        if value[i] == "\\" and i + 1 < len(value) and value[i + 1] in table:
            out.append(table[value[i + 1]])
            i += 2
        else:
            out.append(value[i])
            i += 1
    return "".join(out)


def _exec_argv(exec_value):
    """Exec 値を規格どおり引数に分ける（二重引用符内は \\" \\` \\$ \\\\ のみ特別）。"""
    argv, cur, in_quote, started, i = [], [], False, False, 0
    while i < len(exec_value):
        ch = exec_value[i]
        if in_quote:
            if ch == "\\" and i + 1 < len(exec_value) and exec_value[i + 1] in '"`$\\':
                cur.append(exec_value[i + 1])
                i += 2
                continue
            assert ch not in "`$", f"二重引用符内の {ch!r} がエスケープされていない"
            if ch == '"':
                in_quote = False
            else:
                cur.append(ch)
        elif ch == '"':
            in_quote = started = True
        elif ch == " ":
            if started or cur:
                argv.append("".join(cur))
                cur, started = [], False
        else:
            cur.append(ch)
        i += 1
    assert not in_quote, "二重引用符が閉じていない"
    if started or cur:
        argv.append("".join(cur))
    return argv


def _read_argv(desktop):
    for line in desktop.read_text(encoding="utf-8").splitlines():
        if line.startswith("Exec="):
            return _exec_argv(_desktop_unescape(line[len("Exec="):]))
    raise AssertionError("Exec 行がない")


def test_copy_desktop_passes_desktop_file_validate(copy_desktop):
    import shutil
    import subprocess

    validator = shutil.which("desktop-file-validate")
    if not validator:
        pytest.skip("desktop-file-validate がない")
    r = subprocess.run(  # noqa: S603
        [validator, str(copy_desktop)], capture_output=True, text=True
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Exec" not in r.stdout + r.stderr, r.stdout + r.stderr


def test_copy_desktop_is_understood_by_glib(copy_desktop):
    import subprocess

    py = "/usr/bin/python3"
    if not os.path.exists(py):
        pytest.skip("システム python3 がない")
    probe = subprocess.run([py, "-c", "import gi"], capture_output=True)  # noqa: S603
    if probe.returncode != 0:
        pytest.skip("gi (PyGObject) がない")
    r = subprocess.run(  # noqa: S603
        [py, "-c", _GIO_SNIPPET, str(copy_desktop)], capture_output=True, text=True
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip(), "GLib が Exec を解釈できていない（コマンドラインが空）"
    assert "lxterminal" in r.stdout


def test_copy_desktop_exec_parses_to_expected_argv(copy_desktop):
    argv = _read_argv(copy_desktop)
    assert argv[:6] == ["lxterminal", "-t", "ハブをコピー", "-e", "bash", "-c"]
    assert len(argv) == 7
    script = argv[6]
    assert "$(find" in script
    assert '"$HOME"' in script
    assert '"$kit"' in script
    assert "\\" not in script  # エスケープの痕跡が残っていない


# ランチャーの Exec が USB を探す場所。実物のままだと、利用者の USB の
# copy-to-this-pi.sh(COPY_DEST=実ユーザーの ~/projects/presence-logger へ rsync する)が
# 先に見つかって実行され、作業場所が古い版で上書きされる(2026-11-12 の事故)。
_LAUNCHER_ROOTS = ("/media", "/run/media")


def _real_projects_snapshot():
    """実ユーザーの ~/projects の中身(パス・大きさ・更新時刻)。書き込みの検出用。

    .venv / .git などの巨大・頻繁に変わる所は見ない(事故は rsync での上書きで、ソースが変わる)。
    """
    import pwd

    base = os.path.join(pwd.getpwuid(os.getuid()).pw_dir, "projects")
    skip = {".venv", ".git", "node_modules", "__pycache__", "logs", ".pytest_cache", ".ruff_cache"}
    snap = {}
    for root, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in skip]
        for f in files:
            p = os.path.join(root, f)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            snap[p] = (st.st_size, st.st_mtime_ns)
    return snap


def _run_copy_script(script, home, tmp_path, real_roots=_LAUNCHER_ROOTS):
    """ランチャーのスクリプトを、実物の /media・/run/media・実ユーザーの home に触れずに実行する。

    - 探す場所 real_roots を、tmp 内の存在しないフォルダに置き換える
    - HOME / COPY_DEST / COPY_DESKTOP を tmp に向け、SUDO_USER を消し、USER を存在しない名前にする
      (kit 側の home 解決 getent passwd が、実ユーザーの home を返さない)
    - 実行の前後で実ユーザーの ~/projects が変わっていないことを確かめる
    """
    import subprocess

    needle = "find " + " ".join(real_roots) + " "
    assert needle in script, f"ランチャーの探索場所が想定と違う: {needle!r}"
    fake = " ".join(str(tmp_path / "no-such-root" / str(i)) for i, _ in enumerate(real_roots))
    safe_script = script.replace(needle, f"find {fake} ")
    env = dict(
        os.environ,
        HOME=str(home),
        COPY_DEST=str(tmp_path / "copy-dest"),
        COPY_DESKTOP=str(tmp_path / "copy-desktop"),
        USER="no_such_user_for_test",
        LOGNAME="no_such_user_for_test",
    )
    env.pop("SUDO_USER", None)
    before = _real_projects_snapshot()
    r = subprocess.run(  # noqa: S603
        ["/bin/bash", "-c", safe_script], input="\n", capture_output=True, text=True,
        env=env, timeout=30,
    )
    assert _real_projects_snapshot() == before, "実ユーザーの ~/projects が書き換わった"
    return r


def test_copy_desktop_script_runs_kit_found_under_home(copy_desktop, tmp_path):
    home = tmp_path / "home"
    kit = home / "presence-hub-kit"
    kit.mkdir(parents=True)
    marker = tmp_path / "ran.txt"
    (kit / "copy-to-this-pi.sh").write_text(f'echo ran > "{marker}"\n', encoding="utf-8")
    r = _run_copy_script(_read_argv(copy_desktop)[6], home, tmp_path)
    assert marker.read_text().strip() == "ran", r.stdout + r.stderr


def test_copy_desktop_script_reports_missing_kit(copy_desktop, tmp_path):
    home = tmp_path / "empty-home"
    home.mkdir()
    r = _run_copy_script(_read_argv(copy_desktop)[6], home, tmp_path)
    assert "見つかりません" in r.stdout, r.stdout + r.stderr
    assert r.returncode == 0


def test_copy_script_helper_never_runs_a_kit_on_the_real_media_roots(copy_desktop, tmp_path):
    """実物の USB が /media にあっても、テストはそれを実行しない(2026-11-12 の事故の回帰)。

    疑似の /media・/run/media(tmp)に目印スクリプトを置き、「実物の探索場所」だと
    ヘルパーに教える。ヘルパーが置き換えを怠ると、目印が実行されてしまう。
    """
    fake_media = tmp_path / "fake-media"
    fake_run_media = tmp_path / "fake-run-media"
    marker = tmp_path / "usb-kit-ran.txt"
    for root in (fake_media, fake_run_media):
        kit = root / "pi" / "USB8G" / "presence-hub-kit"
        kit.mkdir(parents=True)
        (kit / "copy-to-this-pi.sh").write_text(f'echo ran >> "{marker}"\n', encoding="utf-8")
    roots = (str(fake_media), str(fake_run_media))
    # ランチャーの探索場所を、疑似の「実物の USB のある場所」に差し替えた状態を作る
    script = _read_argv(copy_desktop)[6].replace(
        "find " + " ".join(_LAUNCHER_ROOTS) + " ", "find " + " ".join(roots) + " "
    )
    # 差し替えが効いている(置き換えなしで実行すれば、目印が実行される)ことを、先に確認する
    unsafe_home = tmp_path / "unsafe-home"
    unsafe_home.mkdir()
    import subprocess

    subprocess.run(  # noqa: S603
        ["/bin/bash", "-c", script], input="\n", capture_output=True, text=True,
        env=dict(os.environ, HOME=str(unsafe_home)), timeout=30,
    )
    assert marker.exists(), "前提: 置き換えなしなら目印が実行される"
    marker.unlink()

    home = tmp_path / "home"
    home.mkdir()
    r = _run_copy_script(script, home, tmp_path, real_roots=roots)
    assert not marker.exists(), "疑似の /media の USB キットが実行された\n" + r.stdout + r.stderr
    assert "見つかりません" in r.stdout


def test_readme_carries_the_same_prep_guide_as_the_wizard(tmp_path):
    """画面の「準備するもの」と USB 直下の README は同じ定義・同じ文面。"""
    guide = run_bash("source scripts/lib/wizard-prep.sh; wizard_prep_guide", env=_env()).stdout
    readme = _readme_after_pack(tmp_path)
    assert guide.strip() in readme
    assert "これから 15 個の質問" in readme
    assert "PCに貼ってある番号" in readme
    assert "平時のWi-Fi名" in readme
    assert "保守用のWi-Fi名" in readme
    assert ("旧ハブと同じ名前とパスワードにすると、"
            "旧ハブでクローン済みの子が自動で付きます") in readme


def test_readme_says_copy_source_not_oyaki_and_explains_warn_log(tmp_path):
    readme = _readme_after_pack(tmp_path)
    assert "親機" not in readme
    assert "コピー元のラズパイ" in readme
    assert "WARN が出たときは内容を読み" not in readme
    assert ".kit/preflight.log" in readme
    assert "6.5GiB 未満" in readme
    assert "5GiB 未満" not in readme.replace("6.5GiB 未満", "")


def test_kit_site_env_template_always_says_ap_if_auto(tmp_path):
    # 名前(wlan1)は機械ごとに入れ替わる。雛形は auto に書き換え、元の site.env は変えない。
    for i, body in enumerate(("AP_IF=wlan1\n", "AP_IF=\n", "")):
        site = tmp_path / f"site{i}.env"
        site.write_text("HUB_HOSTNAME=parent\nAP_SSID=presence-hub\n" + body, encoding="utf-8")
        out = tmp_path / f"tpl{i}.env"
        run_bash(f'{SOURCE}; pack_blank_identity "{site}" "{out}"', env=_env({}))
        lines = out.read_text(encoding="utf-8").splitlines()
        assert lines.count("AP_IF=auto") == 1, body
        assert "AP_SSID=" in lines
        assert site.read_text(encoding="utf-8").endswith(body)



# --- オフライン部品の組み込み -------------------------------------------------

def _offline_pack(tmp_path, fake_bin, *, offline_cmd_body, extra=None):
    """docker を偽物にして pack_hub_kit を最後まで流す。
    偽の部品作成コマンドの引数は offline.log へ"""
    fake_bin(
        "docker",
        'case "$1" in\n'
        '  image) exit 0 ;;\n'
        '  save) echo "docker $*" >> "$FAKE_LOG"; while [ "$1" != -o ]; do shift; done;'
        ' printf tar > "$2" ;;\n'
        'esac',
    )
    cmd = tmp_path / "fake-pack-offline.sh"
    cmd.write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$1" >> "{tmp_path / "offline.log"}"\n' + offline_cmd_body + "\n",
        encoding="utf-8",
    )
    src = tmp_path / "src"
    src.mkdir(exist_ok=True)
    dest = tmp_path / "staging"          # USB でなく任意のフォルダ
    site = tmp_path / "site.env"
    site.write_text("SITE_ID=x\n", encoding="utf-8")
    proc = run_bash(
        f'{SOURCE}; pack_hub_kit "{src}" "{dest}"',
        env=_env({
            "PACK_OFFLINE": "1",
            "PACK_OFFLINE_CMD": str(cmd),
            "PACK_SITE_ENV": str(site),
            "PACK_SECRETS": str(tmp_path / "no-secrets"),
            "PACK_ALLOW_NO_PSK": "1",
            **(extra or {}),
        }),
        check=False,
    )
    return proc, dest / "presence-hub-kit"


def test_pack_offline_runs_after_images_into_any_folder(tmp_path, fake_bin):
    proc, kit = _offline_pack(tmp_path, fake_bin, offline_cmd_body="exit 0")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (tmp_path / "offline.log").read_text(encoding="utf-8").strip() == str(kit)
    # 部品を作る時点では、イメージの tar は保存済み（images.lock が tar を要求するため）
    assert (kit / ".kit" / "docker-images" / "bridge.tar").exists() or any(
        (kit / ".kit" / "docker-images").glob("*.tar"))
    assert "--platform linux/arm64" in (tmp_path / "calls.log").read_text(encoding="utf-8")
    assert "10〜20分" in proc.stdout
    assert "オフライン部品の作成:" in proc.stdout
    assert "丸ごとコピー" in proc.stdout          # フォルダに作ったときの案内


def test_pack_offline_failure_stops_without_success_message(tmp_path, fake_bin):
    proc, _kit = _offline_pack(tmp_path, fake_bin, offline_cmd_body="echo 取得失敗 >&2; exit 1")
    assert proc.returncode == 1
    assert "✅ USB キットを書きました" not in proc.stdout
    assert "オフライン用の部品を作れませんでした" in proc.stderr
    assert "PACK_OFFLINE=0" in proc.stderr


def test_pack_offline_zero_is_the_online_kit(tmp_path, fake_bin):
    proc, kit = _offline_pack(tmp_path, fake_bin, offline_cmd_body="exit 0",
                              extra={"PACK_OFFLINE": "0"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not (tmp_path / "offline.log").exists()
    assert "ネットが要るキット" in proc.stdout
    readme = (kit / "README.txt").read_text(encoding="utf-8")
    assert "ネットが要るキット" in readme
    assert "インターネットにつながっていなくても" not in readme


def test_pack_skip_docker_never_builds_offline_part(tmp_path, fake_bin):
    proc, _kit = _offline_pack(tmp_path, fake_bin, offline_cmd_body="exit 0",
                               extra={"PACK_SKIP_DOCKER": "1"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not (tmp_path / "offline.log").exists()


def test_readme_offline_section_sits_between_prep_guide_and_steps(tmp_path):
    guide = run_bash("source scripts/lib/wizard-prep.sh; wizard_prep_guide", env=_env()).stdout
    out = tmp_path / "README.txt"
    run_bash(f'{SOURCE}; pack_write_readme "{out}" 1', env=_env())
    readme = out.read_text(encoding="utf-8")
    g_end = readme.index(guide.strip()) + len(guide.strip())
    o = readme.index("この USB だけで導入できます")
    steps = readme.index("新機（Raspberry Pi OS Desktop")
    assert g_end <= o < steps
    for needle in ("インターネットにつながっていなくても", "PRESENCE_ALLOW_NETWORK=1",
                   "HUB_MODE=0", "6.5GiB", "1.8GB", "壊れていないか自動で照合"):
        assert needle in readme
    assert "親機" not in readme


# --- PACK_OFFLINE_REUSE と部品作成が1つの流れで共存する ---------------------------

def test_pack_offline_reuse_runs_the_parts_script_without_the_download_notice(tmp_path, fake_bin):
    old = tmp_path / "old-kit"
    old.mkdir()
    body = f'echo "REUSE=$PACK_OFFLINE_REUSE" >> "{tmp_path / "offline.log"}"'
    proc, kit = _offline_pack(tmp_path, fake_bin, offline_cmd_body=body,
                              extra={"PACK_OFFLINE_REUSE": str(old)})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    log = (tmp_path / "offline.log").read_text(encoding="utf-8")
    assert str(kit) in log
    assert f"REUSE={old}" in log
    assert "ネットには出ません" in proc.stdout
    assert "約1GBを取得" not in proc.stdout


def test_pack_offline_reuse_failure_stops_and_points_at_allow_network(tmp_path, fake_bin):
    old = tmp_path / "old-kit"
    old.mkdir()
    body = "echo 再利用できません >&2; exit 1"
    proc, _kit = _offline_pack(tmp_path, fake_bin, offline_cmd_body=body,
                               extra={"PACK_OFFLINE_REUSE": str(old)})
    assert proc.returncode == 1
    assert "✅ USB キットを書きました" not in proc.stdout
    assert "PRESENCE_ALLOW_NETWORK=1" in proc.stderr
    assert "ネットにつないでからもう一度" not in proc.stderr


def test_pack_offline_zero_ignores_reuse_with_a_warning(tmp_path, fake_bin):
    old = tmp_path / "old-kit"
    old.mkdir()
    proc, _kit = _offline_pack(tmp_path, fake_bin, offline_cmd_body="exit 0",
                               extra={"PACK_OFFLINE": "0", "PACK_OFFLINE_REUSE": str(old)})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not (tmp_path / "offline.log").exists()
    assert "PACK_OFFLINE_REUSE が指定されています" in proc.stderr


def test_pack_offline_script_is_still_an_alias_of_the_cmd_override(tmp_path):
    cmd = tmp_path / "alias.sh"
    log = tmp_path / "alias.log"
    cmd.write_text(f'#!/usr/bin/env bash\necho "$1" > "{log}"\n', encoding="utf-8")
    kit = tmp_path / "kit"
    run_bash(f'{SOURCE}; pack_build_offline "{kit}"',
             env=_env({"PACK_OFFLINE_SCRIPT": str(cmd)}))
    assert (tmp_path / "alias.log").read_text(encoding="utf-8").strip() == str(kit)


# --- sudo で作った出力先を実行ユーザーへ戻す ---------------------------------------

def _owner_fix(tmp_path, fake_bin, *, fs="ext4", chown_rc=0, sudo_user="alice", dest_exists=True):
    fake_bin("id", 'if [ "$1" = -u ]; then echo 0; else echo root; fi')
    fake_bin("stat", f'echo "{fs}"')
    fake_bin("chown", f'echo "chown $*" >> "$FAKE_LOG"; exit {chown_rc}')
    dest = tmp_path / "dest"
    if dest_exists:
        dest.mkdir()
    kit = dest / "presence-hub-kit"
    kit.mkdir(parents=True, exist_ok=True)
    env = _env({"SUDO_USER": sudo_user} if sudo_user else {})
    if not sudo_user:
        env.pop("SUDO_USER", None)
    proc = run_bash(f'{SOURCE}; pack_fix_owner "{kit}" "{"" if dest_exists else dest}"',
                    env=env, check=False)
    lines = fake_bin.log.read_text(encoding="utf-8").splitlines()
    calls = [ln for ln in lines if ln.startswith("chown")]
    return proc, calls, kit, dest


def test_owner_is_handed_back_recursively_on_a_normal_filesystem(tmp_path, fake_bin):
    proc, calls, kit, _ = _owner_fix(tmp_path, fake_bin)
    assert proc.returncode == 0
    assert proc.stderr == ""
    assert calls == [f"chown -R alice:alice {kit}"]


def test_owner_fix_also_covers_the_dest_folder_it_created(tmp_path, fake_bin):
    proc, calls, kit, dest = _owner_fix(tmp_path, fake_bin, dest_exists=False)
    assert proc.returncode == 0
    assert calls == [f"chown -R alice:alice {kit}", f"chown alice:alice {dest}"]


def test_owner_fix_is_silently_skipped_on_fat(tmp_path, fake_bin):
    for fs in ("msdos", "vfat", "exfat"):
        proc, calls, _kit, _ = _owner_fix(tmp_path, fake_bin, fs=fs)
        assert proc.returncode == 0, fs
        assert (proc.stdout, proc.stderr) == ("", ""), fs
        assert calls == [], fs
        fake_bin.log.write_text("", encoding="utf-8")
        (tmp_path / "dest" / "presence-hub-kit").rmdir()
        (tmp_path / "dest").rmdir()


def test_owner_fix_failure_is_one_warning_and_still_success(tmp_path, fake_bin):
    proc, calls, _kit, _ = _owner_fix(tmp_path, fake_bin, chown_rc=1)
    assert proc.returncode == 0
    assert len(proc.stderr.strip().splitlines()) == 1
    assert "所有者を alice に戻せませんでした" in proc.stderr
    assert len(calls) == 1


def test_owner_fix_does_nothing_without_sudo_user(tmp_path, fake_bin):
    proc, calls, _kit, _ = _owner_fix(tmp_path, fake_bin, sudo_user=None)
    assert proc.returncode == 0
    assert calls == []


def test_pack_hub_kit_keeps_failure_status_and_fixes_nothing_when_no_kit_exists(tmp_path, fake_bin):
    fake_bin("id", 'if [ "$1" = -u ]; then echo 0; else echo root; fi')
    fake_bin("stat", "echo ext4")
    fake_bin("chown", 'echo "chown $*" >> "$FAKE_LOG"')
    missing = str(tmp_path / "missing.env")
    proc = run_bash(f'{SOURCE}; pack_hub_kit "{tmp_path / "src"}" "{tmp_path / "dest"}"',
                    env=_env({"SUDO_USER": "alice", "PACK_SITE_ENV": missing}), check=False)
    assert proc.returncode == 1          # site.env が無い → 作成は失敗のまま
    assert "chown" not in fake_bin.log.read_text(encoding="utf-8")


# --- 権限を落とすオフライン部品作成が、root 作成の docker-images を読めること ----------------

def _drop_privileges_pack(tmp_path, fake_bin, *, sudo_user="alice", root=True):
    """root(sudo)での pack_build_offline を疑似する。
    - chown -R <dir> は、その場所に「alice 所有」の印(.owned)を置く
    - runuser は、権限を落とした実行として RUNAS を立てて続きのコマンドを実行する
    - 偽の部品作成コマンドは、RUNAS のとき、docker-images の各 .tar を、印が無ければ
      「Permission denied」で読めない(root 作成の 0600 の .tar を別ユーザーが読めない状況)
    """
    fake_bin("id", f'if [ "$1" = -u ]; then echo {0 if root else 1000}; else echo x; fi')
    fake_bin("getent", 'echo "alice:x:1000:1000::/home/alice:/bin/bash"')
    fake_bin("chown",
             'echo "chown $*" >> "$FAKE_LOG"\n'
             'for a in "$@"; do [ -d "$a" ] && touch "$a/.owned"; done; exit 0')
    fake_bin("runuser",
             'echo "runuser $*" >> "$FAKE_LOG"\n'
             'shift 3   # -u <user> --\n'
             'RUNAS=1 "$@"')
    kit = tmp_path / "presence-hub-kit"
    for d in ("offline", "docker-images", "driver"):
        (kit / ".kit" / d).mkdir(parents=True)
    (kit / ".kit/docker-images/eclipse-mosquitto.tar").write_text("tar")
    for n in ("origin.env", "secrets.env.template", "site.env.template"):
        (kit / ".kit" / n).write_text("SECRET=1\n")
    cmd = tmp_path / "fake-offline.sh"
    cmd.write_text(
        "#!/usr/bin/env bash\n"
        'if [ -n "${RUNAS:-}" ]; then\n'
        '  for t in "$1"/.kit/docker-images/*.tar; do\n'
        '    [ -e "$1/.kit/docker-images/.owned" ] || '
        '{ echo "sha256sum: docker-images/$(basename "$t"): Permission denied" >&2; exit 1; }\n'
        '  done\n'
        'fi\n',
        encoding="utf-8",
    )
    env = _env({"PACK_OFFLINE_CMD": str(cmd)})
    if sudo_user:
        env["SUDO_USER"] = sudo_user
    else:
        env.pop("SUDO_USER", None)
    proc = run_bash(f'{SOURCE}; pack_build_offline "{kit}"', env=env, check=False)
    log = fake_bin.log.read_text(encoding="utf-8").splitlines()
    return proc, log, kit


def test_offline_build_hands_docker_images_over_before_dropping_privileges(tmp_path, fake_bin):
    proc, log, kit = _drop_privileges_pack(tmp_path, fake_bin)
    assert proc.returncode == 0, proc.stderr           # 修正前は Permission denied で失敗
    chowns = [ln for ln in log if ln.startswith("chown")]
    assert f"chown -R alice:alice {kit}/.kit/docker-images" in chowns
    assert f"chown -R alice:alice {kit}/.kit/offline" in chowns
    assert f"chown -R alice:alice {kit}/.kit/driver" in chowns
    # chown が全部済んでから runuser
    first_runuser = next(i for i, ln in enumerate(log) if ln.startswith("runuser"))
    assert all(i < first_runuser for i, ln in enumerate(log) if ln.startswith("chown"))


def test_offline_build_never_hands_secret_files_to_the_user(tmp_path, fake_bin):
    proc, log, _kit = _drop_privileges_pack(tmp_path, fake_bin)
    assert proc.returncode == 0, proc.stderr
    chowns = " ".join(ln for ln in log if ln.startswith("chown"))
    for n in ("origin.env", "secrets.env.template", "site.env.template"):
        assert n not in chowns
    assert not any(ln.endswith(f"alice:alice {_kit}/.kit") or ln.endswith(f"alice:alice {_kit}")
                   for ln in log)                      # .kit 全体の再帰 chown もしない


def test_offline_build_without_sudo_user_does_not_chown_or_drop_privileges(tmp_path, fake_bin):
    for i, kw in enumerate(({"sudo_user": None}, {"sudo_user": "root"}, {"root": False})):
        base = tmp_path / f"case{i}"
        base.mkdir()
        fake_bin.log.write_text("", encoding="utf-8")
        proc, log, _kit = _drop_privileges_pack(base, fake_bin, **kw)
        assert proc.returncode == 0, (kw, proc.stderr)
        assert not any(ln.startswith(("chown", "runuser")) for ln in log), kw


def test_offline_build_skips_missing_dirs_without_failing(tmp_path, fake_bin):
    # docker-images・driver が無くても、ある場所(.kit/offline)だけに chown する
    fake_bin("id", "echo 0")
    fake_bin("getent", 'echo "alice:x:1000:1000::/home/alice:/bin/bash"')
    fake_bin("chown", 'echo "chown $*" >> "$FAKE_LOG"')
    fake_bin("runuser", 'shift 3; "$@"')
    kit = tmp_path / "kit"
    cmd = tmp_path / "ok.sh"
    cmd.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    proc = run_bash(f'{SOURCE}; pack_build_offline "{kit}"',
                    env=_env({"SUDO_USER": "alice", "PACK_OFFLINE_CMD": str(cmd)}), check=False)
    assert proc.returncode == 0, proc.stderr
    lines = fake_bin.log.read_text(encoding="utf-8").splitlines()
    chowns = [ln for ln in lines if ln.startswith("chown")]
    assert chowns == [f"chown -R alice:alice {kit}/.kit/offline"]


def test_kit_site_env_template_blanks_other_sites_wifi_names(tmp_path):
    # 他の拠点の平時Wi-Fi名・保守Wi-Fi名を配布先に見せない。行は残し値だけ空。元は変えない。
    for i, tail in enumerate(("HOME_SSID=UFI_x\nADMIN_SSID=F660P-sDcS-G\n",
                              "HOME_SSID=\nADMIN_SSID=\n")):
        site = tmp_path / f"s{i}.env"
        site.write_text("AP_SSID=presence-hub\nFACTORY_SSID=HIME\n" + tail, encoding="utf-8")
        out = tmp_path / f"t{i}.env"
        run_bash(f'{SOURCE}; pack_blank_identity "{site}" "{out}"', env=_env({}))
        lines = out.read_text(encoding="utf-8").splitlines()
        assert "HOME_SSID=" in lines
        assert "ADMIN_SSID=" in lines
        assert "F660P-sDcS-G" not in out.read_text(encoding="utf-8")
        assert "FACTORY_SSID=HIME" in lines          # 工場網は引き継ぐ
        assert site.read_text(encoding="utf-8").endswith(tail)
