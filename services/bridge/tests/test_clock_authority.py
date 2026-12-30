import json
from datetime import datetime

from services.bridge.src.clock_authority import JST, ClockAuthority


def test_hub_challenge_requires_confirm_and_rejects_old_or_forged_records(tmp_path):
    now = [1798646400.0]
    ready = [False]
    authority = ClockAuthority(
        tmp_path / "key", clock=lambda: now[0], synchronized=lambda: ready[0]
    )
    device = "child-01"
    request = {"device_id": device, "nonce": "a" * 32}
    assert authority.handle("presence/time/request", json.dumps(request)) is None
    ready[0] = True
    topic, response = authority.handle("presence/time/request", json.dumps(request))
    assert topic == "presence/time/response/child-01"
    mk = datetime.fromtimestamp(now[0], JST).strftime("%Y%m%d%H%M%S")
    assert not authority.accepts(
        json.dumps({"clock_token": response["challenge"]}), device_id=device, mk_date=mk
    )
    confirm = dict(request, challenge=response["challenge"], child_time=now[0] - 60)
    assert authority.handle("presence/time/confirm", json.dumps(confirm)) is None
    now[0] += 2
    confirm["child_time"] = now[0]
    _, proof = authority.handle("presence/time/confirm", json.dumps(confirm))
    raw = json.dumps({"clock_token": proof["clock_token"]})
    assert not authority.accepts(raw, device_id=device, mk_date=mk)
    mk = datetime.fromtimestamp(now[0], JST).strftime("%Y%m%d%H%M%S")
    assert authority.accepts(raw, device_id=device, mk_date=mk)
    assert not authority.accepts(raw, device_id="child-02", mk_date=mk)
    assert not authority.accepts("{}", device_id=device, mk_date=mk)
    assert not authority.accepts(
        json.dumps({"clock_token": proof["clock_token"] + "0"}), device_id=device, mk_date=mk
    )
    reopened = ClockAuthority(tmp_path / "key", clock=lambda: now[0] + 10)
    assert reopened.accepts(raw, device_id=device, mk_date=mk)
    other = ClockAuthority(tmp_path / "different-key", clock=lambda: now[0] + 10)
    assert not other.accepts(raw, device_id=device, mk_date=mk)


def test_parent_verification_does_not_trust_failed_command(monkeypatch):
    from types import SimpleNamespace

    from services.bridge.src.time_watcher import TimeWatcher

    monkeypatch.setattr(
        "services.bridge.src.time_watcher.subprocess.run",
        lambda *args, **kwargs: SimpleNamespace(stdout="yes", returncode=1),
    )
    watcher = TimeWatcher(command="timedatectl")
    watcher.poll()
    assert not watcher.is_verified
