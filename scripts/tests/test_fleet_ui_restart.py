"""古いフリート監視サーバーの入れ替え(scripts/lib/fleet-ui-restart.sh と起動スクリプト)。

実機のサーバー(8090)・systemd・sudo には触れない。ss / ps / systemctl / sudo は PATH 先頭の偽物、
待ち受けは偽の ss が返す pid で表す。偽の systemctl が呼ばれた引数だけを記録する。
"""
import os
import socket
import subprocess
import time

from scripts.tests.shellhelp import REPO_ROOT, run_bash

LIB = REPO_ROOT / "scripts" / "lib" / "fleet-ui-restart.sh"
MONITOR = REPO_ROOT / "desktop" / "presence-tools" / "fleet-monitor.sh"


_LISTEN = 'LISTEN 0 5 127.0.0.1:8090 0.0.0.0:* users:((\\"python\\",pid=$p,fd=3))'


def _repo(tmp_path, code_age=1000):
    """fleet_ui のコードの更新時刻が code_age 秒前の偽リポジトリ。"""
    repo = tmp_path / "repo"
    (repo / "fleet_ui" / "static").mkdir(parents=True)
    old = time.time() - code_age
    for f in (repo / "fleet_ui" / "server.py", repo / "fleet_ui" / "static" / "index.html"):
        f.write_text("x", encoding="utf-8")
        os.utime(f, (old, old))
    return repo


def _fake_server(tmp_path, fake_bin, *, etimes, args="python -m fleet_ui.server", restart_ok=True,
                 service=True, sudo_ok=False, pid="4242"):
    """偽の ss / ps / systemctl / sudo。restart 成功時は ss が返す pid が変わる。"""
    pidfile = tmp_path / "listener.pid"
    pidfile.write_text(pid, encoding="utf-8")
    fake_bin("ss", f'p=$(cat "{pidfile}"); [ -n "$p" ] && echo "{_LISTEN}"; true')
    fake_bin("ps", f'case "$*" in *etimes*) echo "  {etimes}";; *args*) echo "{args}";; esac')
    restart = f'echo 9999 > "{pidfile}"; exit 0' if restart_ok else "exit 1"
    fake_bin("systemctl", f'echo "systemctl $*" >> "$FAKE_LOG"\n'
                          f'case "$1" in cat) exit {0 if service else 1};; '
                          f'restart) {restart};; esac')
    fake_bin("sudo", f'echo "sudo $*" >> "$FAKE_LOG"; exit {0 if sudo_ok else 1}')
    return pidfile


def _call(repo, port="8090"):
    return run_bash(f'source {LIB}; fleet_ui_restart_if_stale "{repo}" {port}',
                    env=dict(os.environ), check=False)


def test_stale_server_with_service_is_restarted_and_verified(tmp_path, fake_bin):
    repo = _repo(tmp_path, code_age=1000)
    _fake_server(tmp_path, fake_bin, etimes=5000)          # 起動 5000秒前 < コード 1000秒前
    r = _call(repo)
    assert r.returncode == 0, r.stderr
    assert "systemctl restart fleet-ui.service" in fake_bin.log.read_text(encoding="utf-8")


def test_fresh_server_is_left_alone(tmp_path, fake_bin):
    repo = _repo(tmp_path, code_age=1000)
    _fake_server(tmp_path, fake_bin, etimes=10)            # コードより後に起動
    r = _call(repo)
    assert r.returncode == 0
    assert "restart" not in fake_bin.log.read_text(encoding="utf-8")


def test_cannot_restart_prints_the_command_and_fails(tmp_path, fake_bin):
    repo = _repo(tmp_path)
    _fake_server(tmp_path, fake_bin, etimes=5000, restart_ok=False, sudo_ok=False)
    r = _call(repo)
    assert r.returncode != 0
    assert "sudo systemctl restart fleet-ui.service" in r.stderr
    assert "sudo -n systemctl restart" in fake_bin.log.read_text(encoding="utf-8")


def test_restart_that_does_not_change_the_listener_is_a_failure(tmp_path, fake_bin):
    """systemctl は成功を返したが、同じ pid が待ち受けたまま。成功扱いにしない。"""
    repo = _repo(tmp_path)
    pidfile = _fake_server(tmp_path, fake_bin, etimes=5000)
    fake_bin("systemctl", 'case "$1" in cat) exit 0;; restart) exit 0;; esac')
    assert pidfile.read_text(encoding="utf-8") == "4242"
    r = run_bash(f'source {LIB}; fleet_ui_restart_if_stale "{repo}" 8090',
                 env=dict(os.environ, PATH=os.environ["PATH"]), check=False)
    assert r.returncode != 0
    assert "待ち受けていません" in r.stderr


