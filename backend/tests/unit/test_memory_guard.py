"""A project build that would use up the server's memory is stopped on its own; the server keeps running."""

from __future__ import annotations

import sys
import time
from pathlib import Path

from app.services.execution.execution_service import node_heap_mb
from app.services.execution.process_runner import MEMORY_MESSAGE, ProcessSpec, run_process

MB = 1024 * 1024


def _spec(tmp_path: Path, seconds: int = 30) -> ProcessSpec:
    return ProcessSpec([sys.executable, "-c", f"import time; time.sleep({seconds})"], tmp_path, {}, timeout=60,
                       server_reserve_mb=150)


def test_a_command_is_stopped_when_the_server_runs_low_on_memory(tmp_path: Path) -> None:
    readings = iter([(512 * MB, 200 * MB), (512 * MB, 300 * MB), (512 * MB, 400 * MB)])  # a build growing
    started = time.monotonic()
    result = run_process(_spec(tmp_path), memory_reader=lambda: next(readings, (512 * MB, 400 * MB)))
    assert time.monotonic() - started < 15  # stopped long before its 30 s sleep ended
    assert result.status == "failed" and result.error == MEMORY_MESSAGE
    assert result.limits["stopped_for_memory"] is True


def test_enough_memory_lets_the_command_finish(tmp_path: Path) -> None:
    result = run_process(_spec(tmp_path, seconds=1), memory_reader=lambda: (2048 * MB, 300 * MB))
    assert result.status == "succeeded" and result.error is None


def test_an_unknown_reading_never_stops_anything(tmp_path: Path) -> None:
    assert run_process(_spec(tmp_path, seconds=1), memory_reader=lambda: None).status == "succeeded"


def test_node_gets_a_heap_that_fits_the_server() -> None:
    assert node_heap_mb((512 * MB, 250 * MB), 150) == 128  # little left: the smallest useful heap
    assert node_heap_mb((2048 * MB, 300 * MB), 150) == int((1748 - 150) * 0.6)
    assert node_heap_mb((16384 * MB, 1000 * MB), 150) is None  # plenty: Node's own default
    assert node_heap_mb(None, 150) is None
