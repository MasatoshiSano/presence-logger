"""Stop propagation, ordering and startup recovery in a limited unit-job model."""

import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.tests.recovery_model import MAIN, RECOVERY, TIMER, StopModel, UnitGraph

ROOT = Path(os.environ.get("PRESENCE_TEST_ROOT", Path(__file__).resolve().parents[2]))


@pytest.fixture
def graph():
    return UnitGraph(ROOT)


def test_queued_recovery_is_cancelled_before_explicit_stop_completes(graph):
    model = StopModel(graph, recovery="queued")
    model.stop()
    model.release_recovery_gate()
    assert model.recovery == "cancelled"
    assert not model.timer
    assert model.events[-1] == "down"
    assert "up" not in model.events


def test_running_recovery_cannot_start_after_down_when_gate_releases(graph):
    model = StopModel(graph)
    model.stop()
    model.release_recovery_gate()
    model.fire_timer()
    model.release_recovery_gate()
    assert model.events == ["recovery_stopped", "timer_stopped", "down"]


def test_stop_order_is_defined_instead_of_depending_on_lucky_scheduling(graph):
    assert RECOVERY in graph.stop_closure()
    assert graph.has_path(MAIN, TIMER)
    assert graph.has_path(TIMER, RECOVERY)
    assert graph.has_path(MAIN, RECOVERY)
    assert graph.stop_order() == [RECOVERY, TIMER, MAIN]


def test_timer_waits_for_initial_oneshot_job_to_finish(graph):
    # A failed initial job may finish, too; ordering must not mean Requires.
    assert MAIN in graph.units[TIMER].get("After", [])
    assert not graph.blocked_by_main_state(TIMER, "failed")


def test_initial_start_failure_does_not_disable_future_recovery(graph):
    model = StopModel(graph, recovery="inactive")
    model.start_main(success=False)
    model.fire_timer()
    model.release_recovery_gate()
    assert model.main == "failed"
    assert model.timer
    assert model.events == ["up"]
    assert not graph.blocked_by_main_state(RECOVERY, "failed")


def test_explicit_start_after_stop_can_enable_recovery_again(graph):
    model = StopModel(graph)
    model.stop()
    model.start_main(success=True)
    model.fire_timer()
    model.release_recovery_gate()
    assert model.events[-1] == "up"
    assert model.main == "active"
    assert model.timer


def test_child_processes_are_in_stop_scope_and_timeout_is_explicit(graph):
    fields = graph.units[RECOVERY]
    assert fields.get("KillMode") == ["control-group"]
    assert fields.get("TimeoutStopSec") == ["30"]


def test_existing_service_shape_and_retry_bounds_are_preserved(graph):
    assert graph.units[MAIN].get("Type") == ["oneshot"]
    assert graph.units[MAIN].get("RemainAfterExit") == ["yes"]
    assert "Restart" not in graph.units[MAIN]
    assert graph.units[RECOVERY].get("Type") == ["oneshot"]
    assert graph.units[RECOVERY].get("TimeoutStartSec") == ["25"]
    assert graph.units[TIMER].get("OnUnitInactiveSec") == ["30s"]


def test_real_helper_normal_start_and_temporary_failure_retry(tmp_path):
    spec = importlib.util.spec_from_file_location("stop_helper", ROOT / "scripts/start_stack.py")
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    clock = {"now": 0, "info": 0, "up": 0}

    def run(args, **kwargs):
        if args[1:3] == ["compose", "config"]:
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps(
                    {
                        "services": {"mosquitto": {"ports": []}},
                    }
                ),
            )
        if args[1] == "info":
            clock["info"] += 1
            return SimpleNamespace(returncode=1 if clock["info"] == 1 else 0)
        assert args == ["docker", "compose", "up", "-d", "--no-build", "--pull", "never"]
        clock["up"] += 1
        return SimpleNamespace(returncode=0)

    def sleep(seconds):
        clock["now"] += seconds

    ok, _ = helper.start_stack(
        tmp_path, run=run, clock=lambda: clock["now"], sleep=sleep, timeout=3, interval=1
    )
    assert ok
    assert clock["info"] == 2
    assert clock["up"] == 1
    ok, _ = helper.start_stack(
        tmp_path, run=run, clock=lambda: clock["now"], sleep=sleep, timeout=3, interval=1
    )
    assert ok
    assert clock["up"] == 2
