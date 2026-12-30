"""AP_IF=auto(内蔵以外の無線を自動で選ぶ)を、ウィザード・事前点検・サブネット検査が解釈できることを確認する。

wlan0/wlan1 は再起動で入れ替わる。site.env.example の既定を auto にしても、これらが
「wlan1 固定」で動いて自分のAPを他人の経路と取り違えたり、存在しない名前を点検したりしないこと。
実機の sysfs / ip には触らない(疑似 sysfs と偽の ip を使う)。
"""
import pytest

from scripts.tests.shellhelp import REPO_ROOT, run_bash
from scripts.tests.test_ap_subnet import HEALTHY_ADDR, HEALTHY_ROUTE, _fake_ip
from scripts.tests.wifi_fakes import DONGLE_MAC, NORMAL, SWAPPED, clean_env, make_fake_net

SOURCE_WIZ = "source scripts/setup-hub-wizard.sh"
SOURCE_PRE = "source scripts/preflight-new-hub.sh"


@pytest.fixture
def normal(tmp_path):
    return make_fake_net(tmp_path / "sysfs-normal", NORMAL)


@pytest.fixture
def swapped(tmp_path):
    return make_fake_net(tmp_path / "sysfs-swapped", SWAPPED)


@pytest.mark.parametrize(("net", "want"), [("normal", "wlan1"), ("swapped", "wlan0")])
def test_ap_resolve_if_auto_follows_the_driver(request, net, want):
    env = clean_env(request.getfixturevalue(net))
    r = run_bash('source scripts/lib/ap-subnet.sh; ap_resolve_if auto', env=env)
    assert r.stdout.strip() == want


def test_ap_resolve_if_keeps_an_explicit_name_and_reads_ap_if_env(normal):
    env = clean_env(normal)
    lib = "source scripts/lib/ap-subnet.sh;"
    assert run_bash(f"{lib} ap_resolve_if wlanX", env=env).stdout.strip() == "wlanX"
    env["AP_IF"] = "wlan7"
    assert run_bash(f"{lib} ap_resolve_if", env=env).stdout.strip() == "wlan7"


def test_ap_resolve_if_is_empty_without_a_dongle(tmp_path):
    net = make_fake_net(tmp_path / "sysfs", {"wlan0": ("brcmfmac", True, "2c:cf:67:b5:b2:80")})
    r = run_bash("source scripts/lib/ap-subnet.sh; ap_resolve_if auto", env=clean_env(net))
    assert (r.returncode, r.stdout.strip()) == (0, "")


def test_wizard_auto_excludes_its_own_ap_route(tmp_path, normal):
    # 自分の AP(10.42.0.0/24 が wlan1=ドングル)は重なりとみなさない。
    env = clean_env(normal)
    env.update(AP_SUBNET_IP_CMD=str(_fake_ip(tmp_path, HEALTHY_ROUTE, HEALTHY_ADDR)), AP_IF="auto")
    r = run_bash(f"{SOURCE_WIZ}; wizard_resolve_ap_gw_ip; echo rc=$?", env=env, check=False)
    assert "重なっています" not in r.stdout
    assert "rc=0" in r.stdout


def test_wizard_auto_flags_the_route_when_names_are_swapped(tmp_path, swapped):
    # 名前が入れ替わると 10.42.0.0/24 が載っている wlan1 は内蔵(ドングルは wlan0)。
    # ドングルの経路ではないので重なりとして見つける。
    env = clean_env(swapped)
    env.update(AP_SUBNET_IP_CMD=str(_fake_ip(tmp_path, HEALTHY_ROUTE, HEALTHY_ADDR)), AP_IF="auto")
    r = run_bash(f"{SOURCE_WIZ}; wizard_resolve_ap_gw_ip </dev/null", env=env, check=False)
    assert "重なっています" in r.stdout


@pytest.mark.parametrize(("net", "want"), [("normal", "wlan1"), ("swapped", "wlan0")])
def test_preflight_resolves_auto_with_the_repo_lib(request, net, want):
    env = clean_env(request.getfixturevalue(net))
    r = run_bash(f'{SOURCE_PRE}; preflight_resolve_ap_if auto "{REPO_ROOT}"', env=env)
    assert r.stdout.strip() == want


def test_preflight_keeps_an_explicit_name_and_never_invents_wlan1(tmp_path):
    env = clean_env(make_fake_net(tmp_path / "s", {"wlan0": ("brcmfmac", True, DONGLE_MAC)}))
    explicit = run_bash(f'{SOURCE_PRE}; preflight_resolve_ap_if wlan9 ""', env=env)
    assert explicit.stdout.strip() == "wlan9"
    auto = run_bash(f'{SOURCE_PRE}; preflight_resolve_ap_if auto "{REPO_ROOT}"', env=env)
    assert auto.stdout.strip() == ""


def test_preflight_verdicts_do_not_name_wlan1_when_ap_if_is_unresolved():
    r = run_bash(f'{SOURCE_PRE}; preflight_wlan1_verdict "" ""; preflight_nm_verdict "" "Home" ""',
                 env=clean_env())
    assert "wlan1" not in r.stdout
    assert "内蔵以外の無線" in r.stdout


def test_site_env_example_uses_auto():
    body = (REPO_ROOT / "site.env.example").read_text(encoding="utf-8")
    assert "\nAP_IF=auto\n" in body
