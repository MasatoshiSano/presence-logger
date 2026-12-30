"""対話ウィザード (setup-hub-wizard.sh) の検証。

ホスト名・固定IP・AP名の衝突は「動いているように見えて壊れる」。ウィザードが
親の origin.env と突き合わせて拒否することが、共存の防波堤になる。
"""
import os
import textwrap
from pathlib import Path

from scripts.tests.shellhelp import run_bash
from scripts.tests.test_ap_subnet import (
    HEALTHY_ADDR,
    HEALTHY_ROUTE,
    INCIDENT_ADDR,
    INCIDENT_ROUTE,
    _fake_ip,
)

SOURCE = "source scripts/setup-hub-wizard.sh"
SITE = "source scripts/lib/site-env.sh"


def _env(extra=None):
    env = dict(os.environ)
    if extra:
        env.update(extra)
    return env


TEMPLATE = textwrap.dedent("""\
    HUB_HOSTNAME=
    HUB_MODE=1
    FACTORY_SSID=HIME-H-REAP
    FACTORY_IP=172.22.13.18/24
    FACTORY_GW=172.22.13.1
    FACTORY_DNS=10.166.1.70,10.166.1.17
    FACTORY_SUBNETS="10.166.5.0/24"
    SNTP_SERVERS="133.141.247.101"
    ORACLE_CLIENT_MODE=jdbc
    ORACLE_AUTH_MODE=basic
    ORACLE_HOST=10.166.5.93
    ORACLE_PORT=1521
    ORACLE_SERVICE=HHC001
    ORACLE_USER=ZHH001
    ORACLE_TABLE=HF1RCM01
    ORACLE_PASSWORD_VAR=ORACLE_PASSWORD_HHC
    PARENT_STA_NO1=996
    PARENT_STA_NO2=995
    PARENT_STA_NO3=994
    AP_IF=wlan1
    AP_SSID=
    AP_GW_IP=10.42.0.1
    AP_BAND=bg
    AP_CHANNEL=6
    HOME_SSID=UFI_103134
    ADMIN_SSID=F660P-sDcS-A
    """)

ORIGIN = textwrap.dedent("""\
    ORIGIN_HOSTNAME=raspberrypi5
    ORIGIN_FACTORY_IP=172.22.13.17/24
    ORIGIN_AP_SSID=presence-hub
    ORIGIN_PARENT_STA_NO1=996
    ORIGIN_PARENT_STA_NO2=995
    ORIGIN_PARENT_STA_NO3=994
    """)

ORIGIN_PACK = textwrap.dedent("""\
    ORIGIN_HOSTNAME=raspberrypi5
    ORIGIN_FACTORY_IP=172.22.13.17/24
    ORIGIN_FACTORY_SSID=HIME-H-REAP
    ORIGIN_FACTORY_GW=172.22.13.1
    ORIGIN_FACTORY_DNS=10.166.1.70,10.166.1.17
    ORIGIN_AP_SSID=presence-hub
    ORIGIN_ORACLE_HOST=10.166.5.93
    ORIGIN_ORACLE_PORT=1521
    ORIGIN_ORACLE_SERVICE=HHC001
    ORIGIN_ORACLE_USER=ZHH001
    ORIGIN_ORACLE_TABLE=HF1RCM01
    ORIGIN_PARENT_STA_NO1=996
    ORIGIN_PARENT_STA_NO2=995
    ORIGIN_PARENT_STA_NO3=994
    """)

# 最初の「準備できたら Enter」。止まるのはここ1回だけ。
_READY = [""]

# PC番号のあと。固定IPは手入力、ゲートウェイ・DNS・工場のWi-Fi名はコピー元の値で Enter、
# 平時のWi-Fi名は手入力（コピー元の値は引き継がない）、保守用は Enter（=平時と同じ）、
# Oracle 5問とAP名は Enter、最後にパスワード2つ。
HOME_WIFI = "mitsumoba"
_AFTER_HOST = [
    "172.22.13.21",
    "", "", "",
    HOME_WIFI, "",
    "", "", "", "", "", "",
    "Abc12345",
    "ora12345",
]


