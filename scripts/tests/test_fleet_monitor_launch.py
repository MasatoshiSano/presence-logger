"""「フリート監視」の置き方と起動スクリプトを検証する(ジョブC)。

実機の名簿・~/Desktop・子Pi には触れない。HOME は tmp、python/chromium/zenity は
PATH 先頭の偽物で、呼ばれた引数だけを記録する。
"""
import getpass
import os
import socket
import subprocess
import sys

from scripts.tests.shellhelp import REPO_ROOT, run_bash

TOOLS = REPO_ROOT / "desktop" / "presence-tools"
MONITOR = TOOLS / "fleet-monitor.sh"
LAUNCHER = REPO_ROOT / "desktop" / "launchers" / "フリート監視.desktop"
OLD_LAUNCHER = REPO_ROOT / "desktop" / "launchers" / "フリート管理.desktop"
SOURCE = "source scripts/bootstrap/70-desktop.sh"
OLD_BODY = ("[Desktop Entry]\nType=Application\nName=フリート管理\n"
            "Exec=chromium --app=http://localhost:8090\n")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---- ランチャー ----------------------------------------------------------

def test_launcher_is_renamed_to_the_generic_monitor_name():
    assert LAUNCHER.is_file()
    assert not OLD_LAUNCHER.exists()
    body = LAUNCHER.read_text(encoding="utf-8")
    assert "Name=フリート監視" in body
    assert "SSID" not in body
    assert "HIME" not in body
    assert "Exec=bash __TOOLS_DIR__/fleet-monitor.sh __REPO_DIR__" in body


def test_fleet_monitor_script_is_executable_and_parses():
    assert os.access(MONITOR, os.X_OK)
    subprocess.run(["bash", "-n", str(MONITOR)], check=True)  # noqa: S603, S607


# ---- 70-desktop.sh ---------------------------------------------------------

def _run_phase70(tmp_path, fake_bin, home):
    fake_bin("getent", f'echo "{getpass.getuser()}:x:1000:1000::{home}:/bin/bash"')
    fake_bin("nmcli", "exit 0")
    # 実機の 8090 のサーバーを入れ替えないよう、空いているポートへ向ける。
    env = dict(os.environ, SUDO_USER=getpass.getuser(), FLEET_UI_PORT=str(_free_port()))
    return run_bash(
        f'{SOURCE}; site_env_require() {{ :; }}; HOME_SSID=home-ssid; main',
        env=env, check=False)


def test_phase70_places_the_monitor_launcher_with_placeholders_filled(tmp_path, fake_bin):
    home = tmp_path / "home"
    home.mkdir()
    proc = _run_phase70(tmp_path, fake_bin, home)
    assert proc.returncode == 0, proc.stderr
    placed = home / "Desktop" / "フリート監視.desktop"
    assert placed.is_file()
    body = placed.read_text(encoding="utf-8")
    assert "__REPO_DIR__" not in body
    assert "__TOOLS_DIR__" not in body
    assert f"bash {home}/Desktop/presence-tools/fleet-monitor.sh {REPO_ROOT}" in body
    assert os.access(placed, os.X_OK)
    assert (home / "Desktop" / "presence-tools" / "fleet-monitor.sh").is_file()
    assert os.access(home / "Desktop" / "presence-tools" / "fleet-monitor.sh", os.X_OK)


def test_phase70_removes_our_old_launcher(tmp_path, fake_bin):
    home = tmp_path / "home"
    (home / "Desktop").mkdir(parents=True)
    old = home / "Desktop" / "フリート管理.desktop"
    old.write_text(OLD_BODY, encoding="utf-8")
    proc = _run_phase70(tmp_path, fake_bin, home)
    assert proc.returncode == 0, proc.stderr
    assert not old.exists()
    assert (home / "Desktop" / "フリート監視.desktop").is_file()


def test_phase70_keeps_an_unrelated_file_with_the_old_name(tmp_path, fake_bin):
    home = tmp_path / "home"
    (home / "Desktop").mkdir(parents=True)
    other = home / "Desktop" / "フリート管理.desktop"
    other.write_text("[Desktop Entry]\nName=誰かの自作\nExec=xterm\n", encoding="utf-8")
    proc = _run_phase70(tmp_path, fake_bin, home)
    assert proc.returncode == 0, proc.stderr
    assert other.read_text(encoding="utf-8").endswith("Exec=xterm\n")


def test_stale_launcher_cleanup_is_a_noop_when_absent(tmp_path):
    proc = run_bash(f'{SOURCE}; desktop_remove_stale_fleet_launcher "{tmp_path}"',
                    env=dict(os.environ), check=False)
    assert proc.returncode == 0


# ---- fleet-monitor.sh ------------------------------------------------------

def _fake_repo(tmp_path, site_env=None):
    repo = tmp_path / "repo"
    (repo / "fleet_ui").mkdir(parents=True)
    if site_env is not None:
        (repo / "site.env").write_text(site_env, encoding="utf-8")
    return repo


def _run_monitor(repo, port, wait="3"):
    env = dict(os.environ, FLEET_UI_PORT=str(port), FLEET_WAIT_SECS=wait)
    env.pop("AP_DEV", None)
    return subprocess.run(["bash", str(MONITOR), str(repo)], env=env,  # noqa: S603, S607
                          capture_output=True, text=True, timeout=60, check=False)