def test_without_service_the_old_process_is_stopped(tmp_path, fake_bin):
    repo = _repo(tmp_path)
    # 孫プロセスにして init に引き取らせる(止めたあとゾンビで残り、生存判定を狂わせないため)
    spawn = subprocess.run(["bash", "-c", "sleep 30 >/dev/null 2>&1 & echo $!"],  # noqa: S603, S607
                           capture_output=True, text=True, check=True)
    cpid = int(spawn.stdout.strip())
    try:
        pidfile = _fake_server(tmp_path, fake_bin, etimes=5000, service=False, pid=str(cpid))
        # 偽の ss: プロセスが生きているあいだだけ pid を返す
        fake_bin("ss", f'p=$(cat "{pidfile}"); kill -0 "$p" 2>/dev/null && echo "{_LISTEN}"; true')
        r = _call(repo)
        assert r.returncode == 0, r.stderr
        assert not os.path.exists(f"/proc/{cpid}")         # 止まっている
        assert "restart" not in fake_bin.log.read_text(encoding="utf-8")
    finally:
        try:
            os.kill(cpid, 9)
        except ProcessLookupError:
            pass


def test_other_program_on_the_port_is_never_touched(tmp_path, fake_bin):
    repo = _repo(tmp_path)
    _fake_server(tmp_path, fake_bin, etimes=5000, args="nginx: master process")
    r = _call(repo)
    assert r.returncode == 0
    assert "restart" not in fake_bin.log.read_text(encoding="utf-8")


def test_nothing_listening_is_a_noop(tmp_path, fake_bin):
    repo = _repo(tmp_path)
    pidfile = _fake_server(tmp_path, fake_bin, etimes=5000)
    pidfile.write_text("", encoding="utf-8")
    assert _call(repo).returncode == 0


# ---- fleet-monitor.sh からの呼び出し --------------------------------------------

def _monitor(repo, port):
    env = dict(os.environ, FLEET_UI_PORT=str(port), FLEET_WAIT_SECS="2")
    env.pop("AP_DEV", None)
    return subprocess.run(["bash", str(MONITOR), str(repo)], env=env,  # noqa: S603, S607
                          capture_output=True, text=True, timeout=60, check=False)


def _with_lib(repo):
    (repo / "scripts" / "lib").mkdir(parents=True)
    (repo / "scripts" / "lib" / "fleet-ui-restart.sh").write_text(
        LIB.read_text(encoding="utf-8"), encoding="utf-8")


def test_monitor_fails_loudly_when_stale_server_cannot_be_restarted(tmp_path, fake_bin):
    repo = _repo(tmp_path)
    _with_lib(repo)
    _fake_server(tmp_path, fake_bin, etimes=5000, restart_ok=False)
    fake_bin("chromium", 'echo "chromium $*" >> "$FAKE_LOG"')
    fake_bin("zenity", 'echo "zenity $*" >> "$FAKE_LOG"')
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        r = _monitor(repo, srv.getsockname()[1])
    assert r.returncode != 0
    assert "sudo systemctl restart fleet-ui.service" in r.stderr
    log = fake_bin.log.read_text(encoding="utf-8")
    assert "chromium" not in log
    assert "zenity --error" in log


def test_monitor_opens_the_browser_when_the_server_is_current(tmp_path, fake_bin):
    repo = _repo(tmp_path)
    _with_lib(repo)
    _fake_server(tmp_path, fake_bin, etimes=10)
    fake_bin("chromium", 'echo "chromium $*" >> "$FAKE_LOG"')
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        r = _monitor(repo, srv.getsockname()[1])
    assert r.returncode == 0, r.stderr
    log = fake_bin.log.read_text(encoding="utf-8")
    assert "chromium" in log
    assert "restart" not in log


def test_phase70_calls_the_check_and_fails_when_it_cannot_restart():
    text = (REPO_ROOT / "scripts" / "bootstrap" / "70-desktop.sh").read_text(encoding="utf-8")
    assert "fleet_ui_restart_if_stale" in text
    assert "return 1" in text.split("fleet_ui_restart_if_stale")[1]
