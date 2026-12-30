"""site.env の HUB_MODE=1 が、デスクトップのツールで読み飛ばされないことを検証する。

不具合(pc25578、2026-11-12): ツール冒頭の `HUB_MODE="${HUB_MODE:-0}"` が site.env を読む前に
0 を入れていた。site_names_load は「環境に値が既にあれば読まない」規則なので、ハブ
(site.env に HUB_MODE=1)でも detector を起動/停止しようとしていた。

実際の docker・nmcli・実機の site.env には触れない。site.env は tmp、docker/nmcli は偽物。
"""
import os
import subprocess

import pytest

from scripts.tests.shellhelp import REPO_ROOT, run_bash

TOOLS = REPO_ROOT / "desktop" / "presence-tools"
SITE_BASE = "FACTORY_SSID=TEST-FACTORY\nHOME_SSID=TEST-HOME\nAP_SSID=presence-hub\n"


def _env(tmp_path, site_text, **extra):
    site = tmp_path / "site.env"
    site.write_text(site_text, encoding="utf-8")
    drop = ("HUB_MODE", "FACTORY_SSID", "HOME_SSID", "AP_SSID")
    env = {k: v for k, v in os.environ.items() if k not in drop}
    env.update(
        PRESENCE_REPO_DIR=str(REPO_ROOT),
        PRESENCE_SITE_ENV=str(site),
        PROFILES_YAML=str(tmp_path / "no-profiles.yaml"),
        SECRETS_ENV=str(tmp_path / "no-secrets.env"),
        **extra,
    )
    return env


@pytest.fixture
def fakes(fake_bin):
    fake_bin("docker", 'printf "docker %s\\n" "$*" >> "$FAKE_LOG"')
    fake_bin("nmcli", 'printf "nmcli %s\\n" "$*" >> "$FAKE_LOG"')
    fake_bin("sudo", 'echo "sudo $*" >> "$FAKE_LOG"; exit 99')
    return fake_bin


def _run_button(script, hook, env):
    """main --dry-run を流し、最初の finish で detector 関数を呼ぶ(ボタンが終わる所と同じ経路)。"""
    snippet = (
        f'source "{TOOLS / script}"; '
        f'finish() {{ {hook}; echo "HUB_MODE=${{HUB_MODE-unset}}"; exit 0; }}; '
        'main --dry-run'
    )
    return run_bash(snippet, env=env, check=False)


BUTTONS = [
    ("connect-factory-wifi.sh", "detector_start", "start"),
    ("disconnect-factory-wifi.sh", "detector_stop", "stop"),
]


@pytest.mark.parametrize(("script", "hook", "verb"), BUTTONS)
def test_site_env_hub_mode_1_does_not_touch_detector(fakes, tmp_path, script, hook, verb):
    r = _run_button(script, hook, _env(tmp_path, SITE_BASE + "HUB_MODE=1\n"))
    assert "HUB_MODE=1" in r.stdout, r.stdout + r.stderr
    assert "ハブ構成のため" in r.stdout
    assert "presence-detector" not in fakes.log.read_text(encoding="utf-8")


@pytest.mark.parametrize(("script", "hook", "verb"), BUTTONS)
def test_env_hub_mode_0_wins_over_site_env(fakes, tmp_path, script, hook, verb):
    r = _run_button(script, hook, _env(tmp_path, SITE_BASE + "HUB_MODE=1\n", HUB_MODE="0"))
    assert "HUB_MODE=0" in r.stdout, r.stdout + r.stderr
    assert f"docker {verb} presence-detector" in fakes.log.read_text(encoding="utf-8")


@pytest.mark.parametrize(("script", "hook", "verb"), BUTTONS)
def test_no_hub_mode_in_site_env_means_camera_hub(fakes, tmp_path, script, hook, verb):
    r = _run_button(script, hook, _env(tmp_path, SITE_BASE))
    assert "HUB_MODE=0" in r.stdout, r.stdout + r.stderr
    assert f"docker {verb} presence-detector" in fakes.log.read_text(encoding="utf-8")


@pytest.mark.parametrize("script", ["connect-factory-wifi.sh", "disconnect-factory-wifi.sh",
                                    "show-recent-records.sh", "watch-records.sh"])
def test_tools_do_not_preset_hub_mode_before_site_env_is_read(script):
    """読み込み前(main の外)に HUB_MODE へ値を入れる行が無いこと。"""
    text = (TOOLS / script).read_text(encoding="utf-8")
    top = text.split("\nmain()")[0]
    assert not any(line.lstrip().startswith("HUB_MODE=") for line in top.splitlines()), script


def _trace_hub_mode(script, env, fake_bin):
    """show-recent-records / watch-records: 最初の iwgetid 時点の HUB_MODE を xtrace から読む。"""
    fake_bin("iwgetid", 'kill -9 $PPID')  # main を iwgetid で止める(以降の docker/ssh へ進ませない)
    fake_bin("docker", 'exit 0')
    env = dict(env, PS4="+HUBPROBE:${HUB_MODE-unset}: ")
    r = subprocess.run(  # noqa: S603 (fixed argv; 偽 bin を PATH に置いた試験)
        ["bash", "-x", str(TOOLS / script)], env=env, capture_output=True,  # noqa: S607
        text=True, timeout=30, cwd=str(REPO_ROOT), check=False)
    probes = [ln for ln in r.stderr.splitlines() if "iwgetid" in ln and "HUBPROBE:" in ln]
    assert probes, r.stderr[-800:]
    return probes[0].split("HUBPROBE:")[1].split(":")[0]


@pytest.mark.parametrize("script", ["show-recent-records.sh", "watch-records.sh"])
def test_viewers_read_hub_mode_from_site_env(fake_bin, tmp_path, script):
    assert _trace_hub_mode(script, _env(tmp_path, SITE_BASE + "HUB_MODE=1\n"), fake_bin) == "1"


@pytest.mark.parametrize("script", ["show-recent-records.sh", "watch-records.sh"])
def test_viewers_env_hub_mode_wins(fake_bin, tmp_path, script):
    env = _env(tmp_path, SITE_BASE + "HUB_MODE=1\n", HUB_MODE="0")
    assert _trace_hub_mode(script, env, fake_bin) == "0"


@pytest.mark.parametrize("script", ["show-recent-records.sh", "watch-records.sh"])
def test_viewers_default_is_0_without_site_env_entry(fake_bin, tmp_path, script):
    assert _trace_hub_mode(script, _env(tmp_path, SITE_BASE), fake_bin) == "0"
