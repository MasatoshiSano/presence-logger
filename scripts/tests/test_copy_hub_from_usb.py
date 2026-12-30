"""USB から新機へコピーする処理の検証。

FAT 上では実行ビットが落ち、所有者も崩れる。「権限がなくて開けない」を
コピー直後に潰すのがこのスクリプトの仕事。
"""
import os
import pwd
import stat

import pytest

from scripts.tests.shellhelp import run_bash

SOURCE = "source scripts/copy-hub-from-usb.sh"


def _env(extra=None):
    env = dict(os.environ)
    if extra:
        env.update(extra)
    return env


def test_fix_permissions_restores_exec_on_scripts_and_desktop(tmp_path):
    dest = tmp_path / "presence-logger"
    dest.mkdir()
    sh = dest / "run.sh"
    sh.write_text("#!/bin/bash\necho hi\n", encoding="utf-8")
    sh.chmod(0o644)
    desk = dest / "x.desktop"
    desk.write_text("[Desktop Entry]\nName=x\n", encoding="utf-8")
    desk.chmod(0o644)
    run_bash(f'{SOURCE}; copy_fix_permissions "{dest}"', env=_env())
    assert sh.stat().st_mode & stat.S_IXUSR
    assert desk.stat().st_mode & stat.S_IXUSR


