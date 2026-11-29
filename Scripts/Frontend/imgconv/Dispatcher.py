from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from typing import Optional, Callable, Any
from dataclasses import dataclass
import subprocess
import psutil
import time

from .RAM_model import RamModel

MB = 1048576


@dataclass
class TaskExecutionResult:
    """Return this from a task function so the dispatcher can learn its RAM usage."""

    result: Any
    peak_ram_bytes: int


@dataclass
class DispatchResult:
    name: str
    result: Any = (None,)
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


def RunMonitoredProcess(
    command, sample_interval: float = 0.1, **popen_kwargs
) -> tuple[subprocess.CompletedProcess, int]:
    """
    Run external process and sample the process-tree RAM usage

    returns (CompletedProcess, Peak_RAM_Bytes)

    The caller decides how it goes afterward
    """
    if sample_interval <= 0:
        raise ValueError("Sample interval must be greater than zero")

    popen_kwargs.pop("stdin", None)
    popen_kwargs.pop("stdout", None)
    popen_kwargs.pop("stderr", None)

    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        **popen_kwargs,
    )

    peak_ram = 0
    try:
        proc = psutil.Process(process.pid)  # Popen is probably a blocking process
    except psutil.NoSuchProcess:
        proc = None  # Process already exited; nothing left to sample

    while True:
        if proc is not None:
            try:
                # Sample the process including it's children
                processes = [proc, *proc.children(recursive=True)]
                ram = 0
                for child in processes:
                    try:
                        ram += child.memory_info().rss
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass

                peak_ram = max(peak_ram, ram)

            except (psutil.NoSuchProcess, psutil.AccessDenied):
                proc = None

        try:  # Loop until the process ended
            stdout, stderr = process.communicate(timeout=sample_interval)
            break
        except subprocess.TimeoutExpired:
            continue

    completed = subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
    return completed, peak_ram


class Dispatcher:
    """
    RAM-Aware Dispatcher

    Must be used together with RunMonitoredProcess()
    """

    def __init__(
        self,
        ram_model: RamModel,
        ram_budget_mb: Optional[float] = None,
        max_workers: int = 4,
        poll_interval: float = 0.25,
    ):
        if ram_budget_mb is None:
            ram_budget_mb = (
                psutil.virtual_memory().available * 0.75 / MB
            )  # Default max budget

        if ram_budget_mb < 0:
            raise ValueError("budget cannot be negative")
        if max_workers < 1:
            raise ValueError("max_workers must be at least 1")
        if poll_interval <= 0:
            raise ValueError("poll_interval must be greater than zero")

        self.ram_model = ram_model
        self.ram_budget_mb = ram_budget_mb
        self.max_workers = max_workers
        self.poll_interval = poll_interval
        self.task: list[_Task] = []

    def _avalible_ram_mb(self) -> float:
        return psutil.virtual_memory().available / MB

    def add_task(
        self,
        func: Callable,
        args: tuple = (),
        kwargs: Optional[dict] = None,
        megapixels: float = 0,
        name: str = None,
    ):
        if megapixels <= 0:
            raise ValueError("megapixels must be greater than zero")

        self.task.append(
            _Task(
                name=name or f"Task {len(self.task) + 1}",
                func=func,
                args=args,
                kwargs=kwargs or {},
                megapixels=megapixels,
            )
        )

    def _task_end(
        self, future: Future, task: _Task, estimated_ram: float, fallback: bool
    ):
        try:
            execution = future.result()

            if not isinstance(execution, TaskExecutionResult):
                raise TypeError("Task function must return TaskExecutionResult")

            peak_mb = max(0, execution.peak_ram_bytes) / MB

            # Update model (model works in MB)
            if peak_mb > 0:
                self.ram_model.update(task.megapixels, peak_mb)

            return DispatchResult(
                name=task.name,
                result=execution.result,
                error=None,
                estimated_ram_mb=estimated_ram,
                peak_ram_mb=peak_mb,
            )

        except Exception as e:
            return DispatchResult(
                name=task.name,
                error=e,
                fallback=fallback,
                estimated_ram_mb=estimated_ram,
            )

    def run(self) -> list[DispatchResult]:
        pending = self.task
        deferred: list[_Task] = []
        running: dict[Future, tuple[_Task, float]] = {}
        results: list[DispatchResult] = []
        reserved_ram = 0.0

        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            while pending or running:
                Lunched = False  # Flag

                # Task spawnning loop
                for task in pending[:]:
                    estimate = self.ram_model.estimate(task.megapixels)

                    # Taks that just don't fit in any case.
                    # If the estimator default value is used.
                    # There might be more deferred tasks than usual.
                    if estimate > self.ram_budget_mb:
                        deferred.append(task)
                        pending.remove(task)
                        continue

                    # Workers check
                    if len(running) > self.max_workers:
                        break

                    # Budget check
                    if reserved_ram + estimate > self.ram_budget_mb:
                        continue

                    # Does it actually fits NOW
                    if estimate > self._avalible_ram_mb():
                        continue

                    future = executor.submit(
                        task.func, *task.args, **task.kwargs
                    )  # Run the task
                    running[future] = (task, estimate)
                    reserved_ram += estimate
                    pending.remove(task)
                    Lunched = True

                # Wait for task to finish
                # Tasks are expected to return TaskExecutionResult
                if running:
                    done, not_done = wait(
                        running,
                        timeout=self.poll_interval,
                        return_when=FIRST_COMPLETED,
                    )

                    for future in done:
                        task, estimate = running.pop(future)
                        reserved_ram -= estimate
                        results.append(self._task_end(future, task, estimate, False))

                # Not enough RAM to lunch things that actually fits
                # This can cause infinite loop
                elif pending and not Lunched:
                    time.sleep(self.poll_interval)

            for task in deferred:
                # WARNING THIS DOESN'T CARE HOW MUCH RAM IS USED PER TASK
                estimate = self.ram_model.estimate(task.megapixels)
                future = executor.submit(task.func, *task.args, **task.kwargs)
                results.append(self._task_end(future, task, estimate, True))

        self.task.clear()
        return results
