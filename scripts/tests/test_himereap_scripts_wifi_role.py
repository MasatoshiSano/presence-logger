"""HIME-H-REAP 一時接続スクリプト4本が、工場側の無線を名前でなくドライバで決めることを確認する。

実際の接続はしない。内蔵 Wi-Fi が見つからない疑似 sysfs で流し、nmcli に触る前に
止まること、wlan0 固定が残っていないことを見る。
"""
import re
import shutil
import subprocess

import pytest

from scripts.tests.shellhelp import REPO_ROOT
from scripts.tests.wifi_fakes import DONGLE_MAC, clean_env, make_fake_net

SCRIPTS = [
    "live_himereap_run.sh",
    "check_himereap_recent.sh",
    "cleanup_himereap_rows.sh",
    "verify_himereap_oracle.sh",
]


@pytest.mark.parametrize("name", SCRIPTS)
def test_no_hardcoded_wlan0_remains(name):
    body = (REPO_ROOT / "scripts" / name).read_text(encoding="utf-8")
    code = [ln for ln in body.splitlines() if not ln.lstrip().startswith("#")]
    assert not [ln for ln in code if re.search(r"\bwlan0\b", ln)]
    assert 'ifname "$FACTORY_IF"' in body
    assert 'iwgetid -r "$FACTORY_IF"' in body


@pytest.mark.skipif(shutil.which("unshare") is None, reason="unshare が無い")
@pytest.mark.parametrize("name", SCRIPTS)
def test_stops_without_touching_nmcli_when_no_builtin_wifi(tmp_path, name):
    # ドングルだけ(内蔵なし): 以前は wlan0 へ落ちて MAC 未許可のまま繋ぎに行っていた。
    net = make_fake_net(tmp_path / "sysfs", {"wlan0": ("rtl8821au", True, DONGLE_MAC)})
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    trap = fakebin / "nmcli"
    trap.write_text(f'#!/bin/sh\necho "$@" >> {tmp_path}/nmcli.log\nexit 0\n', encoding="utf-8")
    trap.chmod(0o755)
    env = clean_env(net)
    # 拠点名は site.env 由来で必須になった。ここでは無線の判定だけを見たいので環境変数で渡す。
    env.update(PROFILE_NAME="TEST-FACTORY", HOME_PROFILE="TEST-HOME")
    env["PATH"] = f"{fakebin}:{env['PATH']}"
    proc = subprocess.run(  # noqa: S603
        ["unshare", "-r", "bash", str(REPO_ROOT / "scripts" / name)],  # noqa: S607  (root 検査を通すための名前空間)
        cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode == 1
    assert "内蔵 Wi-Fi" in proc.stderr
    assert "rtl8821au" in proc.stderr
    assert not (tmp_path / "nmcli.log").exists()
