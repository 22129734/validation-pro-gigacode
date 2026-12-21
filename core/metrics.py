"""Local run metrics without document contents or external telemetry."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from time import monotonic


@dataclass(frozen=True)
class StageMetric:
    name: str
    seconds: float


@dataclass(frozen=True)
class RunMetrics:
    run_id: str
    machine_seconds: float
    employee_seconds: float
    stages: tuple[StageMetric, ...] = ()
    counts: dict[str, int] = field(default_factory=dict)
    schema_version: int = 1

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, sort_keys=True, indent=2)


class MetricsRecorder:
    def __init__(self, run_id: str, *, clock=monotonic):
        if not run_id.strip():
            raise ValueError("A nonempty run ID is required")
        self.run_id = run_id
        self._clock = clock
        self._started = self._clock()
        self._stage_started: tuple[str, float] | None = None
        self._stages: list[StageMetric] = []
        self._employee_seconds = 0.0
        self._counts: dict[str, int] = {}

    def begin_stage(self, name: str):
        if not name.strip() or self._stage_started is not None:
            raise ValueError("A stage name is required and stages cannot overlap")
        self._stage_started = (name, self._clock())

    def end_stage(self):
        if self._stage_started is None:
            raise ValueError("No stage is active")
        name, started = self._stage_started
        self._stages.append(StageMetric(name, max(0.0, self._clock() - started)))
        self._stage_started = None

    def record_employee_seconds(self, seconds: float):
        if seconds < 0:
            raise ValueError("Employee time cannot be negative")
        self._employee_seconds += seconds

    def increment(self, name: str, amount: int = 1):
        if not name.strip() or amount < 0:
            raise ValueError("Invalid metric counter")
        self._counts[name] = self._counts.get(name, 0) + amount

    def finish(self) -> RunMetrics:
        if self._stage_started is not None:
            raise ValueError("Active stage must be closed before finishing")
        return RunMetrics(self.run_id, max(0.0, self._clock() - self._started), self._employee_seconds, tuple(self._stages), dict(self._counts))
