"""子の滞留データのリセットを、SSH 越しに子の上で実行する部品。

本体は scripts/lib/child_reset.py(標準ライブラリだけの 1 本)。その本文を標準入力で子へ流し、
`python3 - apply --root / --live` として子の上で動かす。子には何も置かない・配布しない。
(send_target.py の align_remote_script / parse_align_output と同じ型)

判定は書いた側でなく読み手で行う。apply とは別の SSH 呼び出しで verify し、
番兵(CHILD_RESET_VERIFIED)と REMAINING=0 が両方そろったときだけ成功とみなす。
run_cmd_long は終了コードを捨てるので、番兵が無ければ失敗として扱う。

呼び出し側は send(remote, input_text) を渡す。1 回の呼び出しが 1 回の SSH
(旧親経由の入れ子でも、このハブから直接でもよい)。
"""
from __future__ import annotations

import importlib.util
import inspect
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "lib" / "child_reset.py"
EFFECTS_PATH = REPO_ROOT / "scripts" / "lib" / "choice_effects.py"

SENTINEL_PLAN = "CHILD_RESET_PLAN_OK"
SENTINEL_APPLIED = "CHILD_RESET_APPLIED"
SENTINEL_VERIFIED = "CHILD_RESET_VERIFIED"

# 送信にかかわるサービス。撮影(picamera)も止めるのは、止めないと消した直後に書き戻されるため。
SERVICES = ("picamera", "web_server", "child-csv-to-mqtt")
STOP_TIMEOUT_S = 35  # 1 回の ssh(45 秒)に収める

Send = Callable[[str, "str | None"], str]


# --- 本文と標準入力 -------------------------------------------------------------------


def load_script() -> str:
    """子へ標準入力で流す child_reset.py の本文。"""
    return SCRIPT_PATH.read_text(encoding="utf-8")


def remote_command(action: str, *, send_logs: str | None = None) -> str:
    if action not in ("plan", "apply", "verify"):
        raise ValueError(f"不明な操作: {action}")
    cmd = f"python3 - {action} --root / --live"
    if send_logs:
        if send_logs not in ("mark-sent", "delete"):
            raise ValueError(f"不明な --send-logs: {send_logs}")
        cmd += f" --send-logs {send_logs}"
    return cmd


