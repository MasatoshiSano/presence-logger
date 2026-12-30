"""init-sd-card.sh(SD の初期化)の検証。

実機の SD・ディスク・/dev/sd*・nmcli には触れない。lsblk / findmnt / dd / mount / umount /
nmcli / id は fake_bin の偽物で、dd は受け取った中身を捨てずに記録するだけ(何も書かない)。
"""
import hashlib
import lzma
import os
import re
import subprocess
from pathlib import Path

import pytest

from scripts.tests.shellhelp import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts" / "init-sd-card.sh"

GB = 1_000_000_000
# NAME TYPE TRAN RM SIZE MODEL SERIAL
DISKS = [
    ("mmcblk0", "disk", "", "0", 64 * GB, "BootCard", ""),                 # この機械の起動ディスク
    ("sda", "disk", "usb", "1", 32 * GB, "ImageUsbStick", "USB-IMG-1"),    # os-image の USB
    ("sdb", "disk", "usb", "1", 63_864_569_856, "SD Reader", "121220160204"),  # 書き込み先の SD
    ("sdc", "disk", "usb", "1", 4 * GB, "TinyCard", "SMALL-1"),            # 容量不足
    ("sdd", "disk", "usb", "0", 1000 * GB, "BigHdd", "HDD-1"),             # 取り外し不可
    ("sde", "disk", "sata", "1", 64 * GB, "NotUsb", "SATA-1"),             # USB ではない
]
PW = "Dummy-Passw0rd-7261"
WIFI_PSK = "dummy-wifi-psk-5513"
SAVED_PSK = "saved-psk-for-test-8842"
IMG_BYTES = b"FAKE-RASPIOS-IMAGE-CONTENT" * 1000


def _lsblk_lines(disks):
    return "\n".join(
        f'NAME="{n}" TYPE="{t}" TRAN="{tr}" RM="{rm}" SIZE="{sz}" MODEL="{m}" SERIAL="{s}"'
        for n, t, tr, rm, sz, m, s in disks) + "\n"


