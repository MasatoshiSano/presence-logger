import subprocess
from pathlib import Path


def test_auto_mode_unit_installs_without_enabling_or_starting(tmp_path, fake_bin):
    root = Path(__file__).parents[2]
    units = tmp_path / "units"
    units.mkdir()
    fake_bin("systemctl", 'printf "%s\\n" "$@" >> "$FAKE_LOG"')
    script = root / "desktop/presence-tools/factory-auto-mode.sh"
    subprocess.run(  # noqa: S603
        [
            "/bin/bash",
            "-c",
            'source "$1"; install_mode_unit "$2" "$3"',
            "_",
            str(script),
            str(root),
            str(units),
        ],
        check=True,
    )
    unit = units / "presence-factory-autoconnect.service"
    assert unit.is_file()
    text = unit.read_text()
    assert "--boot" in text
    assert "Restart=on-failure" in text
    assert "After=NetworkManager.service docker.service\n" in text
    assert fake_bin.log.read_text().splitlines() == ["daemon-reload"]
    assert f'WorkingDirectory="{root}"' in (units / (unit.name + ".d") / "project.conf").read_text()