def test_copy_installs_setup_icon_and_does_not_enable_systemd(tmp_path, fake_bin):
    fake_bin("systemctl", 'echo systemctl "$@" >> "$FAKE_LOG"; exit 1')
    kit = tmp_path / "presence-hub-kit"
    payload = kit / "payload" / "presence-logger"
    payload.mkdir(parents=True)
    (payload / "hello.txt").write_text("copied\n", encoding="utf-8")
    (kit / ".kit").mkdir()
    (kit / ".kit" / "origin.env").write_text("ORIGIN_HOSTNAME=parent\n", encoding="utf-8")
    dest = tmp_path / "projects" / "presence-logger"
    desk = tmp_path / "Desktop"
    desk.mkdir()
    launchers = payload / "desktop" / "launchers"
    launchers.mkdir(parents=True)
    (launchers / "ハブ初期設定.desktop").write_text(
        "[Desktop Entry]\nName=ハブ初期設定\nExec=bash __REPO_DIR__/scripts/setup-hub-wizard.sh\n",
        encoding="utf-8",
    )
    proc = run_bash(
        f'{SOURCE}; copy_hub_from_usb "{kit}" "{dest}" "{desk}"',
        env=_env(),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert (dest / "hello.txt").read_text(encoding="utf-8") == "copied\n"
    assert (dest / ".kit" / "origin.env").is_file()
    icon = desk / "ハブ初期設定.desktop"
    assert icon.is_file()
    body = icon.read_text(encoding="utf-8")
    assert "__REPO_DIR__" not in body
    assert str(dest) in body
    assert icon.stat().st_mode & stat.S_IXUSR
    log = (tmp_path / "calls.log").read_text(encoding="utf-8")
    assert "systemctl" not in log


def test_copy_finds_kit_by_origin_env(tmp_path):
    media = tmp_path / "media" / "usb"
    kit = media / "presence-hub-kit"
    kit.mkdir(parents=True)
    (kit / ".kit").mkdir()
    (kit / ".kit" / "origin.env").write_text("ORIGIN_HOSTNAME=p\n", encoding="utf-8")
    found = run_bash(
        f'{SOURCE}; copy_find_kit "{tmp_path / "media"}"',
        env=_env(),
    ).stdout.strip()
    assert found == str(kit)


# ---- コピー後のハブ初期設定の自動起動（設計: docs/2026-09-29-copy-autolaunch-design.md）----

def test_sourcing_has_no_side_effects(tmp_path):
    # scripts/bootstrap/70-desktop.sh は関数を使うためにこのファイルを source する。
    wiz_log = tmp_path / "wiz.log"
    fake = tmp_path / "fake-wizard.sh"
    fake.write_text(f'#!/usr/bin/env bash\necho ran >> "{wiz_log}"\n', encoding="utf-8")
    fake.chmod(0o755)
    proc = run_bash(
        f"{SOURCE}; echo ok",
        env=_env({"COPY_FORCE_TTY": "1", "COPY_WIZARD_CMD": str(fake)}),
    )
    assert proc.stdout.strip() == "ok"
    assert not wiz_log.exists()


def test_as_user_prefix_root_drops_sudo_env():
    out = run_bash(f"{SOURCE}; copy_as_user_prefix 0 pi /home/pi", env=_env()).stdout.split()
    assert out == [
        "runuser", "-u", "pi", "--", "env",
        "-u", "SUDO_USER", "-u", "SUDO_UID", "-u", "SUDO_GID", "-u", "SUDO_COMMAND",
        "HOME=/home/pi", "USER=pi", "LOGNAME=pi",
    ]


def test_as_user_prefix_non_root_is_plain_env():
    out = run_bash(f"{SOURCE}; copy_as_user_prefix 1000 pi /home/pi", env=_env()).stdout.split()
    assert out == ["env", "HOME=/home/pi"]
    assert "runuser" not in out
    assert "sudo" not in out


def _kit(tmp_path, *, preflight=None, payload=True, icon=True):
    """最小キット。payload の setup-hub-wizard.sh は本物ではなく exit 99 のダミー。"""
    kit = tmp_path / "presence-hub-kit"
    (kit / ".kit").mkdir(parents=True)
    (kit / ".kit" / "origin.env").write_text("ORIGIN_HOSTNAME=parent\n", encoding="utf-8")
    if payload:
        pl = kit / "payload" / "presence-logger"
        (pl / "scripts").mkdir(parents=True)
        (pl / "hello.txt").write_text("copied\n", encoding="utf-8")
        (pl / "scripts" / "setup-hub-wizard.sh").write_text("exit 99\n", encoding="utf-8")
        if icon:
            (pl / "desktop" / "launchers").mkdir(parents=True)
            (pl / "desktop" / "launchers" / "ハブ初期設定.desktop").write_text(
                "[Desktop Entry]\nName=x\nExec=bash __REPO_DIR__/scripts/setup-hub-wizard.sh\n",
                encoding="utf-8",
            )
    if preflight is not None:
        (kit / "preflight-new-hub.sh").write_text(preflight + "\n", encoding="utf-8")
    return kit


def _fake_wizard(tmp_path):
    """起動されたときの引数・環境を wiz.log に書く偽ウィザード。"""
    log = tmp_path / "wiz.log"
    fake = tmp_path / "fake-wizard.sh"
    fake.write_text(
        '#!/usr/bin/env bash\n'
        f'printf \'%s\\n\' "$@" "PWD=$PWD" "USER=$USER" "HOME=$HOME" '
        f'"SUDO_USER=${{SUDO_USER-unset}}" > "{log}"\n'
        'exit ${FAKE_WIZ_RC:-0}\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)
    return fake, log


def _run_main(tmp_path, kit, *, extra=None, stdin=""):
    """main "<kit>" を実行。dest / desktop は tmp_path 配下。SUDO_USER は消す。"""
    env = _env({
        "COPY_DEST": str(tmp_path / "projects" / "presence-logger"),
        "COPY_DESKTOP": str(tmp_path / "Desktop"),
        **(extra or {}),
    })
    env.pop("SUDO_USER", None)
    return run_bash(f'{SOURCE}; main "{kit}"', env=env, check=False, stdin=stdin)


def _dest(tmp_path):
    return tmp_path / "projects" / "presence-logger"


def _mark_presence_logger(d):
    (d / "services" / "bridge").mkdir(parents=True)
    (d / "scripts").mkdir(exist_ok=True)
    (d / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    (d / "scripts" / "bootstrap-hub.sh").write_text("#\n", encoding="utf-8")


def test_foreign_dest_refuses_copy(tmp_path):
    dest = _dest(tmp_path)
    dest.mkdir(parents=True)
    (dest / "notes.txt").write_text("mine\n", encoding="utf-8")
    fake, wiz_log = _fake_wizard(tmp_path)
    proc = _run_main(tmp_path, _kit(tmp_path),
                     extra={"COPY_FORCE_TTY": "1", "COPY_WIZARD_CMD": str(fake)})
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert not (dest / "hello.txt").exists()
    assert (dest / "notes.txt").read_text(encoding="utf-8") == "mine\n"
    assert "presence-logger ではない中身" in proc.stderr
    assert not wiz_log.exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root は権限に関係なく読めるので再現できない")
def test_unreadable_dest_is_refused_not_treated_as_empty(tmp_path):
    """読み取り権限が無い（書き込みは可）ディレクトリを「空」と誤判定しない。"""
    dest = tmp_path / "foreign-dest"
    dest.mkdir()
    (dest / "existing").write_text("foreign", encoding="utf-8")
    dest.chmod(0o300)
    try:
        proc = run_bash(f'{SOURCE}; copy_dest_verdict "{dest}"; echo verdict=$?',
                        env=_env(), check=False)
    finally:
        dest.chmod(0o700)
    assert "verdict=1" in proc.stdout, proc.stdout + proc.stderr
    assert "中身を確認できません" in proc.stderr
    assert (dest / "existing").read_text(encoding="utf-8") == "foreign"


def test_existing_presence_logger_dest_is_updated(tmp_path):
    dest = _dest(tmp_path)
    _mark_presence_logger(dest)
    proc = _run_main(tmp_path, _kit(tmp_path), extra={"COPY_FORCE_TTY": "0"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (dest / "hello.txt").read_text(encoding="utf-8") == "copied\n"


def test_empty_dest_is_ok(tmp_path):
    dest = _dest(tmp_path)
    dest.mkdir(parents=True)
    proc = _run_main(tmp_path, _kit(tmp_path), extra={"COPY_FORCE_TTY": "0"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (dest / "hello.txt").is_file()


def test_missing_icon_template_fails_loudly(tmp_path):
    fake, wiz_log = _fake_wizard(tmp_path)
    proc = _run_main(tmp_path, _kit(tmp_path, icon=False),
                     extra={"COPY_FORCE_TTY": "1", "COPY_WIZARD_CMD": str(fake)})
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "クリックしてください" not in proc.stdout
    assert "アイコンを置けませんでした" in proc.stderr
    assert not wiz_log.exists()


def _pf(tmp_path, body):
    """呼ばれたことを pf.log に残す偽の事前点検本文。"""
    return f'echo called >> "{tmp_path / "pf.log"}"\n{body}'


def test_no_tty_does_not_launch_wizard(tmp_path):
    fake, wiz_log = _fake_wizard(tmp_path)
    kit = _kit(tmp_path, preflight=_pf(tmp_path, "exit 0"))
    proc = _run_main(tmp_path, kit,
                     extra={"COPY_FORCE_TTY": "0", "COPY_WIZARD_CMD": str(fake)})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not wiz_log.exists()
    assert "「ハブ初期設定」をクリック" in proc.stdout
    assert not (tmp_path / "pf.log").exists()


def test_no_wizard_env_disables_launch(tmp_path):
    fake, wiz_log = _fake_wizard(tmp_path)
    kit = _kit(tmp_path, preflight=_pf(tmp_path, "exit 0"))
    proc = _run_main(tmp_path, kit, extra={
        "COPY_FORCE_TTY": "1", "COPY_NO_WIZARD": "1", "COPY_WIZARD_CMD": str(fake)})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not wiz_log.exists()
    assert "「ハブ初期設定」をクリック" in proc.stdout


def test_setup_complete_skips_launch_and_is_preserved(tmp_path):
    dest = _dest(tmp_path)
    _mark_presence_logger(dest)
    (dest / ".kit").mkdir()
    (dest / ".kit" / "setup-complete").write_text("done-earlier\n", encoding="utf-8")
    fake, wiz_log = _fake_wizard(tmp_path)
    kit = _kit(tmp_path, preflight=_pf(tmp_path, "exit 0"))
    proc = _run_main(tmp_path, kit,
                     extra={"COPY_FORCE_TTY": "1", "COPY_WIZARD_CMD": str(fake)})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not wiz_log.exists()
    assert "設定済み" in proc.stdout
    assert "p を選んで" in proc.stdout
    assert (dest / ".kit" / "setup-complete").read_text(encoding="utf-8") == "done-earlier\n"


def test_root_user_does_not_launch(tmp_path):
    fake, wiz_log = _fake_wizard(tmp_path)
    kit = _kit(tmp_path, preflight=_pf(tmp_path, "exit 0"))
    dest = _dest(tmp_path)
    dest.mkdir(parents=True)
    proc = run_bash(
        f'{SOURCE}; copy_maybe_launch_wizard "{kit}" "{dest}" root /root',
        env=_env({"COPY_FORCE_TTY": "1", "COPY_WIZARD_CMD": str(fake)}),
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not wiz_log.exists()
    assert "root で動いているため" in proc.stdout


def test_copy_failure_does_not_launch(tmp_path):
    fake, wiz_log = _fake_wizard(tmp_path)
    kit = _kit(tmp_path, payload=False, preflight=_pf(tmp_path, "exit 0"))
    proc = _run_main(tmp_path, kit,
                     extra={"COPY_FORCE_TTY": "1", "COPY_WIZARD_CMD": str(fake)})
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert not wiz_log.exists()
    assert not (tmp_path / "pf.log").exists()


def _launch_env(fake, **extra):
    return {"COPY_FORCE_TTY": "1", "COPY_WIZARD_CMD": str(fake), **extra}


def test_preflight_block_does_not_launch_and_explains(tmp_path):
    fake, wiz_log = _fake_wizard(tmp_path)
    kit = _kit(tmp_path, preflight=_pf(tmp_path, "echo '[BLOCK] docker: x'\nexit 2"))
    proc = _run_main(tmp_path, kit, extra=_launch_env(fake))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not wiz_log.exists()
    assert "[BLOCK] docker: x" in proc.stdout
    assert "BLOCK が出たため" in proc.stdout
    assert "解消してから" in proc.stdout


def test_preflight_crash_does_not_launch(tmp_path):
    fake, wiz_log = _fake_wizard(tmp_path)
    kit = _kit(tmp_path, preflight=_pf(tmp_path, "exit 7"))
    proc = _run_main(tmp_path, kit, extra=_launch_env(fake))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not wiz_log.exists()
    assert "戻り値 7" in proc.stdout


_WARN_REPORT = (
    "echo '[WARN] hostname: ホスト名が変わります: a → b'\n"
    "echo '        /etc/hostname を書き換えます'\n"
    "echo '[WARN] desktop: 上書きされます'\n"
    "echo '[OK] repo: z'\n"
    "echo '結論: ⚠ 進めてよいが、先に WARN 2件 を人が確認して了承すること'\n"
    "exit 0"
)


def test_preflight_warn_neither_shows_nor_waits_and_launches(tmp_path):
    """WARN は止めない（Enter 待ちなし）・画面に出さない。stdin が空でも始まる。"""
    fake, wiz_log = _fake_wizard(tmp_path)
    kit = _kit(tmp_path, preflight=_pf(tmp_path, _WARN_REPORT))
    proc = _run_main(tmp_path, kit, extra=_launch_env(fake), stdin="")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert wiz_log.is_file()
    out = proc.stdout + proc.stderr
    assert "Enter で初期設定を始めます" not in out
    assert "[WARN]" not in out
    assert "ホスト名が変わります" not in out
    assert "了承" not in out
    assert "入力を読めなかった" not in out


def test_preflight_warn_goes_to_log_and_final_message_points_to_it(tmp_path):
    fake, _ = _fake_wizard(tmp_path)
    kit = _kit(tmp_path, preflight=_pf(tmp_path, _WARN_REPORT))
    proc = _run_main(tmp_path, kit, extra=_launch_env(fake), stdin="")
    log = _dest(tmp_path) / ".kit" / "preflight.log"
    body = log.read_text(encoding="utf-8")
    assert "[WARN] hostname: ホスト名が変わります: a → b" in body
    assert "/etc/hostname を書き換えます" in body
    assert "[WARN] desktop: 上書きされます" in body
    lines = proc.stdout.splitlines()
    pointer = [x for x in lines if str(log) in x]
    assert len(pointer) == 1                      # 案内は1行
    # 最終メッセージ（Enter で閉じる案内）の直前に出る
    closing = "（もう一度 Enter を押すとこのウィンドウが閉じます）"
    assert lines.index(pointer[0]) == lines.index(closing) - 1


def test_preflight_block_screen_shows_block_only_and_keeps_warn_in_log(tmp_path):
    fake, wiz_log = _fake_wizard(tmp_path)
    kit = _kit(tmp_path, preflight=_pf(
        tmp_path,
        "echo '[WARN] hostname: x'\necho '[BLOCK] docker: y'\n"
        "echo '        補足行'\necho '[WARN] time: z'\nexit 2"))
    proc = _run_main(tmp_path, kit, extra=_launch_env(fake))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not wiz_log.exists()
    assert "[BLOCK] docker: y" in proc.stdout
    assert "補足行" in proc.stdout
    assert "[WARN]" not in proc.stdout
    log = (_dest(tmp_path) / ".kit" / "preflight.log").read_text(encoding="utf-8")
    assert "[WARN] hostname: x" in log
    assert "[WARN] time: z" in log
    assert str(_dest(tmp_path) / ".kit" / "preflight.log") in proc.stdout


_DISK_WARN = ("echo '[WARN] disk: / の空きが 3GiB です。"
              "6.5GiB 未満だとイメージの展開で詰まります'\n"
              "echo '[WARN] hostname: x'\nexit 0")


def test_low_disk_is_promoted_to_block_with_shortfall_and_remedy(tmp_path):
    fake, wiz_log = _fake_wizard(tmp_path)
    kit = _kit(tmp_path, preflight=_pf(tmp_path, _DISK_WARN))
    proc = _run_main(tmp_path, kit, extra=_launch_env(fake), stdin="")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not wiz_log.exists()                                  # 始めない
    assert "[BLOCK] disk: / の空きが 3GiB しかありません" in proc.stdout
    assert "6.5GiB 以上が必要" in proc.stdout
    assert "あと約 4GiB 足りません" in proc.stdout
    assert "空きを増やす" in proc.stdout
    assert "SD カード" in proc.stdout
    assert "BLOCK が出たため" in proc.stdout
    assert "[WARN]" not in proc.stdout                           # 他の WARN は画面に出さない
    log = (_dest(tmp_path) / ".kit" / "preflight.log").read_text(encoding="utf-8")
    assert "[WARN] disk:" in log


def test_enough_disk_info_does_not_block(tmp_path):
    fake, wiz_log = _fake_wizard(tmp_path)
    kit = _kit(tmp_path, preflight=_pf(
        tmp_path, "echo '[INFO] disk: / の空きは 20GiB です'\nexit 0"))
    proc = _run_main(tmp_path, kit, extra=_launch_env(fake), stdin="")
    assert wiz_log.is_file()
    assert "BLOCK が出たため" not in proc.stdout


def test_only_the_disk_warn_is_promoted(tmp_path):
    """compose / docker / network など、ほかの WARN は格上げしない。"""
    fake, wiz_log = _fake_wizard(tmp_path)
    others = ("hostname docker compose desktop modprobe network systemd time ime").split()
    body = "".join(f"echo '[WARN] {a}: x'\n" for a in others) + "exit 0"
    kit = _kit(tmp_path, preflight=_pf(tmp_path, body))
    proc = _run_main(tmp_path, kit, extra=_launch_env(fake), stdin="")
    assert wiz_log.is_file()
    assert "[BLOCK]" not in proc.stdout
    assert "BLOCK が出たため" not in proc.stdout


def test_preflight_screen_drops_warn_entries_and_conclusion_only():
    report = ("==> 見出し\\n[OK] a: 1\\n[WARN] b: 2\\n        b の補足\\n"
              "[BLOCK] c: 3\\n        c の補足\\n[INFO] d: 4\\n結論: ⚠ 了承すること")
    proc = run_bash(
        f"{SOURCE}; copy_preflight_screen \"$(printf '{report}')\"",
        env=_env(), check=False)
    assert proc.stdout.splitlines() == [
        "==> 見出し", "[OK] a: 1", "[BLOCK] c: 3", "        c の補足", "[INFO] d: 4"]


def test_disk_block_function_unparsable_line_still_blocks():
    proc = run_bash(
        f"{SOURCE}; copy_preflight_disk_block '[WARN] disk: 空き容量が少ない'",
        env=_env(), check=False)
    assert "[BLOCK] disk:" in proc.stdout
    assert "6.5GiB 以上が必要" in proc.stdout


def test_preflight_entries_filters_by_level_and_keeps_continuations():
    report = ("==> 見出し\\n[OK] a: 1\\n[WARN] b: 2\\n        b の補足\\n"
              "[BLOCK] c: 3\\n        c の補足\\n結論: x")
    proc = run_bash(
        f"{SOURCE}; copy_preflight_entries \"$(printf '{report}')\" BLOCK",
        env=_env(), check=False)
    assert proc.stdout.splitlines() == ["[BLOCK] c: 3", "        c の補足"]


def test_preflight_ok_launches_without_prompt(tmp_path):
    fake, wiz_log = _fake_wizard(tmp_path)
    kit = _kit(tmp_path, preflight=_pf(
        tmp_path,
        "echo '[OK] repo: z'\necho '        [WARN] 字下げした行は数えない'\nexit 0"))
    proc = _run_main(tmp_path, kit, extra=_launch_env(fake), stdin="")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert wiz_log.is_file()
    assert "Enter で初期設定を始めます" not in proc.stdout + proc.stderr


def test_missing_preflight_launches_with_notice(tmp_path):
    fake, wiz_log = _fake_wizard(tmp_path)
    proc = _run_main(tmp_path, _kit(tmp_path),
                     extra=_launch_env(fake, COPY_PREFLIGHT_CMD="none"))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert wiz_log.is_file()
    assert "点検せずに初期設定を始めます" in proc.stdout


def test_launch_command_args_cwd_and_user(tmp_path):
    fake, wiz_log = _fake_wizard(tmp_path)
    kit = _kit(tmp_path, preflight=_pf(tmp_path, "exit 0"))
    proc = _run_main(tmp_path, kit, extra=_launch_env(fake))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = wiz_log.read_text(encoding="utf-8").splitlines()
    user = os.environ.get("USER") or pwd.getpwuid(os.getuid()).pw_name
    home = pwd.getpwnam(user).pw_dir
    # 引数なし: 先頭が PWD= の行（＝引数が 0 個）
    assert lines[0] == f"PWD={_dest(tmp_path)}"
    assert f"USER={user}" in lines
    assert f"HOME={home}" in lines
    assert "SUDO_USER=unset" in lines


def test_default_command_is_bash_repo_wizard(tmp_path):
    marker = tmp_path / "real-path-ran.log"
    kit = _kit(tmp_path, preflight=_pf(tmp_path, "exit 0"))
    wiz = kit / "payload" / "presence-logger" / "scripts" / "setup-hub-wizard.sh"
    wiz.write_text(f'echo "$0 $#" > "{marker}"\nexit 0\n', encoding="utf-8")
    proc = _run_main(tmp_path, kit, extra={"COPY_FORCE_TTY": "1"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert marker.read_text(encoding="utf-8").strip() == \
        f"{_dest(tmp_path) / 'scripts' / 'setup-hub-wizard.sh'} 0"


def test_wizard_failure_does_not_change_exit_code(tmp_path):
    fake, wiz_log = _fake_wizard(tmp_path)
    kit = _kit(tmp_path, preflight=_pf(tmp_path, "exit 0"))
    proc = _run_main(tmp_path, kit, extra=_launch_env(fake, FAKE_WIZ_RC="5"))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert wiz_log.is_file()
    assert "完了していません（戻り値 5）" in proc.stdout


def test_preflight_runs_with_user_home(tmp_path):
    fake, _ = _fake_wizard(tmp_path)
    kit = _kit(tmp_path, preflight=_pf(tmp_path, 'echo "[OK] home: $HOME"\nexit 0'))
    proc = _run_main(tmp_path, kit, extra=_launch_env(fake))
    user = os.environ.get("USER") or pwd.getpwuid(os.getuid()).pw_name
    assert f"[OK] home: {pwd.getpwnam(user).pw_dir}" in proc.stdout


def test_preflight_prefers_kit_then_dest_scripts(tmp_path):
    fake, wiz_log = _fake_wizard(tmp_path)
    kit = _kit(tmp_path)
    (kit / "payload" / "presence-logger" / "scripts" / "preflight-new-hub.sh").write_text(
        "echo from-dest\nexit 0\n", encoding="utf-8")
    proc = _run_main(tmp_path, kit, extra=_launch_env(fake))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "from-dest" in proc.stdout
    assert wiz_log.is_file()


# --- コピー直後のオフライン部品の照合 ------------------------------------------

def _offline_kit(tmp_path, *, files=None, preflight="exit 0"):
    """.kit/offline に実ファイルと本物の SHA256SUMS を持つキット。"""
    import hashlib

    kit = _kit(tmp_path, preflight=_pf(tmp_path, preflight))
    root = kit / ".kit"
    files = files or {"offline/apt/a.deb": b"aaa", "offline/apt/b.deb": b"bbb",
                      "docker-images/x.tar": b"tar"}
    lines = []
    for rel, data in sorted(files.items()):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        lines.append(f"{hashlib.sha256(data).hexdigest()}  {rel}\n")
    (root / "offline" / "SHA256SUMS").write_text("".join(lines), encoding="utf-8")
    (root / "offline" / "kit-info.env").write_text("KIT_FORMAT=1\n", encoding="utf-8")
    return kit


def test_offline_copy_verifies_and_reports_count_and_time_hint(tmp_path):
    kit = _offline_kit(tmp_path)
    proc = _run_main(tmp_path, kit)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "数分〜十数分" in proc.stdout                      # 所要時間の目安
    assert "3 個を照合しました" in proc.stdout
    assert (_dest(tmp_path) / ".kit" / "offline" / "apt" / "a.deb").exists()


def test_offline_copy_stops_when_a_file_is_corrupt(tmp_path):
    kit = _offline_kit(tmp_path)
    # コピー元の中身が壊れている（途中で抜いた・読み取りエラー）状況
    (kit / ".kit" / "offline" / "apt" / "b.deb").write_bytes(b"broken")
    fake, wiz_log = _fake_wizard(tmp_path)
    proc = _run_main(tmp_path, kit, extra=_launch_env(fake))
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "USB が壊れているか、コピーが途中で止まりました" in proc.stderr
    assert "offline/apt/b.deb" in proc.stderr
    assert not wiz_log.exists()                              # 初期設定も点検も始めない
    assert not (tmp_path / "pf.log").exists()
    assert "✅" not in proc.stdout.split("照合")[-1]          # 成功表示を出さない


def test_offline_copy_stops_when_a_file_is_missing(tmp_path):
    kit = _offline_kit(tmp_path)
    (kit / ".kit" / "docker-images" / "x.tar").unlink()
    proc = _run_main(tmp_path, kit)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "USB が壊れているか、コピーが途中で止まりました" in proc.stderr
    assert "docker-images/x.tar" in proc.stderr


def test_offline_copy_stops_when_sums_table_is_missing_or_empty(tmp_path):
    kit = _offline_kit(tmp_path)
    (kit / ".kit" / "offline" / "SHA256SUMS").write_text("", encoding="utf-8")
    proc = _run_main(tmp_path, kit)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "USB が壊れているか、コピーが途中で止まりました" in proc.stderr


def test_kit_without_offline_part_copies_as_before(tmp_path):
    kit = _kit(tmp_path, preflight=_pf(tmp_path, "exit 0"))
    proc = _run_main(tmp_path, kit)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "照合" not in proc.stdout
    assert "数分〜十数分" not in proc.stdout


def test_offline_verified_copy_still_hides_warn_and_blocks_on_block(tmp_path):
    """既存の挙動（WARN は画面に出さずログ、BLOCK は止める）を壊していない。"""
    fake, wiz_log = _fake_wizard(tmp_path)
    kit = _offline_kit(
        tmp_path, preflight="echo '[WARN] time: z'\necho '[BLOCK] docker: x'\nexit 2")
    proc = _run_main(tmp_path, kit, extra=_launch_env(fake))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "[BLOCK] docker: x" in proc.stdout
    assert "[WARN]" not in proc.stdout
    assert not wiz_log.exists()
    log = (_dest(tmp_path) / ".kit" / "preflight.log").read_text(encoding="utf-8")
    assert "[WARN] time: z" in log


def test_gate_tells_preflight_not_to_reread_the_usb(tmp_path):
    fake, _wiz = _fake_wizard(tmp_path)
    kit = _offline_kit(
        tmp_path, preflight='echo "[INFO] skip=${PREFLIGHT_SKIP_SUMS:-unset}"\nexit 0')
    proc = _run_main(tmp_path, kit, extra=_launch_env(fake))
    assert "skip=1" in proc.stdout


def test_copy_without_user_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("USER", raising=False)
    monkeypatch.delenv("LOGNAME", raising=False)
    monkeypatch.delenv("SUDO_USER", raising=False)
    proc = _run_main(tmp_path, _kit(tmp_path), extra={"COPY_NO_WIZARD": "1"})
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert (_dest(tmp_path) / "hello.txt").read_text(encoding="utf-8") == "copied\n"