def _load_effects():
    spec = importlib.util.spec_from_file_location("child_choice_effects", EFFECTS_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop(spec.name, None)
    return mod


def run_cmd_stdin(cmd: list[str], input_text: str | None = None, timeout: int = 45) -> str:
    """標準入力を渡せる実行。失敗しても空文字(番兵が無い=失敗になる)。"""
    try:
        r = subprocess.run(  # noqa: S603 (fixed argv, no shell)
            cmd, input=input_text, capture_output=True, text=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout


def call_with_stdin(runner: Callable[..., str], cmd: list[str], input_text: str | None) -> str:
    """runner が標準入力を受けられるときだけ渡す。受けられないのに黙って落とさず、空を返す。"""
    if input_text is None:
        return runner(cmd)
    try:
        params = inspect.signature(runner).parameters
    except (TypeError, ValueError):
        params = {}
    if "input_text" in params or any(p.kind is p.VAR_KEYWORD for p in params.values()):
        return runner(cmd, input_text=input_text)
    return ""


# --- 出力の解析 -----------------------------------------------------------------------


@dataclass
class Parsed:
    kv: dict[str, str] = field(default_factory=dict)
    files: list[tuple[str, str, str]] = field(default_factory=list)
    last: str = ""  # 最後の空でない行(番兵はここにある)
    error: str = ""

    def has(self, sentinel: str) -> bool:
        return self.last == sentinel


def parse_output(text: str) -> Parsed:
    """KEY=VALUE / FILE= 行と、最終行の番兵を取り出す。途中で切れた出力は番兵が最終行に無い。"""
    p = Parsed()
    lines = [ln.rstrip("\r") for ln in (text or "").splitlines() if ln.strip()]
    if lines:
        p.last = lines[-1].strip()
    for ln in lines:
        if ln.startswith("FILE="):
            parts = ln[len("FILE="):].split("\t")
            if len(parts) == 3:
                p.files.append((parts[0], parts[1], parts[2]))
            continue
        key, sep, val = ln.partition("=")
        if sep and key.isupper() and key.replace("_", "").isalnum():
            if key == "ERROR":
                p.error = val
            else:
                p.kv[key] = val.strip()
    return p


def counts_total(counts: dict | None) -> int | None:
    return _load_effects().total_of(counts)


def summarize(counts: dict | None) -> str:
    """件数を 1 行の日本語に。0 件は「なし」、測れなければ「件数は確認できません」。"""
    return _load_effects().summarize_counts(counts)


def counts_from(parsed: Parsed) -> dict | None:
    if _load_effects().total_of(parsed.kv) is None:
        return None
    return dict(parsed.kv)


# --- サービスの停止・再開(読み戻し付き) ---------------------------------------------------


def _states_script() -> str:
    units = " ".join(SERVICES)
    return (
        f'for u in {units}; do '
        'echo "SERVICE_STATE=$u=$(systemctl is-active "$u" 2>/dev/null)"; done'
    )


def stop_command() -> str:
    units = " ".join(SERVICES)
    return f"sudo timeout {STOP_TIMEOUT_S} systemctl stop {units}; {_states_script()}"


def start_command() -> str:
    units = " ".join(SERVICES)
    return f"sudo systemctl start {units}; sleep 2; {_states_script()}"


def parse_service_states(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for ln in (text or "").splitlines():
        if ln.startswith("SERVICE_STATE="):
            unit, sep, state = ln[len("SERVICE_STATE="):].partition("=")
            if sep:
                out[unit.strip()] = state.strip()
    return out


@dataclass
class Step:
    ok: bool
    message: str = ""
    output: str = ""
    parsed: Parsed | None = None


def _all_in(states: dict[str, str], wanted: tuple[str, ...]) -> list[str]:
    """期待の状態になっていないサービスを「名前=状態」で返す(読み戻せなかったものも含む)。"""
    return [f"{u}={states.get(u) or '読み戻せず'}" for u in SERVICES if states.get(u) not in wanted]


def stop_services(send: Send) -> Step:
    out = send(stop_command(), None) or ""
    bad = _all_in(parse_service_states(out), ("inactive", "failed"))
    if bad:
        return Step(False, "送信を止められませんでした(" + ", ".join(bad) + ")", out)
    return Step(True, "送信と撮影を止めました", out)


def start_services(send: Send) -> Step:
    out = send(start_command(), None) or ""
    bad = _all_in(parse_service_states(out), ("active",))
    if bad:
        return Step(False, "動いていません(" + ", ".join(bad) + ")", out)
    return Step(True, "撮影と送信を再開しました", out)


# --- plan / apply / verify ----------------------------------------------------------------


def _reset_step(send: Send, action: str, sentinel: str, label: str) -> Step:
    out = send(remote_command(action), load_script()) or ""
    p = parse_output(out)
    if not p.has(sentinel):
        detail = p.error or "子の上で最後まで実行できませんでした(SSH できないか、途中で失敗)"
        return Step(False, f"{label}に失敗しました: {detail}", out, p)
    return Step(True, "", out, p)


def run_plan(send: Send) -> Step:
    return _reset_step(send, "plan", SENTINEL_PLAN, "未送信の記録の確認")


def run_apply(send: Send) -> Step:
    return _reset_step(send, "apply", SENTINEL_APPLIED, "未送信の記録の消去")


def run_verify(send: Send) -> Step:
    """apply とは別の SSH 呼び出しで読み戻す。番兵と REMAINING=0 が両方そろったときだけ OK。"""
    st = _reset_step(send, "verify", SENTINEL_VERIFIED, "消去後の読み戻し")
    if not st.ok:
        return st
    remaining = st.parsed.kv.get("REMAINING") if st.parsed else None
    if remaining != "0":
        return Step(False, f"消去後の読み戻しで残りがありました(REMAINING={remaining})",
                    st.output, st.parsed)
    return st


@dataclass
class ResetOutcome:
    ok: bool
    message: str
    counts: dict | None = None
    output: str = ""
    services_stopped: bool = False  # True のとき、呼び出し側が再開する責任を持つ


def run_reset(send: Send, *, safe_note: str = "") -> ResetOutcome:
    """plan → 停止(読み戻し)→ apply → 別呼び出しの verify。

    失敗したときはサービスを戻して(ベストエフォート)失敗を返す。成功したときは
    サービスを止めたまま返す(Wi-Fi 切替や改名のあとで、呼び出し側が再開する)。
    safe_note は失敗メッセージに添える「何を切り替えていないか」。"""
    note = f"{safe_note}。" if safe_note else ""

    plan = run_plan(send)
    if not plan.ok:
        return ResetOutcome(False, f"{plan.message}。{note}".rstrip(), output=plan.output)
    counts = counts_from(plan.parsed)

    def fail(msg: str, out: str) -> ResetOutcome:
        back = start_services(send)
        tail = "" if back.ok else (
            " 送信と撮影が止まったままの可能性があります。子の電源を入れ直してください。"
        )
        return ResetOutcome(False, f"{msg}{note}{tail}", counts, out)

    stopped = stop_services(send)
    if not stopped.ok:
        return fail(f"{stopped.message}。", stopped.output)
    applied = run_apply(send)
    if not applied.ok:
        return fail(f"{applied.message}。記録の一部は消えている可能性があります。", applied.output)
    verified = run_verify(send)
    if not verified.ok:
        return fail(
            f"{verified.message}。記録の一部は消えている可能性があります。", verified.output
        )
    return ResetOutcome(
        True,
        f"未送信の記録を消しました({summarize(counts)})",
        counts,
        verified.output,
        services_stopped=True,
    )


def plan_payload(ok: bool, message: str, output: str) -> dict:
    """plan の結果を表示用の dict に。件数が測れなければ total は None / summary は
    「件数は確認できません」(推測の数字は出さない)。"""
    parsed = parse_output(output) if ok else None
    counts = counts_from(parsed) if parsed else None
    return {
        "ok": ok,
        "message": message,
        "total": counts_total(counts),
        "summary": summarize(counts),
        "plan": counts,
        "files": [
            {"path": p, "action": a, "count": n} for p, a, n in (parsed.files if parsed else [])
        ],
    }
