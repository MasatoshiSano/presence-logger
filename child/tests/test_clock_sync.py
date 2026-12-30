import importlib.util
import json
from pathlib import Path


def test_record_token_only_valid_after_confirmation_and_current_boot(tmp_path, monkeypatch):
    source = Path(__file__).parents[1] / "clock_sync.py"
    spec = importlib.util.spec_from_file_location("clock_sync_test", source)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    marker = tmp_path / "marker"
    boot = tmp_path / "boot"
    boot.write_text("boot-a")
    monkeypatch.setattr(mod, "MARKER", marker)
    monkeypatch.setattr(mod, "BOOT_ID", boot)
    target = tmp_path / "target"
    target.write_text(json.dumps({"host": "hub"}))
    monkeypatch.setattr(mod, "TARGET_CONFIG", target)
    monkeypatch.setattr(mod.time, "monotonic", lambda: 110.0)
    assert mod.record_clock_token(1010) is None
    marker.write_text(
        json.dumps(
            {
                "boot_id": "boot-a", "signed_hub": True,
                "clock_token": "confirmed",
                "local_time": 1000,
                "not_before": 1000,
                "monotonic": 100,
                "host": "hub",
            }
        )
    )
    assert mod.record_clock_token(999) is None
    assert mod.record_clock_token(1010) == "confirmed"
    assert mod.record_clock_token(1050) is None
    target.write_text(json.dumps({"host": "other"}))
    assert mod.record_clock_token(1010) is None
    target.write_text(json.dumps({"host": "hub"}))
    boot.write_text("boot-b")
    assert mod.record_clock_token(1010) is None