def _kit_workdir(tmp_path: Path) -> Path:
    kit = tmp_path / ".kit"
    kit.mkdir()
    (kit / "origin.env").write_text(ORIGIN_PACK, encoding="utf-8")
    (tmp_path / "site.env.example").write_text(
        Path("site.env.example").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    return tmp_path


def _fake_nmcli(kit: Path, conn="", ssid=""):
    """疑似 nmcli。呼ばれた引数を calls.log に記録し、何も変更しない。"""
    kit.mkdir(exist_ok=True)
    script = kit / "fake-nmcli"
    script.write_text(textwrap.dedent(f"""\
        #!/usr/bin/env bash
        echo "$*" >> "{kit}/nmcli-calls.log"
        case "$*" in
            *GENERAL.CONNECTION*) printf '%s\\n' '{conn}' ;;
            *802-11-wireless.ssid*) printf '%s\\n' '{ssid}' ;;
        esac
        """), encoding="utf-8")
    script.chmod(0o755)
    return script


def _fake_sysfs(tmp: Path) -> Path:
    """内蔵無線 wlan0(brcmfmac)と USB 無線 wlan1(別ドライバ)だけがある疑似 sysfs。"""
    net = tmp / "sysfs-net"
    for ifname, driver in (("wlan0", "brcmfmac"), ("wlan1", "rtl8821cu")):
        (net / ifname / "phy80211").mkdir(parents=True)
        drv = tmp / "drivers" / driver
        drv.mkdir(parents=True, exist_ok=True)
        (net / ifname / "device").mkdir()
        (net / ifname / "device" / "driver").symlink_to(drv)
    return net


def _run_hub_wizard(tmp_path: Path, lines: list[str], route=HEALTHY_ROUTE, addr=HEALTHY_ADDR,
                    conn="", ssid=""):
    # 実機の経路・nmcli・sysfs は読まない。既定は「重なりの無い機体」「いまのWi-Fiは読めない」。
    fake_ip = _fake_ip(tmp_path / ".kit", route, addr)
    nm = _fake_nmcli(tmp_path / ".kit", conn, ssid)
    return run_bash(
        "timeout 20 bash -c 'source scripts/setup-hub-wizard.sh; main'",
        env=_env({"WIZARD_WORKDIR": str(tmp_path), "WIZARD_DRY_RUN": "1",
                  "AP_SUBNET_IP_CMD": str(fake_ip),
                  "WIFI_ROLE_NMCLI": str(nm),
                  "SYSFS_NET": str(_fake_sysfs(tmp_path))}),
        stdin="\n".join(lines) + "\n",
        check=False,
    )


def test_hostname_matching_origin_is_rejected(tmp_path):
    origin = tmp_path / "origin.env"
    origin.write_text(ORIGIN, encoding="utf-8")
    proc = run_bash(
        f'{SITE}; {SOURCE}; wizard_validate_hostname raspberrypi5 "{origin}"',
        env=_env(),
        check=False,
    )
    assert proc.returncode != 0
    assert "raspberrypi5" in proc.stderr


def test_hostname_with_hyphen_is_accepted_when_unique(tmp_path):
    origin = tmp_path / "origin.env"
    origin.write_text(ORIGIN, encoding="utf-8")
    proc = run_bash(
        f'{SITE}; {SOURCE}; wizard_validate_hostname presence-hub-2 "{origin}"',
        env=_env(),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_factory_ip_matching_origin_is_rejected(tmp_path):
    origin = tmp_path / "origin.env"
    origin.write_text(ORIGIN, encoding="utf-8")
    proc = run_bash(
        f'{SITE}; {SOURCE}; wizard_validate_factory_ip 172.22.13.17 "{origin}"',
        env=_env(),
        check=False,
    )
    assert proc.returncode != 0
    assert "172.22.13.17" in proc.stderr


def test_ap_ssid_matching_origin_is_always_allowed(tmp_path):
    # 旧ハブと同じ名前・パスワードにすれば既存の子が付く。名前だけでは拒否しない。
    origin = tmp_path / "origin.env"
    origin.write_text(ORIGIN, encoding="utf-8")
    proc = run_bash(
        f'{SITE}; {SOURCE}; wizard_validate_ap_ssid presence-hub "{origin}"',
        env=_env(),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_empty_ap_ssid_is_rejected(tmp_path):
    origin = tmp_path / "origin.env"
    origin.write_text(ORIGIN, encoding="utf-8")
    proc = run_bash(
        f'{SITE}; {SOURCE}; wizard_validate_ap_ssid "" "{origin}"',
        env=_env(),
        check=False,
    )
    assert proc.returncode != 0


def test_render_same_ap_ssid_alone_writes_only_the_ap_flag(tmp_path):
    tmpl = tmp_path / "site.env.template"
    tmpl.write_text(TEMPLATE, encoding="utf-8")
    origin = tmp_path / "origin.env"
    origin.write_text(ORIGIN, encoding="utf-8")
    out = run_bash(
        f'{SITE}; {SOURCE}; wizard_render_site_env "{tmpl}" "{origin}" '
        f'pc12345 172.22.13.18 presence-hub',
        env=_env(),
    ).stdout
    assert "ORIGIN_ALLOW_SAME_AP=1" in out
    assert "ORIGIN_REPLACE" not in out


def test_render_refuses_same_hostname_unless_confirmed(tmp_path):
    tmpl = tmp_path / "site.env.template"
    tmpl.write_text(TEMPLATE, encoding="utf-8")
    origin = tmp_path / "origin.env"
    origin.write_text(ORIGIN, encoding="utf-8")
    cmd = (f'{SITE}; {SOURCE}; wizard_render_site_env "{tmpl}" "{origin}" '
           'raspberrypi5 172.22.13.18 raspberrypi5-hub')
    refused = run_bash(cmd, env=_env(), check=False)
    assert refused.returncode != 0
    assert "コピー元のラズパイと同じホスト名" in refused.stderr
    assert "親機" not in refused.stderr
    confirmed = run_bash(cmd + " 1", env=_env()).stdout
    assert "ORIGIN_REPLACE=1" in confirmed


def test_render_same_ap_ssid_writes_allow_flag(tmp_path):
    tmpl = tmp_path / "site.env.template"
    tmpl.write_text(TEMPLATE, encoding="utf-8")
    origin = tmp_path / "origin.env"
    origin.write_text(ORIGIN, encoding="utf-8")
    out = run_bash(
        f'{SITE}; {SOURCE}; wizard_render_site_env "{tmpl}" "{origin}" '
        f'presence-hub-2 172.22.13.18 presence-hub 1',
        env=_env(),
    ).stdout
    assert "AP_SSID=presence-hub" in out
    assert "ORIGIN_ALLOW_SAME_AP=1" in out
    assert "ORIGIN_REPLACE=1" in out


def test_short_ap_password_is_rejected():
    proc = run_bash(
        f'{SOURCE}; wizard_validate_ap_psk short',
        env=_env(),
        check=False,
    )
    assert proc.returncode != 0


def test_eight_char_ap_password_is_accepted():
    proc = run_bash(
        f'{SOURCE}; wizard_validate_ap_psk 12345678',
        env=_env(),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_render_inherits_oracle_and_factory_ssid_and_shifts_sta_no(tmp_path):
    tmpl = tmp_path / "site.env.template"
    tmpl.write_text(TEMPLATE, encoding="utf-8")
    origin = tmp_path / "origin.env"
    origin.write_text(ORIGIN, encoding="utf-8")
    out = tmp_path / "site.env"
    proc = run_bash(
        f'{SITE}; {SOURCE}; wizard_render_site_env "{tmpl}" "{origin}" '
        f'presence-hub-2 172.22.13.18/24 sibling-hub > "{out}"',
        env=_env(),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    body = out.read_text(encoding="utf-8")
    assert "HUB_HOSTNAME=presence-hub-2" in body
    assert "HUB_MODE=1" in body
    assert "FACTORY_SSID=HIME-H-REAP" in body
    assert "FACTORY_IP=172.22.13.18/24" in body
    assert "ORACLE_HOST=10.166.5.93" in body
    assert "AP_SSID=sibling-hub" in body
    assert "AP_GW_IP=10.42.0.1" in body
    # 親 996/995/994 から +3。996 をそのまま使うと衝突する
    assert "PARENT_STA_NO1=999" in body
    assert "PARENT_STA_NO2=998" in body
    assert "PARENT_STA_NO3=997" in body


def test_render_uses_wizard_factory_and_oracle_overrides(tmp_path):
    tmpl = tmp_path / "site.env.template"
    tmpl.write_text(TEMPLATE, encoding="utf-8")
    origin = tmp_path / "origin.env"
    origin.write_text(ORIGIN, encoding="utf-8")
    out = run_bash(
        f'{SITE}; {SOURCE}; '
        f'export WIZ_FACTORY_SSID=OTHER-SSID WIZ_FACTORY_GW=10.1.1.1 '
        f'WIZ_FACTORY_DNS=8.8.8.8 WIZ_ORACLE_HOST=10.0.0.9 '
        f'WIZ_ORACLE_PORT=1522 WIZ_ORACLE_SERVICE=OTHER '
        f'WIZ_ORACLE_USER=ZHH002 WIZ_ORACLE_TABLE=HF9; '
        f'wizard_render_site_env "{tmpl}" "{origin}" '
        f'presence-hub-2 172.22.13.18 sibling-hub',
        env=_env(),
    ).stdout
    assert "FACTORY_SSID=OTHER-SSID" in out
    assert "FACTORY_GW=10.1.1.1" in out
    assert "FACTORY_DNS=8.8.8.8" in out
    assert "ORACLE_HOST=10.0.0.9" in out
    assert "ORACLE_PORT=1522" in out
    assert "ORACLE_SERVICE=OTHER" in out
    assert "ORACLE_USER=ZHH002" in out
    assert "ORACLE_TABLE=HF9" in out


def test_factory_ip_matching_origin_is_allowed_when_replacing(tmp_path):
    origin = tmp_path / "origin.env"
    origin.write_text(ORIGIN, encoding="utf-8")
    proc = run_bash(
        f'{SITE}; {SOURCE}; wizard_validate_factory_ip 172.22.13.17 "{origin}" 1',
        env=_env(),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_ask_empty_reply_keeps_default():
    proc = run_bash(
        f'{SOURCE}; printf "\\n" | wizard_ask "工場の SSID" HIME-H-REAP',
        env=_env(),
    )
    assert proc.stdout.strip() == "HIME-H-REAP"


def test_ask_back_word_is_a_token():
    proc = run_bash(
        f'{SOURCE}; printf "戻る\\n" | wizard_ask "工場の SSID" HIME-H-REAP',
        env=_env(),
    )
    assert proc.stdout.strip() == "__WIZ_BACK__"


def test_factory_ip_rejects_out_of_range_octet(tmp_path):
    origin = tmp_path / "origin.env"
    origin.write_text(ORIGIN, encoding="utf-8")
    proc = run_bash(
        f'{SITE}; {SOURCE}; wizard_validate_factory_ip 999.1.1.1 "{origin}"',
        env=_env(),
        check=False,
    )
    assert proc.returncode != 0


def test_prompts_keep_pc_number_factory_ip_and_ap_ssid_separate():
    text = Path("scripts/setup-hub-wizard.sh").read_text(encoding="utf-8")
    assert 'wizard_ask "PC番号（例: PC12345）")' in text       # 既定値なし
    assert 'wizard_ask "工場の固定IP")' in text                # 既定値なし
    assert 'wizard_ask "子Pi用ハブAPの Wi-Fi名"' in text
    # ホスト名そのものを AP 名にすると ① と ⑥ が同じ値に見える
    assert 'wizard_ask "ドングルの AP 名" "${hostname}"' not in text
    assert "wizard_default_ap_ssid" in text
    # コピー元の値を PC番号・固定IPの既定にしない（-2 を付ける旧方式も廃止）
    assert "wizard_sibling_name" not in text
    assert 'wizard_ask "このハブのホスト名"' not in text
    assert 'wizard_ask "このハブの工場固定IP"' not in text


def test_wizard_has_no_first_question_about_running_alongside_the_source():
    text = Path("scripts/setup-hub-wizard.sh").read_text(encoding="utf-8")
    assert "番号で選ぶ" not in text
    assert "同時に動かす" not in text
    assert "mode=" not in text


def test_no_oyaki_wording_in_screen_text():
    """画面・USB の README・手順書に「親機」を出さない（コピー元のラズパイと呼ぶ）。"""
    for path in (
        "scripts/setup-hub-wizard.sh",
        "scripts/lib/site-env.sh",
        "scripts/lib/wizard-prep.sh",
        "scripts/pack-hub-usb.sh",
        "scripts/copy-hub-from-usb.sh",
        "docs/NEW-HUB-SETUP.md",
        "docs/how-it-works/wizards/index.html",
    ):
        assert "親機" not in Path(path).read_text(encoding="utf-8"), path


def test_is_pc_number():
    ok = ["PC12345", "pc12345", "Pc00001"]
    ng = ["PC1234", "PC123456", "tpc12345", "PC12345-2", "raspberrypi5", "", "PCabcde"]
    for v in ok:
        assert run_bash(f'{SOURCE}; wizard_is_pc_number "{v}"', env=_env(), check=False
                        ).returncode == 0, v
    for v in ng:
        assert run_bash(f'{SOURCE}; wizard_is_pc_number "{v}"', env=_env(), check=False
                        ).returncode != 0, v


def test_normalize_hostname_lowercases():
    proc = run_bash(f'{SOURCE}; wizard_normalize_hostname PC12345', env=_env())
    assert proc.stdout.strip() == "pc12345"


def test_default_ap_ssid_is_hostname_dash_hub():
    proc = run_bash(
        f'{SOURCE}; wizard_default_ap_ssid tpc12345',
        env=_env(),
    )
    assert proc.stdout.strip() == "tpc12345-hub"
    proc = run_bash(
        f'{SOURCE}; wizard_default_ap_ssid raspberrypi5-2',
        env=_env(),
    )
    assert proc.stdout.strip() == "raspberrypi5-2-hub"
    proc = run_bash(
        f'{SOURCE}; wizard_default_ap_ssid "" presence-hub',
        env=_env(),
    )
    assert proc.stdout.strip() == "presence-hub"


def test_render_appends_prefix_when_user_omits_it(tmp_path):
    tmpl = tmp_path / "site.env.template"
    tmpl.write_text(TEMPLATE, encoding="utf-8")
    origin = tmp_path / "origin.env"
    origin.write_text(ORIGIN, encoding="utf-8")
    out = run_bash(
        f'{SITE}; {SOURCE}; wizard_render_site_env "{tmpl}" "{origin}" '
        f'presence-hub-2 172.22.13.18 sibling-hub',
        env=_env(),
    ).stdout
    assert "FACTORY_IP=172.22.13.18/24" in out


def test_merge_secrets_sets_typed_keys_and_keeps_factory_psk(tmp_path):
    tmpl = tmp_path / "secrets.env.template"
    tmpl.write_text("WIFI_PSK_HIMEREAP=factory\nWIFI_PSK_HOME=home\n", encoding="utf-8")
    out = tmp_path / "secrets.env"
    run_bash(
        f'{SOURCE}; wizard_merge_secrets "{tmpl}" "{out}" ORACLE_PASSWORD_HHC '
        f'oracle-pass ap-secret9',
        env=_env(),
    )
    body = out.read_text(encoding="utf-8")
    assert "ORACLE_PASSWORD_HHC=oracle-pass" in body
    assert "WIFI_AP_PSK=ap-secret9" in body
    assert "WIFI_PSK_HIMEREAP=factory" in body
    assert "WIFI_PSK_HOME=home" in body


def test_write_ap_join_env_from_wizard_helpers(tmp_path):
    dest = tmp_path / ".kit" / "ap-join.env"
    dest.parent.mkdir()
    run_bash(
        f'{SITE}; {SOURCE}; write_ap_join_env "{dest}" sibling-hub ap-secret9',
        env=_env(),
    )
    body = dest.read_text(encoding="utf-8")
    assert "AP_SSID=sibling-hub" in body
    assert "WIFI_AP_PSK=ap-secret9" in body


def test_ask_zero_is_a_back_token():
    proc = run_bash(
        f'{SOURCE}; printf "0\\n" | wizard_ask "工場の SSID" HIME-H-REAP',
        env=_env(),
    )
    assert proc.stdout.strip() == "__WIZ_BACK__"


def test_ask_double_angle_is_a_back_token():
    proc = run_bash(
        f'{SOURCE}; printf "<<\\n" | wizard_ask "工場の SSID" HIME-H-REAP',
        env=_env(),
    )
    assert proc.stdout.strip() == "__WIZ_BACK__"


def test_hub_wizard_back_from_factory_ip_reasks_pc_number(tmp_path):
    work = _kit_workdir(tmp_path)
    proc = _run_hub_wizard(
        work,
        _READY + ["PC11111", "0", "PC99999"] + _AFTER_HOST + ["y"],
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert proc.stdout.count("----- ① PC番号（このハブの名前） -----") >= 2
    confirm = proc.stdout.split("----- 確認 -----")[-1]
    assert "① PC番号（ホスト名）         : pc99999" in confirm
    assert "pc11111" not in confirm
    assert "DRY-RUN" in proc.stdout
    assert not (work / "site.env").exists()


def test_hub_wizard_confirm_jump_rewrites_factory_ip(tmp_path):
    work = _kit_workdir(tmp_path)
    proc = _run_hub_wizard(
        work,
        _READY + ["PC12345"] + _AFTER_HOST + ["2", "172.22.13.22"] + _AFTER_HOST[1:] + ["y"],
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    confirm = proc.stdout.split("----- 確認 -----")[-1]
    assert "172.22.13.22" in confirm
    assert "172.22.13.21" not in confirm
    assert "pc12345" in confirm
    assert "DRY-RUN" in proc.stdout


def test_hub_wizard_confirm_jump_numbers_map_to_the_right_questions(tmp_path):
    """確認画面の ①〜⑨ と、やり直しの飛び先が合っていること（質問の並び替えの回帰）。"""
    expect = {
        "1": "(質問 1/15)",
        "2": "(質問 2/15)",
        "3": "(質問 3/15)",
        "4": "(質問 5/15)",
        "5": "(質問 6/15)",
        "6": "(質問 7/15)",
        "7": "(質問 8/15)",
        "8": "(質問 13/15)",
        "9": "(質問 14/15)",
    }
    for num, heading in expect.items():
        (tmp_path / f"n{num}").mkdir()
        work = _kit_workdir(tmp_path / f"n{num}")
        proc = _run_hub_wizard(
            work,
            _READY + ["PC12345"] + _AFTER_HOST + [num, "0", "n"],
        )
        tail = proc.stdout.split("----- 確認 -----")[-1]
        assert heading in tail, (num, tail)
        # 飛んだ先の1つ前の質問の見出しは、確認のあとには出ない
        assert tail.count("(質問 ") >= 1


# ---------------------------------------------------------------------------
# 最初の質問の廃止と、「準備するもの」案内
# ---------------------------------------------------------------------------
def _headings(stdout):
    import re
    return [(int(n), int(t), label) for n, t, label in
            re.findall(r"^\(質問 (\d+)/(\d+)\) (.+)$", stdout, flags=re.M)]


def test_hub_wizard_starts_with_guide_then_the_pc_number_question(tmp_path):
    work = _kit_workdir(tmp_path)
    proc = _run_hub_wizard(work, _READY + ["PC12345"] + _AFTER_HOST + ["y"])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    out = proc.stdout
    assert out.index("【始める前に: 準備するもの】") < out.index("----- ① PC番号")
    # 「番号で選ぶ」「同時に動かす」の最初の質問は無い
    assert "同時に動かす" not in out
    assert "コピー元と同じホスト名・工場IP・AP名でもよい" not in out
    first = _headings(out)[0]
    assert first[:2] == (1, 15)
    assert first[2] == "PC番号"


def test_prep_guide_matches_the_questions_asked(tmp_path):
    """案内の項目一覧（名前・順番・総数）と、実際の質問の見出しが同じ定義から出ていること。"""
    import re
    work = _kit_workdir(tmp_path)
    proc = _run_hub_wizard(work, _READY + ["PC12345"] + _AFTER_HOST + ["y"])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    guide = proc.stdout.split("----- ① PC番号")[0]
    total = int(re.search(r"これから (\d+) 個の質問", guide).group(1))
    listed = re.findall(r"^\s*(\d+)\. \[[^\]]+\] (.+)$", guide, flags=re.M)
    asked = _headings(proc.stdout)
    assert total == len(listed) == len(asked) == 15
    assert [(int(n), label) for n, label in listed] == [(n, label) for n, _, label in asked]
    assert all(t == total for _, t, _ in asked)


def test_prep_guide_marks_enter_only_and_must_items():
    proc = run_bash(f'{SOURCE}; wizard_prep_guide', env=_env())
    out = proc.stdout
    must = [line for line in out.splitlines() if "[自分で入れる]" in line and ". [" in line]
    enter = [line for line in out.splitlines() if "[Enter でよい]" in line and ". [" in line]
    assert [x.split("] ")[1] for x in must] == [
        "PC番号", "工場の固定IP", "平時のWi-Fi名（工場網を切ったとき戻るWi-Fi）",
        "子Pi用APのパスワード", "Oracle のパスワード"]
    assert len(enter) == 10
    assert "いま使っているWi-Fiの名前で分かる" in out
    assert "PCに貼ってある番号" in out
    assert "情報システム部から受け取った資料" in out
    assert "USB には入っていません" in out
    assert "旧ハブと同じ名前とパスワードにすると、旧ハブでクローン済みの子が自動で付きます" in out
    assert "画面には出ません" in out
    assert "0 を入れると、1つ前の質問に戻れます" in out
    assert "途中でやめても安全です" in out


def test_hub_wizard_only_stops_once_before_the_questions(tmp_path):
    """準備の Enter は1回だけ。ふつうの入力では「止まっていますか」も出ない。"""
    work = _kit_workdir(tmp_path)
    proc = _run_hub_wizard(work, _READY + ["PC12345"] + _AFTER_HOST + ["y"])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "止まっていますか" not in proc.stdout


def test_hub_wizard_pc_number_and_factory_ip_have_no_default(tmp_path):
    """Enter だけではコピー元の値にも -2 にもならない。"""
    work = _kit_workdir(tmp_path)
    answers = _READY + ["", "PC12345", "", "172.22.13.21"] + _AFTER_HOST[1:] + ["y"]
    proc = _run_hub_wizard(work, answers)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "PC番号が空です" in proc.stderr
    assert "固定IPの形式が不正です" in proc.stderr
    confirm = proc.stdout.split("----- 確認 -----")[-1]
    assert "raspberrypi5" not in confirm
    assert "172.22.13.17" not in confirm


def test_hub_wizard_other_items_default_to_the_copy_source(tmp_path):
    work = _kit_workdir(tmp_path)
    proc = _run_hub_wizard(work, _READY + ["PC12345"] + _AFTER_HOST + ["y"])
    confirm = proc.stdout.split("----- 確認 -----")[-1]
    assert "172.22.13.1 / 10.166.1.70,10.166.1.17" in confirm
    assert "HIME-H-REAP" in confirm
    assert "ZHH001@10.166.5.93:1521/HHC001" in confirm
    assert "HF1RCM01" in confirm
    assert "⑧ 子Pi用ハブAPの Wi-Fi名     : pc12345-hub" in confirm


def test_hub_wizard_non_standard_pc_number_asks_but_does_not_refuse(tmp_path):
    work = _kit_workdir(tmp_path)
    # 形が違う → y/N。N なら聞き直し、y なら通る。
    proc = _run_hub_wizard(work, _READY + ["tpc12345", "n", "PC12345"] + _AFTER_HOST + ["y"])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "推奨の形（PC+数字5桁。例: PC12345）と違います: tpc12345" in proc.stdout
    assert "① PC番号（ホスト名）         : pc12345" in proc.stdout
    (tmp_path / "second").mkdir()
    work2 = _kit_workdir(tmp_path / "second")
    proc = _run_hub_wizard(work2, _READY + ["tpc12345", "y"] + _AFTER_HOST + ["y"])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "① PC番号（ホスト名）         : tpc12345" in proc.stdout


def test_hub_wizard_same_hostname_as_source_warns_once(tmp_path):
    work = _kit_workdir(tmp_path)
    # y/N の N → PC番号の聞き直し。y なら先へ進む。
    proc = _run_hub_wizard(
        work, _READY + ["raspberrypi5", "y", "172.22.13.21", "n", "PC12345"]
        + _AFTER_HOST + ["y"])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert proc.stdout.count("コピー元のラズパイと同じです") == 1
    assert "コピー元のラズパイは止まっていますか" not in proc.stderr   # 質問は read -p（端末のみ）
    confirm = proc.stdout.split("----- 確認 -----")[-1]
    assert "pc12345" in confirm
    assert "raspberrypi5" not in confirm


def test_hub_wizard_same_source_value_confirmed_stopped_goes_on(tmp_path):
    work = _kit_workdir(tmp_path)
    proc = _run_hub_wizard(
        work, _READY + ["PC12345", "172.22.13.17", "y"] + _AFTER_HOST[1:] + ["y"])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "入れた 工場の固定IP は、コピー元のラズパイと同じです" in proc.stdout
    confirm = proc.stdout.split("----- 確認 -----")[-1]
    assert "172.22.13.17" in confirm


def test_hub_wizard_same_source_value_back_returns_to_factory_ip(tmp_path):
    work = _kit_workdir(tmp_path)
    proc = _run_hub_wizard(
        work, _READY + ["PC12345", "172.22.13.17", "0", "172.22.13.21"]
        + _AFTER_HOST[1:] + ["y"])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    confirm = proc.stdout.split("----- 確認 -----")[-1]
    assert "172.22.13.21" in confirm
    assert "172.22.13.17" not in confirm


def test_already_configured_when_marker_exists(tmp_path):
    marker = tmp_path / "setup-complete"
    marker.write_text("ok\n", encoding="utf-8")
    proc = run_bash(
        f'{SOURCE}; wizard_already_configured "{marker}"',
        env=_env(),
        check=False,
    )
    assert proc.returncode == 0
    proc2 = run_bash(
        f'{SOURCE}; wizard_already_configured "{tmp_path}/missing"',
        env=_env(),
        check=False,
    )
    assert proc2.returncode != 0


def test_replace_env_key_keeps_other_lines(tmp_path):
    dest = tmp_path / "secrets.env"
    dest.write_text("ORACLE_PASSWORD_HHC=keep\nWIFI_AP_PSK=oldoldold\n", encoding="utf-8")
    run_bash(
        f'{SOURCE}; wizard_replace_env_key "{dest}" WIFI_AP_PSK newpsk99',
        env=_env(),
    )
    body = dest.read_text(encoding="utf-8")
    assert "ORACLE_PASSWORD_HHC=keep" in body
    assert "WIFI_AP_PSK=newpsk99" in body
    assert "oldoldold" not in body


def test_sync_psk_to_etc_reads_kit_file(tmp_path):
    kit = tmp_path / "ap-join.env"
    kit.write_text("AP_SSID=tpc12345-hub\nWIFI_AP_PSK=kitpsk99\n", encoding="utf-8")
    etc = tmp_path / "secrets.env"
    etc.write_text("ORACLE_PASSWORD_HHC=ora\nWIFI_AP_PSK=wrongpsk\n", encoding="utf-8")
    run_bash(
        f'{SOURCE}; wizard_sync_psk_to_etc "{kit}" "{etc}"',
        env=_env(),
    )
    body = etc.read_text(encoding="utf-8")
    assert "ORACLE_PASSWORD_HHC=ora" in body
    assert "WIFI_AP_PSK=kitpsk99" in body
    assert "wrongpsk" not in body


def test_already_configured_p_redoes_ap_psk_without_bootstrap(tmp_path):
    work = tmp_path
    kit = work / ".kit"
    kit.mkdir()
    (kit / "setup-complete").write_text("done\n", encoding="utf-8")
    (kit / "ap-join.env").write_text(
        "AP_SSID=tpc12345-hub\nWIFI_AP_PSK=wrongpsk\n", encoding="utf-8"
    )
    (kit / "secrets.env").write_text(
        "ORACLE_PASSWORD_HHC=ora\nWIFI_AP_PSK=wrongpsk\n", encoding="utf-8"
    )
    proc = run_bash(
        "timeout 20 bash -c 'source scripts/setup-hub-wizard.sh; main'",
        env=_env({"WIZARD_WORKDIR": str(work), "WIZARD_DRY_RUN": "1"}),
        stdin="p\nCorrect99\n\n",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "パスワードだけ" in proc.stdout or "パスワードを打ち間違えて" in proc.stdout
    join = (kit / "ap-join.env").read_text(encoding="utf-8")
    assert "WIFI_AP_PSK=Correct99" in join
    assert "AP_SSID=tpc12345-hub" in join
    secrets = (kit / "secrets.env").read_text(encoding="utf-8")
    assert "WIFI_AP_PSK=Correct99" in secrets
    assert "ORACLE_PASSWORD_HHC=ora" in secrets
    assert "DRY-RUN" in proc.stdout
    marker = tmp_path / "setup-complete"
    marker.write_text("ok\n", encoding="utf-8")
    proc = run_bash(
        f'{SOURCE}; wizard_already_configured "{marker}"',
        env=_env(),
        check=False,
    )
    assert proc.returncode == 0
    proc2 = run_bash(
        f'{SOURCE}; wizard_already_configured "{tmp_path}/missing"',
        env=_env(),
        check=False,
    )
    assert proc2.returncode != 0


# ---------------------------------------------------------------------------
# AP のアドレスが自機の別経路と重なるときだけ、AP_GW_IP の候補を聞く(設計 §2.3)
# ---------------------------------------------------------------------------
_FULL_ANSWERS = _READY + ["PC12345"] + _AFTER_HOST


def test_wizard_asks_for_ap_gw_ip_only_when_the_range_overlaps(tmp_path):
    work = _kit_workdir(tmp_path)
    proc = _run_hub_wizard(work, _FULL_ANSWERS + ["", "y"],
                           route=INCIDENT_ROUTE, addr=INCIDENT_ADDR)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "10.42.1.1" in proc.stdout
    assert "を使いますか" in proc.stdout
    confirm = proc.stdout.split("----- 確認 -----")[-1]
    assert "10.42.1.1" in confirm                 # 承諾した値が確認画面に出る


def test_wizard_does_not_ask_when_nothing_overlaps(tmp_path):
    work = _kit_workdir(tmp_path)
    proc = _run_hub_wizard(work, _FULL_ANSWERS + ["y"])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "を使いますか" not in proc.stdout       # 既存の質問順は変わらない
    assert "10.42.1.1" not in proc.stdout


def test_wizard_declining_the_candidate_stops_instead_of_writing_an_overlapping_ap(tmp_path):
    work = _kit_workdir(tmp_path)
    proc = _run_hub_wizard(work, _FULL_ANSWERS + ["n"],
                           route=INCIDENT_ROUTE, addr=INCIDENT_ADDR)
    assert proc.returncode != 0
    assert "を使いますか" in proc.stdout           # 候補を聞いたうえでの中止
    assert "----- 確認 -----" not in proc.stdout  # 確認画面へ進んでいない


def test_render_writes_the_accepted_ap_gw_ip_and_inherits_otherwise(tmp_path):
    tmpl = tmp_path / "site.env.template"
    tmpl.write_text(TEMPLATE, encoding="utf-8")
    origin = tmp_path / "origin.env"
    origin.write_text(ORIGIN, encoding="utf-8")
    cmd = (f'{SITE}; {SOURCE}; wizard_render_site_env "{tmpl}" "{origin}" '
           'presence-hub-2 172.22.13.18 presence-hub-2-hub')
    accepted = run_bash(cmd, env=_env({"WIZ_AP_GW_IP": "10.42.1.1"})).stdout
    assert "AP_GW_IP=10.42.1.1" in accepted.splitlines()
    inherited = run_bash(cmd, env=_env()).stdout
    assert "AP_GW_IP=10.42.0.1" in inherited.splitlines()


# ---------------------------------------------------------------------------
# 平時のWi-Fi(HOME_SSID)と保守用Wi-Fi(ADMIN_SSID)の質問
# ---------------------------------------------------------------------------
# 質問 6(平時)・7(保守用)の前まで: 固定IP, ゲートウェイ, DNS, 工場のWi-Fi名。
_TO_HOME = ["172.22.13.21", "", "", ""]
# 保守用のあと: Oracle 5問 + AP名は Enter、パスワード2つ。
_FROM_ORACLE = ["", "", "", "", "", "", "Abc12345", "ora12345"]


def _wizard_with(tmp_path, middle, tail=("y",), **kw):
    work = _kit_workdir(tmp_path)
    answers = _READY + ["PC12345"] + _TO_HOME + middle + _FROM_ORACLE + list(tail)
    return _run_hub_wizard(work, answers, **kw), work


def _confirm(proc):
    return proc.stdout.split("----- 確認 -----")[-1]


def test_home_and_admin_questions_sit_after_the_factory_wifi_and_before_oracle(tmp_path):
    proc, _ = _wizard_with(tmp_path, [HOME_WIFI, ""])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    labels = [label for _, _, label in _headings(proc.stdout)]
    i = labels.index("工場のWi-Fi名")
    assert labels[i + 1].startswith("平時のWi-Fi名")
    assert labels[i + 2].startswith("保守用のWi-Fi名")
    assert labels[i + 3] == "Oracle のホスト"


def test_home_ssid_is_never_inherited_from_the_copy_source_and_admin_defaults_to_home(tmp_path):
    proc, _ = _wizard_with(tmp_path, [HOME_WIFI, ""])
    confirm = _confirm(proc)
    assert f"⑤ 平時のWi-Fi名              : {HOME_WIFI}" in confirm
    assert f"⑥ 保守用のWi-Fi名            : {HOME_WIFI}" in confirm
    # 雛形・コピー元の値は出ない
    assert "UFI_103134" not in proc.stdout
    assert "F660P" not in proc.stdout


def test_admin_ssid_can_differ_from_home(tmp_path):
    proc, _ = _wizard_with(tmp_path, [HOME_WIFI, "MasaのiPhone"])
    confirm = _confirm(proc)
    assert f"⑤ 平時のWi-Fi名              : {HOME_WIFI}" in confirm
    assert "⑥ 保守用のWi-Fi名            : MasaのiPhone" in confirm


def test_home_default_is_the_current_builtin_wifi_ssid(tmp_path):
    proc, work = _wizard_with(tmp_path, ["", ""], conn="mitsumoba-profile", ssid="mitsumoba")
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "いま、この機械がつながっているWi-Fiの名前を [] に出しています" in proc.stdout
    confirm = _confirm(proc)
    assert "⑤ 平時のWi-Fi名              : mitsumoba" in confirm
    assert "⑥ 保守用のWi-Fi名            : mitsumoba" in confirm
    # nmcli は内蔵無線(wlan0)の現在の接続を「読む」だけ。変更系は呼ばない。
    calls = (work / ".kit" / "nmcli-calls.log").read_text(encoding="utf-8").splitlines()
    assert "-g GENERAL.CONNECTION device show wlan0" in calls
    assert "-g 802-11-wireless.ssid connection show mitsumoba-profile" in calls
    changing = {"up", "down", "modify", "add", "delete", "connect"}
    assert not any(changing & set(c.split()) for c in calls)


def test_home_default_is_empty_when_already_on_the_factory_wifi(tmp_path):
    # いま工場網につながっている(=戻り先として意味がない)なら既定にしない。入力を求める。
    proc, _ = _wizard_with(tmp_path, ["", HOME_WIFI, ""], conn="factory", ssid="HIME-H-REAP")
    assert "戻り先が決まりません" in proc.stderr
    assert f"⑤ 平時のWi-Fi名              : {HOME_WIFI}" in _confirm(proc)


def test_empty_home_asks_again_and_never_falls_back_to_the_copy_source(tmp_path):
    proc, _ = _wizard_with(tmp_path, ["", "", HOME_WIFI, ""])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert proc.stderr.count("戻り先が決まりません") == 2
    assert "UFI_103134" not in _confirm(proc)
    assert f"⑤ 平時のWi-Fi名              : {HOME_WIFI}" in _confirm(proc)


def test_home_can_be_decided_later_with_one_warning_line(tmp_path):
    proc, _ = _wizard_with(tmp_path, ["あとで", "MasaのiPhone"])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert proc.stderr.count("平時のWi-Fiを決めていません") == 1
    confirm = _confirm(proc)
    assert "⑤ 平時のWi-Fi名              : （あとで決める）" in confirm
    assert "⑥ 保守用のWi-Fi名            : MasaのiPhone" in confirm


def test_admin_has_no_default_and_asks_again_when_home_was_left_for_later(tmp_path):
    proc, _ = _wizard_with(tmp_path, ["あとで", "", "MasaのiPhone"])
    assert "保守用のWi-Fi名が空です" in proc.stderr
    assert "⑥ 保守用のWi-Fi名            : MasaのiPhone" in _confirm(proc)


def test_zero_goes_back_oracle_to_admin_to_home_to_factory_wifi(tmp_path):
    work = _kit_workdir(tmp_path)
    # 保守用まで答え → Oracle で 0(保守用へ) → 0(平時へ) → 0(工場のWi-Fi名へ) → 0(DNSへ)
    proc = _run_hub_wizard(
        work,
        _READY + ["PC12345"] + _TO_HOME + [HOME_WIFI, "", "0", "0", "0", "0", "n"],
    )
    labels = [label.split("（")[0] for _, _, label in _headings(proc.stdout)]
    tail = labels[labels.index("工場のWi-Fi名") + 1:]
    assert tail[:7] == ["平時のWi-Fi名", "保守用のWi-Fi名", "Oracle のホスト", "保守用のWi-Fi名",
                        "平時のWi-Fi名", "工場のWi-Fi名", "工場のDNS"]


def test_render_writes_the_wizard_answers_and_does_not_inherit_the_template(tmp_path):
    tmpl = tmp_path / "site.env.template"
    tmpl.write_text(TEMPLATE, encoding="utf-8")
    origin = tmp_path / "origin.env"
    origin.write_text(ORIGIN_PACK, encoding="utf-8")
    run = lambda pre: run_bash(  # noqa: E731
        f'{SITE}; {SOURCE}; {pre} wizard_render_site_env "{tmpl}" "{origin}" '
        f'presence-hub-2 172.22.13.18 presence-hub-2-hub',
        env=_env(), check=False).stdout
    body = run('WIZ_HOME_SSID="Masa iPhone" WIZ_ADMIN_SSID=mitsumoba')
    assert 'HOME_SSID="Masa iPhone"' in body
    assert "ADMIN_SSID=mitsumoba" in body
    assert "UFI_103134" not in body
    assert "F660P" not in body
    # 「あとで決める」は空のまま書く(雛形の値には戻らない)
    later = run('WIZ_HOME_SSID="" WIZ_ADMIN_SSID=mitsumoba')
    assert "\nHOME_SSID=\n" in later
    assert "UFI_103134" not in later


def test_default_home_ssid_reads_only_and_returns_nothing_when_unreadable(tmp_path):
    kit = tmp_path / "k"
    nm = _fake_nmcli(kit, conn="--", ssid="x")
    base = {"WIFI_ROLE_NMCLI": str(nm), "SYSFS_NET": str(_fake_sysfs(tmp_path))}
    # 接続していない("--")
    out = run_bash(f'{SOURCE}; wizard_default_home_ssid HIME-H-REAP', env=_env(base)).stdout
    assert out.strip() == ""
    # 内蔵無線が見つからない
    out = run_bash(f'{SOURCE}; wizard_default_home_ssid HIME-H-REAP',
                   env=_env({**base, "SYSFS_NET": str(tmp_path / "none")})).stdout
    assert out.strip() == ""
    # nmcli が無い
    out = run_bash(f'{SOURCE}; wizard_default_home_ssid HIME-H-REAP',
                   env=_env({**base, "WIFI_ROLE_NMCLI": str(tmp_path / "missing")})).stdout
    assert out.strip() == ""


def test_wizard_shows_one_wifi_notice_line_only_when_phase50_logged_one(tmp_path):
    # フェーズ50 が .kit/preflight.log に注意を残したときだけ、完了画面に1行出す。
    (tmp_path / ".kit").mkdir()
    cmd = f'source scripts/setup-hub-wizard.sh; wizard_wifi_notice "{tmp_path}"'
    assert run_bash(cmd, env=dict(os.environ)).stdout == ""
    (tmp_path / ".kit" / "preflight.log").write_text(
        "=== Wi-Fi の注意(50-ap) ===\nx\n=== /Wi-Fi の注意 ===\n", encoding="utf-8")
    out = run_bash(cmd, env=dict(os.environ)).stdout
    assert out.count("\n") == 1
    assert "Wi-Fi の注意が出ています。ログを確認してください" in out


def test_wizard_without_user_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("USER", raising=False)
    monkeypatch.delenv("LOGNAME", raising=False)
    monkeypatch.delenv("SUDO_USER", raising=False)
    work = _kit_workdir(tmp_path)
    proc = _run_hub_wizard(work, _READY + ["PC12345"] + _AFTER_HOST + ["y"])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert _headings(proc.stdout)[0][2] == "PC番号"