class Env:
    """偽のコマンド群と、疑似の os-image フォルダ。"""

    def __init__(self, tmp_path, fake_bin, *, disks=DISKS, user_data=True, root=True,
                 key=True, saved=True):
        self.tmp = tmp_path
        self.fake_bin = fake_bin
        self.log = fake_bin.log
        self.img_dir = tmp_path / "os-image"
        self.img_dir.mkdir()
        self.img = self.img_dir / "raspios.img.xz"
        self.img.write_bytes(lzma.compress(IMG_BYTES))
        self.sha = self.img_dir / "raspios.img.xz.sha256"
        digest = hashlib.sha256(self.img.read_bytes()).hexdigest()
        self.sha.write_text(f"{digest}  raspios.img.xz\n")
        self.boot_fixture = tmp_path / "bootfixture"
        self.boot_fixture.mkdir()
        if user_data:
            (self.boot_fixture / "user-data").write_text("#cloud-config\n# default\n")
        (self.boot_fixture / "cmdline.txt").write_text("console=tty1\n")
        self.capture = tmp_path / "bootcapture"
        self.capture.mkdir()
        self.dd_out = tmp_path / "dd.out"
        self.lsblk_list = tmp_path / "lsblk.list"
        self.lsblk_list.write_text(_lsblk_lines(disks))
        self.pubkey = tmp_path / "id_ed25519.pub"
        if key:
            self.pubkey.write_text("ssh-ed25519 AAAATESTKEY test@example.invalid\n")
        self._install(root=root, saved=saved)

    def _install(self, *, root, saved):
        fb = self.fake_bin
        fb("id", f'echo "id $*" >> "$FAKE_LOG"; echo {0 if root else 1000}')
        fb("lsblk", '''echo "lsblk $*" >> "$FAKE_LOG"
case "$*" in
  *-dbP*) f="$LSBLK_LIST"; n=0
          [ -f "$LSBLK_LIST.count" ] && n="$(cat "$LSBLK_LIST.count")"
          echo $((n + 1)) > "$LSBLK_LIST.count"
          [ -f "$LSBLK_LIST.$((n + 1))" ] && f="$LSBLK_LIST.$((n + 1))"
          cat "$f" ;;
  *PKNAME*) case "$*" in *mmcblk0p2*) echo mmcblk0;; *sda1*) echo sda;; esac ;;
  *"-nr -o LABEL"*) case "$*" in
        *sdb) printf '\\nbootfs\\nrootfs\\n';; *) echo;; esac ;;
  *"-lnpo NAME,TYPE"*) d="${@: -1}"; echo "$d disk"; echo "${d}1 part"; echo "${d}2 part" ;;
esac''')
        fb("findmnt", '''echo "findmnt $*" >> "$FAKE_LOG"
case "$*" in
  *"-T /"|*"-T /") echo /dev/mmcblk0p2 ;;
  *) echo "${FAKE_IMG_SOURCE:-/dev/sda1}" ;;
esac''')
        # 書き込み(of=)は中身を記録するだけ。読み直し(if=)は記録した中身を返す
        # (FAKE_DD_CORRUPT で食い違わせる)
        fb("dd", '''echo "dd $*" >> "$FAKE_LOG"
case "$*" in
  *of=*) [ -z "$FAKE_DD_FAIL" ] || { cat > /dev/null; echo "dd: error writing" >&2; exit 1; }
         cat > "$DD_OUT" ;;
  *if=*) n="$(printf '%s\\n' "$@" | sed -n 's/^count=//p')"
         head -c "$n" "$DD_OUT"; [ -z "$FAKE_DD_CORRUPT" ] || printf X ;;
esac''')
        fb("mount", 'echo "mount $*" >> "$FAKE_LOG"; mkdir -p "$2"; cp -a "$BOOT_FIXTURE/." "$2/"')
        fb("umount", 'echo "umount $*" >> "$FAKE_LOG"; '
                     '[ -d "$1" ] && [ -f "$1/user-data" ] && cp -a "$1/." "$CAPTURE/"; true')
        fb("partprobe", 'echo "partprobe $*" >> "$FAKE_LOG"')
        fb("udisksctl", 'echo "udisksctl $*" >> "$FAKE_LOG"')
        if saved:
            fb("nmcli", f'''echo "nmcli $*" >> "$FAKE_LOG"
case "$*" in
  *"-t -f NAME,TYPE"*) printf 'wired:802-3-ethernet\\nmitsumoba:802-11-wireless\\n'
                       printf 'open-cafe:802-11-wireless\\n' ;;
  *"802-11-wireless-security.psk connection show mitsumoba") echo "{SAVED_PSK}" ;;
  *"802-11-wireless-security.psk"*) : ;;
  *"802-11-wireless.ssid connection show "*) echo "${{@: -1}}" ;;
esac''')
        else:
            fb("nmcli", 'echo "nmcli $*" >> "$FAKE_LOG"')

    def run(self, stdin: str, **extra):
        env = dict(os.environ)
        env.update(
            INIT_SD_IMG_DIR=str(self.img_dir), INIT_SD_SSH_PUBKEY=str(self.pubkey),
            INIT_SD_SETTLE_SECS="0", LSBLK_LIST=str(self.lsblk_list), DD_OUT=str(self.dd_out),
            BOOT_FIXTURE=str(self.boot_fixture), CAPTURE=str(self.capture), TMPDIR=str(self.tmp),
            **{k: str(v) for k, v in extra.items()})
        return subprocess.run(  # noqa: S603
            ["bash", str(SCRIPT)], cwd=str(REPO_ROOT), env=env, input=stdin,  # noqa: S607
            capture_output=True, text=True, check=False, timeout=60)

    def dd_calls(self):
        """書き込み(of=)の呼び出しだけ。読み直し(if=)は含めない。"""
        return [ln for ln in self.log.read_text().splitlines()
                if ln.startswith("dd ") and " of=" in ln]


@pytest.fixture
def env(tmp_path, fake_bin):
    return Env(tmp_path, fake_bin)


# 入力のひな型: 番号→デバイス名→ホスト名→パスワード2回→(wifi)→ssh→確認
def _answers(*, host="", pw=PW, wifi="\n", ssh="\n", confirm="y\n", dev="1\nsdb\n"):
    return f"{dev}{host}\n{pw}\n{pw}\n{wifi}{ssh}{confirm}"


