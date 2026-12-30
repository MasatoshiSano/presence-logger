import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))


@pytest.fixture(autouse=True)
def _never_touch_the_real_fleet_ui_server(monkeypatch):
    """70-desktop.sh / fleet-monitor.sh は、8090 の古いサーバーを入れ替える。
    どのテストも、実機で動いているサーバーに触れないよう、待ち受けの無いポートへ向ける。"""
    monkeypatch.setenv("FLEET_UI_PORT", "1")


@pytest.fixture
def fake_bin(tmp_path, monkeypatch):
    """PATH の先頭に偽コマンドを置くためのフィクスチャ。

    ssh / rsync / curl を本物に触らせずにスクリプトの分岐を検証する。
    使い方: fake_bin("rsync", 'printf "%s\\n" "$@" >> "$FAKE_LOG"')
    実行記録は fake_bin.log (Path) に追記される。
    """
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls.log"
    log.touch()

    def _install(name: str, body: str) -> Path:
        p = bindir / name
        p.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
        p.chmod(0o755)
        return p

    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_LOG", str(log))
    _install.log = log
    _install.bindir = bindir
    return _install
