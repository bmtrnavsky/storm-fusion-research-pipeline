"""Run model calls side by side, in a fixed order, with a hard time limit."""

from __future__ import annotations

import contextvars
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait

DEFAULT_PARALLEL = 6
MAX_PARALLEL = 16


class CallTimeout(RuntimeError):
    code = "call_timeout"


DEFAULT_MINUTES = 20
JUDGE_SHARE = 0.25  # of the limit, kept back so the answers cannot use up the judge's time


class RunTimeout(RuntimeError):
    code = "run_timeout"


class Clock:
    """Time per stage, and one limit for the whole run."""

    def __init__(self, minutes=None):
        minutes = DEFAULT_MINUTES if minutes is None else minutes
        if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or not 0 < minutes <= 600:
            raise ValueError(f"max_minutes must be a number above 0 and up to 600, not {minutes!r}")
        self.limit = minutes * 60
        self.started = self._mark = time.monotonic()
        self.stages: dict[str, float] = {}
        self.doomed = False  # set when one answer has failed for good, so others stop retrying

    def done(self, stage: str) -> None:
        now = time.monotonic()
        self.stages[stage] = round(now - self._mark, 1)
        self._mark = now

    def allow(self, seconds: float, *, judge: bool = False) -> float:
        """Seconds this call may take, or RunTimeout when the run has none left."""
        limit = self.limit if judge else self.limit * (1 - JUDGE_SHARE)
        left = limit - (time.monotonic() - self.started)
        if left <= 0:
            raise RunTimeout(
                f"the run hit its {self.limit / 60:g} minute limit; the answers already paid for are kept. "
                "Raise max_minutes, or use fewer points of view or models"
            )
        return min(seconds, left)

    def report(self) -> dict:
        return {**self.stages, "total": round(time.monotonic() - self.started, 1), "limit": self.limit}


def check_parallel(value, answers: int = 0) -> int:
    """How many calls to run at once. Unset, a big panel runs wider, so it still fits the limit."""
    if value is None:
        return min(MAX_PARALLEL, max(DEFAULT_PARALLEL, -(-answers // 4)))
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_PARALLEL:
        raise ValueError(f"max_parallel must be a whole number from 1 to {MAX_PARALLEL}, not {value!r}")
    return value


def run_jobs(jobs: list, workers: int) -> None:
    """Run every job, then raise the first error in job order.

    Jobs store their own results, so whatever finished is kept. After a failure, calls
    already running finish and the ones still waiting are not started. Each job runs in a
    copy of the caller's context, because Hermes keeps the active profile there.
    """
    if not jobs:
        return
    errors: list = [None] * len(jobs)
    stop = threading.Event()

    def work(index, job):
        if stop.is_set():
            return
        try:
            job()
        except Exception as exc:  # re-raised below, in job order
            errors[index] = exc
            stop.set()

    pool = ThreadPoolExecutor(min(workers, len(jobs)))
    try:
        waiting = {pool.submit(contextvars.copy_context().run, work, i, job) for i, job in enumerate(jobs)}
        while waiting:  # short waits, because Windows cannot interrupt a long one
            waiting = wait(waiting, timeout=0.1).not_done
    except BaseException:  # Ctrl-C: start nothing else
        stop.set()
        pool.shutdown(wait=False, cancel_futures=True)
        raise
    pool.shutdown()
    for error in errors:
        if error is not None:
            raise error


def bounded(call, seconds: float):
    """``call()``, or CallTimeout after ``seconds``.

    A host may retry inside one call, so its own timeout is not a limit on the wait. The
    abandoned call cannot be cancelled; its answer is ignored if it ever arrives.
    """
    box: dict = {}

    def work():
        try:
            box["value"] = call()
        except Exception as exc:
            box["error"] = exc

    thread = threading.Thread(target=contextvars.copy_context().run, args=(work,), daemon=True)
    thread.start()
    thread.join(seconds)
    if "error" in box:
        raise box["error"]
    if "value" not in box:
        raise CallTimeout(f"no answer within {seconds:g} seconds")
    return box["value"]
