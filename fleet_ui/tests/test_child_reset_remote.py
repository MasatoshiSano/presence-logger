"""子の滞留データのリセット(SSH 経路の部品)の検証。

child_reset.py は本物を、tmp_path の疑似ツリーに対して動かす(FakeChildHost)。
本物の ssh・実機には触れない。
"""
import pytest

from fleet_ui import child_reset_remote as crr
from scripts.tests.child_tree import FakeChildHost, make_child_tree, tree_signature


@pytest.fixture(autouse=True)
def _no_real_ssh(tmp_path, monkeypatch):
    """本物の ssh が走ったら即失敗。child_reset も tmp_path の外は拒否する。"""
    monkeypatch.setenv("CHILD_RESET_TEST_JAIL", str(tmp_path))

    def boom(*a, **k):
        raise AssertionError("本物の ssh / subprocess を呼ぼうとした")

    from fleet_ui import migrate, provision

    monkeypatch.setattr(migrate, "run_cmd_long", boom)
    monkeypatch.setattr(provision, "run_cmd", boom)
    monkeypatch.setattr(crr, "run_cmd_stdin", boom)


def _send(host):
    def send(remote, input_text=None):
        out = host.handle(remote, input_text)
        assert out is not None, f"想定外のコマンド: {remote}"
        return out

    return send


def test_remote_commands_and_stdin_are_the_script_itself():
    assert crr.remote_command("plan") == "python3 - plan --root / --live"
    assert crr.remote_command("apply") == "python3 - apply --root / --live"
    assert crr.remote_command("verify") == "python3 - verify --root / --live"
    assert crr.remote_command("apply", send_logs="delete").endswith("--send-logs delete")
    with pytest.raises(ValueError):  # noqa: PT011
        crr.remote_command("rm -rf /")
    with pytest.raises(ValueError):  # noqa: PT011
        crr.remote_command("apply", send_logs="x; rm")
    seen = []

    def send(remote, input_text=None):
        seen.append((remote, input_text))
        return ""

    crr.run_plan(send)
    ((remote, stdin),) = seen
    assert remote == "python3 - plan --root / --live"
    assert stdin == crr.load_script()  # 子へ流す本文は child_reset.py そのもの
    assert "def main" in stdin
    assert "--live" in stdin


def test_script_is_not_shipped_by_a_file_only_streamed():
    """子に置かない: 本文を標準入力で流すだけ(scp / rsync / tee を含まない)。"""
    for action in ("plan", "apply", "verify"):
        cmd = crr.remote_command(action)
        assert not any(w in cmd for w in ("scp", "rsync", "tee", ">", "cat"))


def test_parse_output_requires_the_sentinel_as_last_line():
    ok = "OUTBOX_FILES=1\nTOTAL=3\nCHILD_RESET_PLAN_OK\n"
    assert crr.parse_output(ok).has(crr.SENTINEL_PLAN)
    assert not crr.parse_output("").has(crr.SENTINEL_PLAN)
    # 番兵のあとにまだ何か出ている / 番兵が無い(途中で切れた)は成功にしない
    assert not crr.parse_output(ok + "Traceback ...\n").has(crr.SENTINEL_PLAN)
    assert not crr.parse_output("OUTBOX_FILES=1\nTOTAL=3\n").has(crr.SENTINEL_PLAN)
    p = crr.parse_output("ERROR=子Piのrootfsではありません\n")
    assert p.error
    assert not p.has(crr.SENTINEL_PLAN)
    q = crr.parse_output("TOTAL=1\nFILE=home/pi/outbox/a.csv\tdelete\t3\nCHILD_RESET_PLAN_OK\n")
    assert q.files == [("home/pi/outbox/a.csv", "delete", "3")]


def test_verify_needs_sentinel_and_zero_remaining():
    def send_for(out):
        return lambda remote, input_text=None: out

    assert crr.run_verify(send_for("REMAINING=0\nCHILD_RESET_VERIFIED\n")).ok
    assert not crr.run_verify(send_for("REMAINING=2\nCHILD_RESET_VERIFIED\n")).ok
    assert not crr.run_verify(send_for("REMAINING=2\nTOTAL=1\n")).ok
    assert not crr.run_verify(send_for("CHILD_RESET_VERIFIED\n")).ok  # REMAINING が無い
    assert not crr.run_verify(send_for("")).ok


def test_summary_shows_unknown_ack_count_and_zero(tmp_path):
    p = crr.parse_output(
        "OUTBOX_FILES=0\nOUTBOX_LINES=0\nACKDB_PENDING=unknown\nACKDB_FILES=1\n"
        "NACKED_FILES=0\nSENDLOG_PENDING_LINES=0\nTOTAL=1\nCHILD_RESET_PLAN_OK\n"
    )
    assert "件数を確認できません" in crr.summarize(crr.counts_from(p))
    zero = crr.parse_output("TOTAL=0\nCHILD_RESET_PLAN_OK\n")
    assert crr.summarize(crr.counts_from(zero)) == "なし"
    assert crr.summarize(None) == "件数は確認できません"


