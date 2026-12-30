"""拠点ごとに違う名前(工場WiFiのSSID・DB名・NTP)が site.env に追従することを検証する。

展開先の機体は FACTORY_SSID / ORACLE_SERVICE などが拠点ごとに違う。コードや画面に
前の拠点の名前が残る・読めない site.env で既定名に黙って落ちる、が起きないことを確かめる。
疑似 site.env(FACTORY_SSID=TEST-FACTORY 等)を使い、実機の無線・~/Desktop・site.env は触らない
(nmcli は偽物に差し替え、呼ばれたら記録する。HOME / ETC_DIR / site.env は tmp)。

  (a) ランチャーが汎用名で、SSID が Name/Exec/Comment に入らない
  (b) デスクトップのコピーから(リポジトリの外から)site.env を見つけられる
  (c) site.env が無い/FACTORY_SSID が空だと理由を出して止まる
  (d) 画面メッセージに HHC001 等の固定値が残らない
  + 改名で壊れる参照が無い(旧名が残っていない)
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.tests.shellhelp import REPO_ROOT, run_bash
from scripts.tests.wifi_fakes import NORMAL, clean_env, make_fake_net

TOOLS = REPO_ROOT / "desktop" / "presence-tools"
LAUNCHERS = REPO_ROOT / "desktop" / "launchers"

FACTORY = "TEST-FACTORY"
HOME_WIFI = "TEST-HOME"
SERVICE = "TESTDB"
OLD_SSID = "HIME-H-REAP"
OLD_SERVICE = "HHC001"

# 実装A(_find-repo.sh)の契約だけを再現するスタブ:
#   presence_repo_dir は引数なし。成功時に絶対パスを標準出力へ1行・rc0、失敗時は理由を stderr・非0。
STUB_FIND_REPO = """\
# shellcheck shell=bash
presence_repo_dir() {
    if [ -n "${STUB_REPO:-}" ] && [ -d "$STUB_REPO" ]; then
        (cd "$STUB_REPO" && pwd); return 0
    fi
    echo "✖ presence-logger のリポジトリが見つかりません(スタブ)" >&2
    return 1
}
"""


def _site_env_text(factory=FACTORY, home=HOME_WIFI, service=SERVICE) -> str:
    body = (REPO_ROOT / "site.env.example").read_text(encoding="utf-8")
    for key, val in (("FACTORY_SSID", factory), ("HOME_SSID", home), ("ORACLE_SERVICE", service)):
        body = re.sub(rf"(?m)^{key}=\S*", f"{key}={val}", body)
    return re.sub(r'(?m)^SNTP_SERVERS="[^"]*"', 'SNTP_SERVERS="192.0.2.7"', body)


def _write_profiles(path: Path, names: list[str], service: str = SERVICE) -> None:
    out = ["profiles:"] if names else ["profiles: {}"]
    for n in names:
        out += [
            f"  {n}:",
            "    oracle:",
            "      host: 192.0.2.10",
            "      port: 1521",
            f"      service_name: {service}",
            "      user: u",
            "      table_name: HF1RCM01",
            "    station:",
            "      sta_no1: '1'",
            "      sta_no2: '2'",
            "      sta_no3: '3'",
        ]
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


@pytest.fixture
def site(tmp_path):
    """tmp にリポジトリ(scripts/lib だけ本物)と、リポジトリ外のデスクトップのコピーを作る。"""
    repo = tmp_path / "repo"
    (repo / "scripts" / "lib").mkdir(parents=True)
    shutil.copy(REPO_ROOT / "scripts" / "lib" / "site-names.sh", repo / "scripts" / "lib")
    shutil.copy(REPO_ROOT / "scripts" / "lib" / "wifi-role.sh", repo / "scripts" / "lib")
    (repo / "site.env").write_text(_site_env_text(), encoding="utf-8")
    tools = tmp_path / "Desktop" / "presence-tools"
    shutil.copytree(TOOLS, tools)
    (tools / "_find-repo.sh").write_text(STUB_FIND_REPO, encoding="utf-8")
    profiles = tmp_path / "profiles.yaml"
    _write_profiles(profiles, [FACTORY])

    class Site:
        pass

    s = Site()
    s.repo, s.tools, s.profiles = repo, tools, profiles
    s.net = make_fake_net(tmp_path / "sysfs", NORMAL)   # 実機の無線には触らない
    return s


def _env(site, **extra) -> dict:
    env = {k: v for k, v in os.environ.items()
           if k not in ("FACTORY_SSID", "PROFILE_NAME", "HOME_SSID", "ORACLE_SERVICE",
                        "SNTP_SERVERS", "HUB_MODE", "PRESENCE_SITE_ENV")}
    env.update({k: v for k, v in clean_env(site.net).items() if k in ("SYSFS_NET",)})
    for k in ("FACTORY_IF", "AP_IF", "IFNAME", "WIFI_ROLE_NMCLI", "WIFI_ROLE_BUILTIN_DRIVER"):
        env.pop(k, None)
    env.update(STUB_REPO=str(site.repo), PROFILES_YAML=str(site.profiles), DRY_RUN="1")
    env.update(extra)
    return env


def _run_recent(site, env, answers="\n" * 8):
    return subprocess.run(  # noqa: S603
        ["bash", str(site.tools / "show-recent-records.sh")],  # noqa: S607
        input=answers, env=env, capture_output=True, text=True, check=False, timeout=60,
    )


# ---------------------------------------------------------------- (a) ランチャー

def test_launchers_have_generic_names_and_no_ssid():
    names = {p.name for p in LAUNCHERS.glob("*.desktop")}
    assert "工場WiFi-接続.desktop" in names
    assert "工場WiFi-切断.desktop" in names
    assert not [n for n in names if "HIME" in n], "旧名のアイコンが残っている"
    for name, title, script, label in (
        ("工場WiFi-接続.desktop", "工場WiFi 接続", "connect-factory-wifi.sh", "工場WiFiに接続"),
        ("工場WiFi-切断.desktop", "工場WiFi 切断", "disconnect-factory-wifi.sh", "工場WiFiを切断"),
    ):
        body = (LAUNCHERS / name).read_text(encoding="utf-8")
        assert f"Name={label}\n" in body
        assert f"Name[ja]={label}\n" in body
        assert f'lxterminal -t "{title}"' in body
        assert f"__TOOLS_DIR__/{script}" in body
        assert OLD_SSID not in body
        assert "hime-h-reap" not in body


@pytest.fixture
def deployed(tmp_path, fake_bin):
    """70-desktop.sh の main を疑似 site.env・偽 getent/nmcli で動かし、デスクトップを返す。"""
    home = tmp_path / "home"
    home.mkdir()
    user = subprocess.run(["id", "-un"], capture_output=True, text=True,  # noqa: S603,S607
                          check=True).stdout.strip()
    fake_bin("getent", f'echo "{user}:x:1000:1000::{home}:/bin/bash"')
    # 実機の NetworkManager には触らない。呼ばれたら記録して失敗させる。
    fake_bin("nmcli", 'printf "nmcli %s\\n" "$*" >> "$FAKE_LOG"; exit 1')
    site_repo = tmp_path / "siterepo"
    site_repo.mkdir()
    (site_repo / "site.env").write_text(_site_env_text(), encoding="utf-8")
    etc = tmp_path / "etc"
    etc.mkdir()
    env = dict(os.environ, SUDO_USER=user, SITE_ENV_REPO_DIR=str(site_repo), ETC_DIR=str(etc))
    proc = run_bash("source scripts/bootstrap/70-desktop.sh; main", env=env, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert fake_bin.log.read_text(encoding="utf-8") == "", "テスト中に nmcli が呼ばれた"
    return home / "Desktop"


def test_rendered_launchers_follow_the_site_env_without_leaking_any_ssid(deployed):
    for name in ("工場WiFi-接続.desktop", "工場WiFi-切断.desktop"):
        body = (deployed / name).read_text(encoding="utf-8")
        assert "__" not in body, "置換されていないプレースホルダ"
        assert str(deployed / "presence-tools") in body
        assert OLD_SSID not in body
        assert FACTORY not in body, "工場WiFiの名前は Name/Exec/Comment に入れない"
    assert HOME_WIFI in (deployed / "工場WiFi-切断.desktop").read_text(encoding="utf-8")
    assert not list(deployed.glob("HIME-H-REAP-*.desktop"))


# --- 旧名の片付け(自分が作ったものだけ)

def _legacy_setup(tmp_path, repo_ships_old=False):
    desk = tmp_path / "Desktop"
    tools, repo = desk / "presence-tools", tmp_path / "r"
    tools.mkdir(parents=True)
    (repo / "desktop" / "presence-tools").mkdir(parents=True)
    for s in ("connect-hime-h-reap.sh", "disconnect-hime-h-reap.sh"):
        (tools / s).write_text("#!/bin/bash\n", encoding="utf-8")
        if repo_ships_old:
            (repo / "desktop" / "presence-tools" / s).write_text("#!/bin/bash\n", encoding="utf-8")
    return desk, tools, repo


def _remove(desk, tools, repo):
    return run_bash(
        'source scripts/bootstrap/70-desktop.sh; '
        f'desktop_remove_legacy "{desk}" "{tools}" "{repo}"',
        env=dict(os.environ), check=False)


def test_legacy_icons_and_scripts_we_created_are_removed(tmp_path):
    desk, tools, repo = _legacy_setup(tmp_path)
    (desk / "HIME-H-REAP-接続.desktop").write_text(
        f'Exec=lxterminal -t "x" -e sudo bash {tools}/connect-hime-h-reap.sh --hold\n',
        encoding="utf-8")
    (desk / "HIME-H-REAP-切断.desktop").write_text(
        f'Exec=lxterminal -t "x" -e sudo bash {tools}/disconnect-hime-h-reap.sh --hold\n',
        encoding="utf-8")
    assert _remove(desk, tools, repo).returncode == 0
    assert not list(desk.glob("HIME-H-REAP-*.desktop"))
    assert not (tools / "connect-hime-h-reap.sh").exists()
    assert not (tools / "disconnect-hime-h-reap.sh").exists()


def test_users_own_file_with_the_old_name_is_kept(tmp_path):
    desk, tools, repo = _legacy_setup(tmp_path)
    mine = desk / "HIME-H-REAP-接続.desktop"
    mine.write_text("Exec=/usr/bin/my-own-tool\n", encoding="utf-8")
    assert _remove(desk, tools, repo).returncode == 0
    assert mine.exists(), "自分が作ったと確かめられないアイコンは消さない"


def test_old_scripts_are_kept_while_the_repo_still_ships_them(tmp_path):
    desk, tools, repo = _legacy_setup(tmp_path, repo_ships_old=True)
    assert _remove(desk, tools, repo).returncode == 0
    assert (tools / "connect-hime-h-reap.sh").exists()


# ---------------------------------------------------------------- (b) コピーから site.env を探せる

def test_desktop_copy_reads_the_site_env_of_the_repo_it_finds(site):
    proc = _run_recent(site, _env(site))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert FACTORY in proc.stdout        # SSID 警告に site.env の名前が出る
    assert f"192.0.2.10:1521/{SERVICE}" in proc.stdout
    assert str(site.repo) not in str(site.tools), "コピーはリポジトリの外に置いてある"


def test_environment_overrides_the_site_env(site):
    # 環境変数の明示(試験・一時上書き)は site.env より優先
    _write_profiles(site.profiles, ["OVERRIDE-NET"])
    proc = _run_recent(site, _env(site, PROFILE_NAME="OVERRIDE-NET"))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "OVERRIDE-NET" in proc.stdout


# ---------------------------------------------------------------- (c) 取れなければ止まる

def test_stops_when_the_repo_cannot_be_found(site):
    env = _env(site)
    env.pop("STUB_REPO")
    proc = _run_recent(site, env)
    assert proc.returncode != 0
    assert "見つかりません" in proc.stderr
    assert OLD_SSID not in proc.stdout + proc.stderr


def test_stops_when_factory_ssid_is_empty_even_if_one_profile_exists(site):
    (site.repo / "site.env").write_text(_site_env_text(factory=""), encoding="utf-8")
    proc = _run_recent(site, _env(site))
    assert proc.returncode != 0
    assert "FACTORY_SSID" in proc.stderr
    assert OLD_SSID not in proc.stdout + proc.stderr


def test_stops_when_site_env_is_missing_and_profiles_are_ambiguous(site):
    (site.repo / "site.env").unlink()
    _write_profiles(site.profiles, ["NET-A", "NET-B"])
    proc = _run_recent(site, _env(site))
    assert proc.returncode != 0
    assert "site.env" in proc.stderr
    assert "FACTORY_SSID" in proc.stderr
    assert OLD_SSID not in proc.stdout + proc.stderr

    _write_profiles(site.profiles, [])
    proc = _run_recent(site, _env(site))
    assert proc.returncode != 0


def test_site_env_missing_with_exactly_one_profile_uses_it_and_says_so(site):
    # site.env を作る前の既存機: プロファイルが1つだけならその名前。使ったことは画面に出す。
    (site.repo / "site.env").unlink()
    _write_profiles(site.profiles, ["ONLY-NET"])
    proc = _run_recent(site, _env(site))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "ONLY-NET" in proc.stderr
    assert "site.env が見つかりません" in proc.stderr


def test_pipeline_monitor_hands_the_site_name_to_python_or_stops(site, fake_bin):
    fake_bin("mosquitto_sub", "exit 0")
    real_python = shutil.which("python3")
    fake_bin("python3", f'if [ "$1" = "-m" ]; then echo "PROFILE_NAME=$PROFILE_NAME"; exit 0; fi; '
                        f'exec {real_python} "$@"')
    script = str(site.tools / "pipeline-monitor.sh")
    proc = subprocess.run(["bash", script], env=_env(site), capture_output=True, text=True,  # noqa: S603,S607
                          check=False, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert f"PROFILE_NAME={FACTORY}" in proc.stdout
    assert OLD_SSID not in proc.stdout

    (site.repo / "site.env").write_text(_site_env_text(factory=""), encoding="utf-8")
    proc = subprocess.run(["bash", script], env=_env(site), capture_output=True, text=True,  # noqa: S603,S607
                          check=False, timeout=60)
    assert proc.returncode != 0
    assert "FACTORY_SSID" in proc.stderr
    assert "PROFILE_NAME=" not in proc.stdout


def test_pipeline_monitor_python_has_no_fallback_ssid():
    src = (TOOLS / "pipeline_monitor" / "__main__.py").read_text(encoding="utf-8")
    assert OLD_SSID not in src
    assert 'os.environ.get("PROFILE_NAME", "")' in src


# ---------------------------------------------------------------- (d) 画面に固定値が残らない

def test_recent_records_screen_shows_the_site_values_not_fixed_ones(site):
    _write_profiles(site.profiles, [FACTORY], service="OTHERDB")
    proc = _run_recent(site, _env(site))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "OTHERDB" in proc.stdout
    for fixed in (OLD_SSID, OLD_SERVICE, "133.141.247", "UFI_103134"):
        assert fixed not in proc.stdout + proc.stderr


def test_site_names_load_reads_site_env_without_leaking_other_variables(site):
    out = run_bash(
        f'source "{site.repo}/scripts/lib/site-names.sh"; '
        f'site_names_load "{site.repo}/site.env"; '
        'echo "$FACTORY_SSID|$ORACLE_SERVICE|$SNTP_SERVERS|$HOME_SSID"; '
        'echo "${HUB_HOSTNAME:-unset}"',
        env=_env(site)).stdout.splitlines()
    assert out[0] == f"{FACTORY}|{SERVICE}|192.0.2.7|{HOME_WIFI}"
    assert out[1] == "unset", "キー一覧の外の変数(HUB_HOSTNAME 等)は持ち込まない"


FIXED = re.compile(r"HIME-H-REAP|HHC001|133\.141\.247|UFI_103134|HIMEREAP(?!_)")
# 拠点の値を画面・既定値に出さないファイル。
SCREEN_FILES = [
    "desktop/presence-tools/connect-factory-wifi.sh",
    "desktop/presence-tools/disconnect-factory-wifi.sh",
    "desktop/presence-tools/mode-prod.sh",
    "desktop/presence-tools/setup-dongle-ap.sh",
    "desktop/presence-tools/README-dongle-ap.txt",
    "desktop/presence-tools/mode-dev.sh",
    "desktop/presence-tools/show-recent-records.sh",
    "desktop/presence-tools/watch-records.sh",
    "desktop/presence-tools/pipeline-monitor.sh",
    "desktop/presence-tools/setup-autostart.sh",
    "desktop/presence-tools/README.txt",
    "desktop/presence-tools/_render.py",
    "desktop/presence-tools/_render_recent.py",
    "desktop/presence-tools/pipeline_monitor/__main__.py",
    "desktop/launchers/工場WiFi-接続.desktop",
    "desktop/launchers/工場WiFi-切断.desktop",
    "desktop/launchers/直近30件.desktop",
    "desktop/launchers/記録モニタ.desktop",
    "scripts/live_himereap_run.sh",
    "scripts/check_himereap_recent.sh",
    "scripts/cleanup_himereap_rows.sh",
    "scripts/verify_himereap_oracle.sh",
]


@pytest.mark.parametrize("rel", SCREEN_FILES)
def test_no_fixed_site_value_in_screen_and_default_files(rel):
    text = (REPO_ROOT / rel).read_text(encoding="utf-8")
    hits = [line.strip() for line in text.splitlines() if FIXED.search(line)]
    assert not hits, f"{rel} に拠点固有の固定値が残っている: {hits[:3]}"


@pytest.mark.parametrize("rel", [
    "scripts/live_himereap_run.sh", "scripts/check_himereap_recent.sh",
    "scripts/cleanup_himereap_rows.sh", "scripts/verify_himereap_oracle.sh"])
def test_root_scripts_take_names_from_site_env_and_stop_without_them(rel):
    text = (REPO_ROOT / rel).read_text(encoding="utf-8")
    assert "site_names_require_factory" in text
    assert 'PROFILE_NAME="$FACTORY_SSID"' in text
    assert "HOME_SSID" in text
    assert "exit 1" in text


# ---------------------------------------------------------------- 改名で壊れる参照が無い

OLD_NAME = re.compile(
    r"connect-hime-h-reap|disconnect-hime-h-reap|HIME-H-REAP-接続|HIME-H-REAP-切断")
# 旧名が残ってよい所: 過去の記録(content/・計画書)と、旧名の片付け自身とその試験だけ。
OLD_NAME_ALLOWED = (
    "content/", "docs/superpowers/",
    "scripts/bootstrap/70-desktop.sh", "scripts/tests/test_site_names.py",
)


def _tracked_text_files():
    out = subprocess.run(["git", "ls-files", "-z"], cwd=REPO_ROOT, capture_output=True,  # noqa: S603,S607
                         check=True).stdout.decode("utf-8")
    for rel in filter(None, out.split("\0")):
        p = REPO_ROOT / rel
        if p.is_file():
            try:
                yield rel, p.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue


def test_no_reference_to_the_old_script_and_icon_names_remains():
    bad = [rel for rel, text in _tracked_text_files()
           if not rel.startswith(OLD_NAME_ALLOWED) and OLD_NAME.search(text)]
    assert not bad, f"旧名の参照が残っている: {bad}"


def test_old_script_files_are_gone():
    for old in ("connect-hime-h-reap.sh", "disconnect-hime-h-reap.sh"):
        assert not (TOOLS / old).exists(), f"{old} が残っている(旧名は残さない)"


def test_every_launcher_exec_target_exists():
    missing = []
    for p in LAUNCHERS.glob("*.desktop"):
        for m in re.finditer(r"__TOOLS_DIR__/(\S+\.sh)", p.read_text(encoding="utf-8")):
            if not (TOOLS / m.group(1)).is_file():
                missing.append((p.name, m.group(1)))
    assert not missing


# ------------------------------------------------ 接続・切断・mode-prod(root 実行を偽装)

def _write_connect_profiles(path: Path, name: str, service: str = SERVICE) -> None:
    path.write_text(
        "profiles:\n"
        f"  {name}:\n"
        "    wifi:\n"
        "      psk: pskvalue1\n"
        "      hidden: true\n"
        "      static_ipv4:\n"
        "        address: 192.0.2.50/24\n"
        "        gateway: 192.0.2.1\n"
        "        dns: [192.0.2.2]\n"
        "    oracle:\n"
        "      host: 192.0.2.10\n"
        "      port: 1521\n"
        f"      service_name: {service}\n", encoding="utf-8")


@pytest.fixture
def root_run(site, fake_bin):
    """接続/切断/mode-prod を偽の root と偽コマンドで流す。実機の無線には触らない。"""
    _write_connect_profiles(site.profiles, FACTORY)
    fake_bin("nmcli", 'printf "nmcli %s\\n" "$*" >> "$FAKE_LOG"; '
                      'if [[ " $* " == *" --active "* ]]; then echo "$FAKE_ACTIVE"; fi; exit 0')
    for name in ("iw", "systemctl", "docker", "sleep", "iwgetid"):
        fake_bin(name, ":")
    fake_bin("timedatectl", "echo yes")

    def run(script: str, *args: str, **extra):
        env = _env(site, FAKE_ACTIVE=extra.pop("active", FACTORY),
                   SECRETS_ENV=str(site.profiles.parent / "no-secrets.env"), **extra)
        return subprocess.run(  # noqa: S603
            ["unshare", "-r", "bash", str(site.tools / script), *args],  # noqa: S607
            env=env, capture_output=True, text=True, check=False, timeout=120)

    run.log = lambda: fake_bin.log.read_text(encoding="utf-8")
    return run


def test_connect_follows_the_site_env_from_a_desktop_copy(site, root_run):
    proc = root_run("connect-factory-wifi.sh")
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0, out
    log = root_run.log()
    assert f'con-name {FACTORY}' in log
    assert f"ssid {FACTORY}" in log
    # 工場宛ルートは site.env の FACTORY_SUBNETS(サンプルの値)から
    assert "133.141.247.101/32 192.0.2.1" in log
    assert SERVICE in out
    assert "192.0.2.7" in out
    assert "10.42.0.1" in out                      # AP_GW_IP(site.env の値)
    for fixed in (OLD_SSID, OLD_SERVICE, "133.141.247.101 ", "UFI_103134"):
        assert fixed not in out, fixed


def test_connect_shows_the_ap_gateway_and_ssid_from_site_env(site, root_run):
    body = re.sub(r"(?m)^(AP_SSID|AP_GW_IP)=\S*\n", "", _site_env_text()) + \
        "AP_SSID=test-ap\nAP_GW_IP=10.99.0.1\n"
    (site.repo / "site.env").write_text(body, encoding="utf-8")
    proc = root_run("connect-factory-wifi.sh")
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0, out
    assert "test-ap" in out
    assert "10.99.0.1" in out
    assert "connection up test-ap-ap" in root_run.log()
    assert "10.42.0.1" not in out
    assert "presence-hub" not in out


def test_connect_derives_routes_when_factory_subnets_is_not_set(site, root_run):
    body = re.sub(r'(?m)^FACTORY_SUBNETS=.*\n', "", _site_env_text())
    (site.repo / "site.env").write_text(body, encoding="utf-8")
    proc = root_run("connect-factory-wifi.sh")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    # ORACLE_HOST(10.166.5.93)/24・FACTORY_DNS(2つ)/24・SNTP(/32)から作る
    assert "10.166.5.0/24 192.0.2.1" in root_run.log()
    assert "192.0.2.7/32 192.0.2.1" in root_run.log()


@pytest.mark.parametrize("script", ["connect-factory-wifi.sh", "disconnect-factory-wifi.sh",
                                    "mode-prod.sh", "mode-dev.sh"])
def test_root_tools_stop_without_a_usable_site_env(site, root_run, script):
    # (c) リポジトリが無い
    proc = root_run(script, STUB_REPO="")
    assert proc.returncode != 0
    assert "見つかりません" in proc.stderr
    # site.env が空の FACTORY_SSID(プロファイルが1つあっても黙って使わない)
    (site.repo / "site.env").write_text(_site_env_text(factory=""), encoding="utf-8")
    proc = root_run(script)
    assert proc.returncode != 0
    assert "FACTORY_SSID" in proc.stderr
    out = proc.stdout + proc.stderr
    assert OLD_SSID not in out
    assert "connection up" not in root_run.log()
    assert "connection add" not in root_run.log()


def test_disconnect_returns_to_the_home_wifi_of_the_site_env(site, root_run, fake_bin):
    # 戻り先は「保存済みの工場網以外のWiFi」から選ぶ(HOME_SSID が最優先)。
    # nmcli device connect は呼ばない(NM が最後に使った工場網を選び直すため)。
    fake_bin("nmcli", 'printf "nmcli %s\\n" "$*" >> "$FAKE_LOG"; '
                      'case "$*" in '
                      f'"-t -f NAME,TYPE connection show") printf "{FACTORY}:802-11-wireless\\n'
                      f'{HOME_WIFI}:802-11-wireless\\n";; '
                      '"-g "*) printf "infrastructure\\nx\\n0\\n0\\n";; '
                      '"device connect"*) exit 1;; esac; exit 0')
    proc = root_run("disconnect-factory-wifi.sh")
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0, out
    log = root_run.log()
    assert f"connection down {FACTORY}" in log
    assert f"connection up {HOME_WIFI}" in log
    assert f"connection up {FACTORY}" not in log
    assert "device connect" not in log
    assert "UFI_103134" not in out + log
    assert OLD_SSID not in out + log


def test_disconnect_does_not_stop_when_home_ssid_is_empty(site, root_run):
    # HOME_SSID が空でも工場網は切る(保存済みの別WiFiを探す)。止まって何もしないのが旧不具合。
    (site.repo / "site.env").write_text(_site_env_text(home=""), encoding="utf-8")
    proc = root_run("disconnect-factory-wifi.sh")
    out = proc.stdout + proc.stderr
    assert "未設定のため、保存済みのWi-Fiから探します" in out
    assert f"connection down {FACTORY}" in root_run.log()
    assert f"connection up {FACTORY}" not in root_run.log()


def test_mode_prod_uses_the_site_env_names(site, root_run):
    proc = root_run("mode-prod.sh")
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0, out
    log = root_run.log()
    assert f"connection up {FACTORY} ifname wlan0" in log
    assert f"connection down {HOME_WIFI}" in log
    assert FACTORY in out
    assert "10.166.5.93:1521" in out   # site.env の ORACLE_HOST(サンプル値)
    assert OLD_SSID not in out + log
    assert "UFI_103134" not in out + log


def test_factory_subnets_helper_stops_when_nothing_is_known():
    r = run_bash('source scripts/lib/site-names.sh; unset FACTORY_SUBNETS ORACLE_HOST FACTORY_DNS '
                 'SNTP_SERVERS; site_names_factory_subnets', env=dict(os.environ), check=False)
    assert r.returncode != 0
    assert r.stdout.strip() == ""


def test_real_find_repo_finds_this_repository_from_inside_and_honours_the_override(tmp_path):
    r = run_bash('source desktop/presence-tools/_find-repo.sh; presence_repo_dir',
                 env=dict(os.environ), check=False)
    assert r.returncode == 0
    assert r.stdout.strip() == str(REPO_ROOT)
    shutil.copy(TOOLS / "_find-repo.sh", tmp_path / "_find-repo.sh")
    env = {**os.environ, "SUDO_USER": "nobody-xyz", "USER": "nobody-xyz"}
    r = run_bash(f'source "{tmp_path}/_find-repo.sh"; presence_repo_dir', env=env, check=False)
    assert r.returncode != 0
    assert "見つかりません" in r.stderr
    env["PRESENCE_REPO_DIR"] = str(REPO_ROOT)
    r = run_bash(f'source "{tmp_path}/_find-repo.sh"; presence_repo_dir', env=env, check=False)
    assert r.returncode == 0
    assert r.stdout.strip() == str(REPO_ROOT)