def test_candidates_exclude_boot_disk_image_usb_small_non_removable_and_non_usb(env):
    proc = env.run("0\n")
    out = proc.stdout
    assert proc.returncode != 0
    assert "やめました" in proc.stderr
    assert "SD Reader" in out
    assert "[sdb]" in out
    assert "121220160204" in out                       # シリアルを出す
    assert "bootfs rootfs" in out                      # 中身のラベルを出す
    for gone in ("BootCard", "ImageUsbStick", "TinyCard", "BigHdd", "NotUsb"):
        assert gone not in out, gone
    assert env.dd_calls() == []


def test_requires_root_and_touches_no_disk(tmp_path, fake_bin):
    e = Env(tmp_path, fake_bin, root=False)
    proc = e.run(_answers())
    assert proc.returncode != 0
    assert "sudo" in proc.stderr
    assert "lsblk" not in e.log.read_text()
    assert e.dd_calls() == []


def test_no_candidate_stops_with_hint(tmp_path, fake_bin):
    e = Env(tmp_path, fake_bin, disks=[d for d in DISKS if d[0] != "sdb"])
    proc = e.run("1\n")
    assert proc.returncode != 0
    assert "見つかりません" in proc.stderr
    assert "8GB" in proc.stderr
    assert e.dd_calls() == []


def test_when_the_image_usb_is_the_boot_disk_it_is_still_never_offered(tmp_path, fake_bin):
    """os-image が起動ディスクの上にあるときも、起動ディスクは候補に出ない。"""
    e = Env(tmp_path, fake_bin)
    proc = e.run("0\n", FAKE_IMG_SOURCE="/dev/mmcblk0p2")
    assert "BootCard" not in proc.stdout
    assert "[sdb]" in proc.stdout


def test_retyping_a_different_device_name_stops_without_writing(env):
    proc = env.run(_answers(dev="1\nsdc\n"))
    assert proc.returncode != 0
    assert "一致しません" in proc.stderr
    assert env.dd_calls() == []


def test_declining_the_final_confirmation_writes_nothing(env):
    proc = env.run(_answers(confirm="n\n"))
    assert proc.returncode != 0
    assert "何も書き込んでいません" in proc.stderr
    assert env.dd_calls() == []


def test_plan_shows_the_four_sections_before_asking_to_proceed(env):
    proc = env.run(_answers(confirm="n\n"))
    out = proc.stdout
    positions = [out.index(f"■ {s}") for s in ("引き継ぐ", "消える", "変わる", "変わらない")]
    assert positions == sorted(positions)
    assert "sdb" in out[positions[1]:positions[2]]       # 「消える」に書き込み先が出る
    assert out.index("■ 変わらない") < out.index("[y/N]")


def test_full_run_writes_image_and_cloud_init_with_saved_wifi(env):
    wifi = "2\n1\n\n"                                    # 保存済みから 1 番(mitsumoba)→次へ
    proc = env.run(_answers(host="PC12345", wifi=wifi))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    dd = env.dd_calls()
    assert len(dd) == 1
    assert "of=/dev/sdb" in dd[0]
    assert "conv=fsync" in dd[0]
    assert "bs=4M" in dd[0]
    assert "if=/dev/sdb" in env.log.read_text()          # 書いた後に SD から読み直している
    assert "一致しました" in proc.stdout
    assert env.dd_out.read_bytes() == IMG_BYTES          # xzcat の中身がそのまま dd へ
    ud = (env.capture / "user-data").read_text()
    nc = (env.capture / "network-config").read_text()
    assert ud.startswith("#cloud-config")
    assert "hostname: PC12345" in ud
    assert re.search(r"passwd: '\$6\$[^']+'", ud)       # ハッシュだけ
    assert "ssh-ed25519 AAAATESTKEY" in ud
    assert "ssh_pwauth: false" in ud
    assert "name: pi" in ud
    assert "NOPASSWD" in ud
    assert '"mitsumoba":' in nc
    assert f'password: "{SAVED_PSK}"' in nc
    assert "regulatory-domain: JP" in nc
    assert "renderer: NetworkManager" in nc
    assert "open-cafe" not in nc                          # パスワードが取れない設定は入れない
    log = env.log.read_text()
    assert "umount" in log
    assert "udisksctl power-off -b /dev/sdb" in log
    assert "次の手順" in proc.stdout
    assert "このUSBからコピー" in proc.stdout
    assert "2〜3 分" in proc.stdout