def test_run_reset_order_is_plan_stop_apply_then_separate_verify(tmp_path):
    root = make_child_tree(tmp_path)
    host = FakeChildHost(root)
    out = crr.run_reset(_send(host))
    assert out.ok, out.message
    assert host.kinds() == ["plan", "stop", "apply", "verify"]
    assert out.services_stopped is True
    assert host.states == {u: "inactive" for u in crr.SERVICES}  # Wi-Fi 切替の間は止めたまま
    # verify は apply とは別の呼び出し(別プロセス)
    assert len(host.stdin_seen) == 3
    assert all(s == crr.load_script() for s in host.stdin_seen)
    assert "未送信の記録を消しました" in out.message
    assert "3 行" in out.message  # plan の実測の件数
    # 疑似の子が実際に空になっている
    assert not (root / "home" / "pi" / "outbox" / "a.csv").exists()
    assert not list((root / "home" / "pi").glob("ack.db*"))
    assert not list((root / "home" / "pi" / "nacked").iterdir())


def test_run_reset_is_idempotent_on_an_empty_child(tmp_path):
    root = make_child_tree(
        tmp_path, outbox=False, nacked=False, ackdb_pending=None, send_logs=False
    )
    before = tree_signature(root)
    host = FakeChildHost(root)
    out = crr.run_reset(_send(host))
    assert out.ok, out.message
    assert "なし" in out.message
    assert tree_signature(root) == before


def test_stop_readback_still_active_does_not_apply(tmp_path):
    root = make_child_tree(tmp_path)
    before = tree_signature(root)
    host = FakeChildHost(root, stop_fails=True)
    out = crr.run_reset(_send(host), safe_note="Wi-Fi は切り替えていません")
    assert not out.ok
    assert "apply" not in host.kinds()
    assert "verify" not in host.kinds()
    assert host.kinds() == ["plan", "stop", "start"]  # 止められなかったので元に戻す
    assert "送信を止められませんでした" in out.message
    assert "Wi-Fi は切り替えていません" in out.message
    assert out.services_stopped is False
    assert tree_signature(root) == before  # 何も消していない


def test_verify_failure_restarts_services_and_says_data_may_be_gone(tmp_path):
    root = make_child_tree(tmp_path)
    host = FakeChildHost(root, regrow=True)  # 消した直後に書き手が書き戻す
    out = crr.run_reset(_send(host), safe_note="Wi-Fi は切り替えていません")
    assert not out.ok
    assert host.kinds() == ["plan", "stop", "apply", "verify", "start"]
    assert "Wi-Fi は切り替えていません" in out.message
    assert "記録の一部は消えている可能性" in out.message
    assert out.services_stopped is False


def test_apply_without_sentinel_is_failure_and_restarts(tmp_path):
    root = make_child_tree(tmp_path)
    host = FakeChildHost(root, truncate=("apply",))
    out = crr.run_reset(_send(host))
    assert not out.ok
    assert host.kinds() == ["plan", "stop", "apply", "start"]  # verify に進まない


def test_plan_failure_touches_nothing(tmp_path):
    root = make_child_tree(tmp_path)
    host = FakeChildHost(root, truncate=("plan",))
    out = crr.run_reset(_send(host), safe_note="Wi-Fi は切り替えていません")
    assert not out.ok
    assert host.kinds() == ["plan"]  # 止めもしない
    assert "Wi-Fi は切り替えていません" in out.message


def test_not_a_child_is_reported_with_its_reason(tmp_path):
    hub = tmp_path / "hubroot"
    (hub / "etc" / "presence-logger").mkdir(parents=True)
    (hub / "etc" / "presence-logger" / "profiles.yaml").write_text("x", encoding="utf-8")
    (hub / "home" / "pi").mkdir(parents=True)
    (hub / "home" / "pi" / "id_names_config.json").write_text("{}", encoding="utf-8")
    host = FakeChildHost(hub)
    out = crr.run_reset(_send(host))
    assert not out.ok
    assert "ハブ" in out.message
    assert host.kinds() == ["plan"]


def test_start_failure_adds_power_cycle_hint(tmp_path):
    root = make_child_tree(tmp_path)
    host = FakeChildHost(root, regrow=True, start_fails=True)  # 止まったまま戻せない
    out = crr.run_reset(_send(host))
    assert not out.ok
    assert "電源を入れ直して" in out.message


def test_start_services_requires_all_three_active(tmp_path):
    host = FakeChildHost(make_child_tree(tmp_path), services="inactive")
    assert crr.start_services(_send(host)).ok
    host.start_fails = True
    host.states = {u: "inactive" for u in crr.SERVICES}
    bad = crr.start_services(_send(host))
    assert not bad.ok
    assert "picamera=inactive" in bad.message
    # 読み戻せない(ssh が失敗して空)も失敗
    assert not crr.start_services(lambda r, i=None: "").ok
    assert not crr.stop_services(lambda r, i=None: "").ok


def test_stop_readback_treats_activating_as_not_stopped():
    out = "".join(f"SERVICE_STATE={u}=deactivating\n" for u in crr.SERVICES)
    assert not crr.stop_services(lambda r, i=None: out).ok


def test_call_with_stdin_fails_closed_when_runner_cannot_take_stdin():
    def plain(cmd):
        return "RAN"

    def aware(cmd, input_text=None):
        return f"stdin={input_text}"

    assert crr.call_with_stdin(plain, ["x"], None) == "RAN"
    assert crr.call_with_stdin(plain, ["x"], "body") == ""  # 黙って stdin を落とさない
    assert crr.call_with_stdin(aware, ["x"], "body") == "stdin=body"


def test_output_never_contains_secrets(tmp_path):
    from scripts.tests.child_tree import PASSWORD_MARK, PSK_MARK

    root = make_child_tree(tmp_path)
    out = crr.run_reset(_send(FakeChildHost(root)))
    assert PSK_MARK not in out.output + out.message
    assert PASSWORD_MARK not in out.output + out.message
