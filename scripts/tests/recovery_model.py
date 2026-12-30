"""Limited job model driven by real units; not a systemd replacement or acceptance test."""

from pathlib import Path

MAIN = "presence-logger.service"
TIMER = "presence-logger-recovery.timer"
RECOVERY = "presence-logger-recovery.service"


class UnitGraph:
    def __init__(self, root: Path):
        self.units = {}
        for name in (MAIN, TIMER, RECOVERY):
            fields = {}
            for line in (root / "systemd" / name).read_text().splitlines():
                key, sep, value = line.partition("=")
                if sep:
                    fields.setdefault(key.strip(), []).extend(value.split())
            self.units[name] = fields
        self.edges = set()
        for name, fields in self.units.items():
            self.edges.update(
                (other, name) for other in fields.get("After", []) if other in self.units
            )
            self.edges.update(
                (name, other) for other in fields.get("Before", []) if other in self.units
            )
        # systemd.timer implicit dependency, from the documented Unit= contract.
        for target in self.units[TIMER].get("Unit", []):
            self.edges.add((TIMER, target))

    def stop_closure(self):
        stopped = {MAIN}
        while True:
            expanded = stopped | {
                name
                for name, fields in self.units.items()
                if stopped.intersection(fields.get("PartOf", []))
            }
            if expanded == stopped:
                return stopped
            stopped = expanded

    def has_path(self, source, target):
        seen = {source}
        while True:
            expanded = seen | {end for start, end in self.edges if start in seen}
            if expanded == seen:
                return target in seen
            seen = expanded

    def stop_order(self):
        remaining = self.stop_closure()
        order = []
        while remaining:
            # Stop reverses startup ordering. Choose main first if unordered,
            # so the test does not accidentally pass through a lucky schedule.
            ready = [
                name
                for name in remaining
                if not any(start == name and end in remaining for start, end in self.edges)
            ]
            if not ready:
                raise ValueError("unit ordering cycle")
            ready.sort(key=lambda name: (name != MAIN, name))
            chosen = ready[0]
            order.append(chosen)
            remaining.remove(chosen)
        return order

    def blocked_by_main_state(self, unit, main_state):
        strong = set().union(
            *(self.units[unit].get(key, []) for key in ("Requires", "Requisite", "BindsTo"))
        )
        return MAIN in strong and main_state != "active"


class StopModel:
    def __init__(self, graph, recovery="active"):
        self.graph = graph
        self.main = "active"
        self.timer = True
        self.recovery = recovery
        self.events = []

    def stop(self):
        for name in self.graph.stop_order():
            if name == RECOVERY:
                self.recovery = "cancelled"
                self.events.append("recovery_stopped")
            elif name == TIMER:
                self.timer = False
                self.events.append("timer_stopped")
            else:
                self.main = "inactive"
                self.events.append("down")

    def release_recovery_gate(self):
        if self.recovery in ("active", "queued"):
            self.events.append("up")
            self.recovery = "inactive"

    def start_main(self, *, success):
        self.main = "active" if success else "failed"
        self.timer = not self.graph.blocked_by_main_state(TIMER, self.main)

    def fire_timer(self):
        if self.timer and not self.graph.blocked_by_main_state(RECOVERY, self.main):
            self.recovery = "queued"
