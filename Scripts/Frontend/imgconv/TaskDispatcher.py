from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Union
import subprocess
import time
import warnings

import psutil


MB = 1024 ** 2


@dataclass
class TaskExecution:
    """Return this from a task function so the dispatcher can learn its RAM use."""
    result: Any
    peak_ram_mb: float


@dataclass
class DispatchResult:
    name: str
    result: Any = None
    error: Optional[Exception] = None
    fallback: bool = False
    estimated_ram_mb: float = 0.0
    peak_ram_mb: float = 0.0


@dataclass
class _Task:
    name: str
    func: Callable
    args: tuple
    kwargs: dict
    megapixels: float
    ram_model: Any
    save_path: Optional[Path]


def RunMonitoredProcess(
    command,
    sample_interval: float = 0.1,
    **popen_kwargs,
) -> tuple[subprocess.CompletedProcess, float]:
    """
    Run an external process and sample its process-tree RSS.

    Returns (CompletedProcess, peak_ram_mb). A non-zero return code is returned
    normally; the caller decides whether it should be treated as a failure.
    """
    if sample_interval <= 0:
        raise ValueError("sample_interval must be greater than zero")

    # Keep these controlled so stderr can be collected without risking a full pipe.
    popen_kwargs.pop("stdin", None)
    popen_kwargs.pop("stdout", None)
    popen_kwargs.pop("stderr", None)

    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        **popen_kwargs,
    )

    peak_bytes = 0

    while True:
        # Sample the encoder and all descendants.
        try:
            root = psutil.Process(process.pid)
            processes = [root, *root.children(recursive=True)]
            current_bytes = 0

            for child in processes:
                try:
                    current_bytes += child.memory_info().rss
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass

            peak_bytes = max(peak_bytes, current_bytes)

        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

        try:
            _, stderr = process.communicate(timeout=sample_interval)
            break
        except subprocess.TimeoutExpired:
            continue

    completed = subprocess.CompletedProcess(
        command,
        process.returncode,
        stdout=None,
        stderr=stderr,
    )

    return completed, peak_bytes / MB


class TaskDispatcher:
    """
    RAM-budgeted dispatcher.

    Task functions must return TaskExecution(result, peak_ram_mb).
    Use RunMonitoredProcess inside the task function to measure encoder RAM.
    """

    def __init__(
        self,
        ram_budget_mb: Optional[float] = None,
        reserve_ram_mb: float = 6 * 1024,
        max_workers: int = 4,
        poll_interval: float = 0.25,
    ):
        if reserve_ram_mb < 0:
            raise ValueError("reserve_ram_mb cannot be negative")
        if max_workers < 1:
            raise ValueError("max_workers must be at least 1")
        if poll_interval <= 0:
            raise ValueError("poll_interval must be greater than zero")

        self.reserve_ram_mb = float(reserve_ram_mb)
        self.max_workers = max_workers
        self.poll_interval = poll_interval

        available = psutil.virtual_memory().available / MB
        self.ram_budget_mb = (
            max(0.0, available - self.reserve_ram_mb)
            if ram_budget_mb is None
            else float(ram_budget_mb)
        )

        if self.ram_budget_mb < 0:
            raise ValueError("ram_budget_mb cannot be negative")

        self.tasks: list[_Task] = []

    def add_task(
        self,
        func: Callable,
        args: tuple = (),
        kwargs: Optional[dict] = None,
        megapixels: float = 0,
        ram_model: Any = None,
        save_path: Optional[Union[Path, str]] = None,
        name: Optional[str] = None,
    ) -> None:
        if megapixels <= 0:
            raise ValueError("megapixels must be greater than zero")
        if ram_model is None:
            raise ValueError("ram_model is required")

        if isinstance(save_path, str):
            save_path = Path(save_path)

        self.tasks.append(
            _Task(
                name=name or f"Task {len(self.tasks) + 1}",
                func=func,
                args=args,
                kwargs=kwargs or {},
                megapixels=float(megapixels),
                ram_model=ram_model,
                save_path=save_path,
            )
        )

    def _available_ram(self) -> float:
        return psutil.virtual_memory().available / MB

    def _estimate(self, task: _Task) -> float:
        return float(task.ram_model.estimate(task.megapixels))

    def _finish(
        self,
        future: Future,
        task: _Task,
        estimated_ram: float,
        fallback: bool,
    ) -> DispatchResult:
        try:
            execution = future.result()

            if not isinstance(execution, TaskExecution):
                raise TypeError(
                    f"{task.name}: task function must return TaskExecution"
                )

            peak = max(0.0, float(execution.peak_ram_mb))

            if peak > 0:
                task.ram_model.update(task.megapixels, peak)

                if task.save_path is not None:
                    task.save_path.parent.mkdir(parents=True, exist_ok=True)
                    task.ram_model.save(task.save_path)

            return DispatchResult(
                name=task.name,
                result=execution.result,
                fallback=fallback,
                estimated_ram_mb=estimated_ram,
                peak_ram_mb=peak,
            )

        except Exception as exc:
            return DispatchResult(
                name=task.name,
                error=exc,
                fallback=fallback,
                estimated_ram_mb=estimated_ram,
            )

    def run(self) -> list[DispatchResult]:
        pending = list(self.tasks)
        deferred: list[_Task] = []
        running: dict[Future, tuple[_Task, float]] = {}
        results: list[DispatchResult] = []
        reserved_ram = 0.0

        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:

            # Phase A: schedule every task that fits the normal RAM budget.
            while pending or running:
                launched = False

                for task in pending[:]:
                    estimate = self._estimate(task)

                    # These tasks cannot fit the configured budget even alone.
                    if estimate > self.ram_budget_mb:
                        deferred.append(task)
                        pending.remove(task)
                        continue

                    if len(running) >= self.max_workers:
                        break

                    if reserved_ram + estimate > self.ram_budget_mb:
                        continue

                    if self._available_ram() < self.reserve_ram_mb + estimate:
                        continue

                    future = executor.submit(
                        task.func, *task.args, **task.kwargs
                    )
                    running[future] = (task, estimate)
                    reserved_ram += estimate
                    pending.remove(task)
                    launched = True

                if running:
                    # Wait for a completion when nothing else can be launched.
                    done, _ = wait(
                        running,
                        timeout=self.poll_interval,
                        return_when=FIRST_COMPLETED,
                    )

                    for future in done:
                        task, estimate = running.pop(future)
                        reserved_ram -= estimate
                        results.append(
                            self._finish(future, task, estimate, False)
                        )

                elif pending and not launched:
                    # No conversion is running; wait for external RAM usage
                    # to fall rather than prematurely entering fallback.
                    time.sleep(self.poll_interval)

            # Phase B: oversized tasks, one at a time.
            for task in deferred:
                while self._available_ram() < self.reserve_ram_mb:
                    time.sleep(self.poll_interval)

                estimate = self._estimate(task)
                future = executor.submit(task.func, *task.args, **task.kwargs)
                execution_result = self._finish(
                    future, task, estimate, True
                )
                results.append(execution_result)

        self.tasks.clear()
        return results