def test_secrets_never_appear_on_screen_or_in_command_lines(env):
    wifi = f"1\nTypedNet\n{WIFI_PSK}\n{WIFI_PSK}\n2\n1\n\n"
    proc = env.run(_answers(host="PC12345", wifi=wifi))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    # 偽コマンドが受けた引数の記録を含む
    shown = proc.stdout + proc.stderr + env.log.read_text()
    for secret in (PW, WIFI_PSK, SAVED_PSK):
        assert secret not in shown, "秘密の値が画面・ログ・引数に出ている"
    ud = (env.capture / "user-data").read_text()
    nc = (env.capture / "network-config").read_text()
    assert PW not in ud                                           # パスワードは平文で書かない
    assert WIFI_PSK in nc
    assert SAVED_PSK in nc                     # Wi-Fi は ap 設定として渡る
    assert '"TypedNet":' in nc
    assert '"mitsumoba":' in nc


def test_default_hostname_is_pc_plus_five_digits(env):
    proc = env.run(_answers(host=""))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert re.search(r"^hostname: PC\d{5}$", (env.capture / "user-data").read_text(), re.M)


def test_zero_goes_back_one_question(env):
    # ホスト名 → パスワード欄で 0(戻る)→ ホスト名をやり直す
    answers = f"1\nsdb\nPC11111\n0\nPC22222\n{PW}\n{PW}\n\n\ny\n"
    proc = env.run(answers)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "hostname: PC22222" in (env.capture / "user-data").read_text()


def test_password_rules_are_enforced(env):
    answers = f"1\nsdb\nPC11111\nshort\n{PW}\nmismatch-xyz\n{PW}\n{PW}\n\n\ny\n"
    proc = env.run(answers)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "8 文字以上" in proc.stdout
    assert "2 回の入力が違います" in proc.stdout


def test_invalid_hostname_is_asked_again(env):
    answers = f"1\nsdb\nbad host!\nPC33333\n{PW}\n{PW}\n\n\ny\n"
    proc = env.run(answers)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "使えない文字" in proc.stdout
    assert "hostname: PC33333" in (env.capture / "user-data").read_text()


def test_no_ssh_key_and_no_wifi_means_password_ssh_and_ethernet_only(tmp_path, fake_bin):
    e = Env(tmp_path, fake_bin, key=False)
    proc = e.run(_answers(host="PC44444", ssh="\n"))      # 既定の鍵が無い → Enter は「鍵なし」
    assert proc.returncode == 0, proc.stdout + proc.stderr
    ud = (e.capture / "user-data").read_text()
    nc = (e.capture / "network-config").read_text()
    assert "ssh_pwauth: true" in ud
    assert "ssh_authorized_keys" not in ud
    assert "wifis" not in nc
    assert "ethernets" in nc


def test_typed_wifi_with_quotes_stays_valid_yaml(env):
    yaml = pytest.importorskip("yaml")
    tricky = 'pa"ss\\word-1234'
    wifi = f'1\nNet "A"\n{tricky}\n{tricky}\n\n'
    proc = env.run(_answers(host="PC55555", wifi=wifi))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    nc = yaml.safe_load((env.capture / "network-config").read_text())
    aps = nc["network"]["wifis"]["wlan0"]["access-points"]
    assert aps == {'Net "A"': {"password": tricky}}
    ud = yaml.safe_load((env.capture / "user-data").read_text())
    assert ud["users"][0]["ssh_authorized_keys"] == ["ssh-ed25519 AAAATESTKEY test@example.invalid"]


def test_too_short_typed_wifi_password_is_not_added(env):
    wifi = "1\nNetX\nshort\n\n"
    proc = env.run(_answers(host="PC55555", wifi=wifi))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "8〜63" in proc.stdout
    assert "wifis" not in (env.capture / "network-config").read_text()


def test_missing_user_data_stops_and_says_the_os_is_written_but_setup_is_manual(tmp_path, fake_bin):
    e = Env(tmp_path, fake_bin, user_data=False)
    proc = e.run(_answers(host="PC66666"))
    assert proc.returncode != 0
    assert "user-data" in proc.stderr
    assert "書き込み済み" in proc.stderr
    assert "手動" in proc.stderr
    assert len(e.dd_calls()) == 1                          # OS は書かれている
    assert not (e.capture / "user-data").exists()          # 設定は置いていない
    assert "udisksctl" not in e.log.read_text()