def test_already_listening_does_not_start_a_second_server(tmp_path, fake_bin):
    repo = _fake_repo(tmp_path)
    fake_bin("python3", 'echo "python3 $*" >> "$FAKE_LOG"')
    fake_bin("chromium", 'echo "chromium $*" >> "$FAKE_LOG"')
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        proc = _run_monitor(repo, port)
    assert proc.returncode == 0, proc.stderr
    log = fake_bin.log.read_text(encoding="utf-8")
    assert "python3" not in log
    assert f"chromium --app=http://localhost:{port}" in log


def test_not_listening_starts_the_server_from_the_repo_then_opens_the_browser(
        tmp_path, fake_bin):
    repo = _fake_repo(tmp_path, site_env="HUB_MODE=1\nAP_IF=wlan7\n")
    port = _free_port()
    # 偽 python3: 引数・cwd・AP_DEV を記録し、実際に待ち受けて「起動した」状態を作る。
    fake_bin("python3", f'''
echo "python3 $* cwd=$PWD AP_DEV=$AP_DEV" >> "$FAKE_LOG"
exec {sys.executable} -c "
import socket, time
s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(('127.0.0.1', {port})); s.listen(5); time.sleep(8)"
''')
    fake_bin("chromium", 'echo "chromium $*" >> "$FAKE_LOG"')
    proc = _run_monitor(repo, port)
    assert proc.returncode == 0, proc.stderr
    log = fake_bin.log.read_text(encoding="utf-8")
    assert f"python3 -m fleet_ui.server cwd={repo} AP_DEV=wlan7" in log
    assert log.index("python3") < log.index("chromium")
    assert (repo / "logs").is_dir()


def test_prefers_the_repo_venv_python(tmp_path, fake_bin):
    repo = _fake_repo(tmp_path)
    (repo / ".venv" / "bin").mkdir(parents=True)
    port = _free_port()
    venv_py = repo / ".venv" / "bin" / "python"
    venv_py.write_text(f'#!/usr/bin/env bash\necho "venv $*" >> "$FAKE_LOG"\n'
                       f'exec {sys.executable} -c "\nimport socket,time\n'
                       f's=socket.socket();s.bind((\'127.0.0.1\',{port}));s.listen(5);time.sleep(8)"\n',
                       encoding="utf-8")
    venv_py.chmod(0o755)
    fake_bin("python3", 'echo "system-python3" >> "$FAKE_LOG"')
    fake_bin("chromium", 'echo "chromium $*" >> "$FAKE_LOG"')
    proc = _run_monitor(repo, port)
    assert proc.returncode == 0, proc.stderr
    log = fake_bin.log.read_text(encoding="utf-8")
    assert "venv -m fleet_ui.server" in log
    assert "system-python3" not in log


def test_server_that_never_listens_fails_loudly_and_opens_no_browser(tmp_path, fake_bin):
    repo = _fake_repo(tmp_path)
    port = _free_port()
    fake_bin("python3", "exit 1")
    fake_bin("chromium", 'echo "chromium $*" >> "$FAKE_LOG"')
    fake_bin("zenity", 'echo "zenity $*" >> "$FAKE_LOG"')
    proc = _run_monitor(repo, port, wait="1")
    assert proc.returncode != 0
    assert "起動できませんでした" in proc.stderr
    assert str(repo / "logs" / "fleet-ui.log") in proc.stderr
    log = fake_bin.log.read_text(encoding="utf-8")
    assert "chromium" not in log
    assert "zenity --error" in log
    assert "起動できませんでした" in log


def test_missing_repo_fails_loudly_without_starting_anything(tmp_path, fake_bin):
    port = _free_port()
    fake_bin("python3", 'echo "python3 $*" >> "$FAKE_LOG"')
    fake_bin("zenity", 'echo "zenity $*" >> "$FAKE_LOG"')
    proc = _run_monitor(tmp_path / "nowhere", port, wait="1")
    assert proc.returncode != 0
    assert "見つかりません" in proc.stderr
    assert "python3" not in fake_bin.log.read_text(encoding="utf-8").replace("zenity", "")


# ---- 文書 ------------------------------------------------------------------

def test_docs_no_longer_say_the_monitor_is_not_installed():
    doc = (REPO_ROOT / "docs" / "NEW-HUB-SETUP.md").read_text(encoding="utf-8")
    assert "フリート監視のブラウザ常駐（fleet-ui）は**置かない**" not in doc
    assert "ブラウザのフリート管理は置かない" not in doc
    assert "ブラウザのフリート管理は起動しない" not in doc
    assert "フリート監視" in doc
    assert "fleet-monitor.sh" in doc


def test_link_doc_states_the_key_promises():
    doc = (REPO_ROOT / "docs" / "2026-11-04-fleet-monitor-link.md").read_text(encoding="utf-8")
    for needle in ("子は止まらない", "記録は届き続け", "子をこのハブへ付ける",
                   "fleet/hidden_children.json", "隠した子", "引き継ぐ", "消える",
                   "変わる", "変わらない", "件数は確認できません"):
        assert needle in doc, needle
