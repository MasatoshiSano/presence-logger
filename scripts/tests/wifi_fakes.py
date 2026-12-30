"""Wi-Fi の役割判定(scripts/lib/wifi-role.sh)を検証するための疑似 /sys/class/net。

実機の sysfs と同じ形(device/driver は _drivers/<名前> へのシンボリックリンク、
無線なら phy80211/ がある)を tmp に作り、SYSFS_NET で lib に読ませる。
"""
import os
from pathlib import Path

# (ドライバ, 無線か, MAC)。ドライバが None なら device/driver を作らない。
Iface = tuple[str | None, bool, str]

BUILTIN_MAC = "2c:cf:67:b5:b2:80"
DONGLE_MAC = "38:97:a4:a4:58:76"

# 通常の並び: wlan0=内蔵(brcmfmac)、wlan1=USBドングル。
NORMAL: dict[str, Iface] = {
    "wlan0": ("brcmfmac", True, BUILTIN_MAC),
    "wlan1": ("rtl8821au", True, DONGLE_MAC),
    "eth0": ("macb", False, "d8:3a:dd:00:00:01"),
    "lo": (None, False, "00:00:00:00:00:00"),
}

# 2026-10-19 の実機と同じ並び: 名前が入れ替わり、wlan0=ドングル、wlan1=内蔵。
SWAPPED: dict[str, Iface] = {
    "wlan0": ("rtl8821au", True, DONGLE_MAC),
    "wlan1": ("brcmfmac", True, BUILTIN_MAC),
    "eth0": ("macb", False, "d8:3a:dd:00:00:01"),
    "lo": (None, False, "00:00:00:00:00:00"),
}


def make_fake_net(root: Path, ifaces: dict[str, Iface]) -> Path:
    """疑似 /sys/class/net を root に作って返す。"""
    root.mkdir(parents=True, exist_ok=True)
    for name, (driver, wireless, mac) in ifaces.items():
        d = root / name
        d.mkdir()
        (d / "address").write_text(mac + "\n", encoding="utf-8")
        if wireless:
            (d / "phy80211").mkdir()
        if driver:
            target = root / "_drivers" / driver
            target.mkdir(parents=True, exist_ok=True)
            (d / "device").mkdir()
            (d / "device" / "driver").symlink_to(target)
    return root


def clean_env(net: Path | None = None) -> dict[str, str]:
    """開発者の環境変数がテストへ漏れないようにした環境。net があれば SYSFS_NET に向ける。"""
    env = dict(os.environ)
    for k in ("FACTORY_IF", "AP_IF", "IFNAME", "WIFI_ROLE_NMCLI", "WIFI_ROLE_BUILTIN_DRIVER"):
        env.pop(k, None)
    if net is not None:
        env["SYSFS_NET"] = str(net)
    return env