def test_image_checksum_mismatch_writes_nothing(env):
    env.sha.write_text("0" * 64 + "  raspios.img.xz\n")
    proc = env.run(_answers(host="PC77777"))
    assert proc.returncode != 0
    assert "チェックサム" in proc.stderr
    assert env.dd_calls() == []


def test_broken_xz_writes_nothing(env):
    broken = b"not an xz file at all"
    env.img.write_bytes(broken)
    env.sha.write_text(f"{hashlib.sha256(broken).hexdigest()}  raspios.img.xz\n")
    proc = env.run(_answers(host="PC77777"))
    assert proc.returncode != 0
    assert env.dd_calls() == []


def test_missing_image_or_checksum_stops_early(env):
    env.sha.unlink()
    proc = env.run(_answers())
    assert proc.returncode != 0
    assert "チェックサム" in proc.stderr
    assert "lsblk" not in env.log.read_text()


def test_device_renamed_between_choice_and_write_stops(env):
    """選んだ SD が、確認の間に別の名前(sdc)へ変わった → 名前でなくシリアルで見つけ直して止まる。"""
    renamed = [d if d[0] != "sdb" else ("sdc", *d[1:]) for d in DISKS if d[0] != "sdc"]
    Path(f"{env.lsblk_list}.2").write_text(_lsblk_lines(renamed))
    proc = env.run(_answers(host="PC88888"))
    assert proc.returncode != 0
    assert "sdb から sdc に変わりました" in proc.stderr
    assert env.dd_calls() == []


def test_device_removed_between_choice_and_write_stops(env):
    Path(f"{env.lsblk_list}.2").write_text(_lsblk_lines([d for d in DISKS if d[0] != "sdb"]))
    proc = env.run(_answers(host="PC88888"))
    assert proc.returncode != 0
    assert "見つかりません" in proc.stderr
    assert env.dd_calls() == []


def test_two_cards_with_the_same_serial_cannot_be_told_apart(env):
    twin = [*DISKS, ("sdf", "disk", "usb", "1", 63_864_569_856, "SD Reader", "121220160204")]
    env.lsblk_list.write_text(_lsblk_lines(twin))
    Path(f"{env.lsblk_list}.2").write_text(_lsblk_lines(twin))
    proc = env.run(_answers(host="PC88888"))
    assert proc.returncode != 0
    assert "見分けられません" in proc.stderr
    assert env.dd_calls() == []


def test_eof_in_the_middle_stops_instead_of_looping(env):
    proc = env.run("1\nsdb\n")                            # 質問の途中で入力が尽きる
    assert proc.returncode != 0
    assert "入力が途切れました" in proc.stderr
    assert env.dd_calls() == []


def test_script_is_standalone_and_never_puts_secrets_on_a_command_line():
    text = SCRIPT.read_text(encoding="utf-8")
    assert "source " not in text        # 他のファイルに依存しない(単体で動く)
    assert "openssl passwd -6 -stdin" in text              # ハッシュは標準入力で渡す
    assert not re.search(r"nmcli[^\n]*\$\{?(PW|psk|WIFI_PSK)", text)


def test_a_failed_dd_never_says_done(env):
    proc = env.run(_answers(host="PC99999"), FAKE_DD_FAIL="1")
    assert proc.returncode != 0
    assert "書き込みに失敗しました" in proc.stderr
    assert "完了しました" not in proc.stdout
    assert "udisksctl" not in env.log.read_text()
    assert not (env.capture / "user-data").exists()


def test_readback_mismatch_never_says_done_even_when_dd_exits_zero(env):
    proc = env.run(_answers(host="PC99999"), FAKE_DD_CORRUPT="1")
    assert proc.returncode != 0
    assert "一致しません" in proc.stderr
    assert "完了しました" not in proc.stdout
    assert not (env.capture / "user-data").exists()       # 壊れた SD に設定は置かない
    assert "udisksctl" not in env.log.read_text()


def test_user_data_with_zero_wifi_and_key_still_has_ssh_key_only(env):
    proc = env.run(_answers(host="PC10101"))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    ud = (env.capture / "user-data").read_text()
    assert "ssh_pwauth: false" in ud
    assert "ssh_authorized_keys" in ud
