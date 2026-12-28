"""In-memory store of remote engine-install jobs (docs/worker-engines-api.md §2-3).

A job's whole life is one dispatch: `new()` → worker progress events → `finish()`.
Nothing is persisted — a backend restart drops the history, so the polling
endpoint answers 404 afterwards (`unknown_job` is never returned by the store).
The history is a ring: the newest `RING` jobs overall, kept for the UI's "what
just happened" view even after they finished.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

RING = 50

# Worker phases (WORKER_SPEC) — kept here so the route can validate defensively.
PHASES = ("checking", "installing", "verifying", "done", "error")
# Job statuses the poll endpoint may report, in addition to the worker's own
# result statuses (succeeded|partial|failed|refused|cancelled|timeout).
OPEN_STATUSES = ("dispatched", "running")
FINAL_STATUSES = ("succeeded", "partial", "failed", "refused", "cancelled", "timeout")


def iso_now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class InstallJob:
    runner_id: str
    engines: list[str]
    version: str
    timeout_s: float
    job_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    status: str = "dispatched"
    progress: list[dict] = field(default_factory=list)
    result: dict | None = None
    started_at: str = field(default_factory=iso_now)
    finished_at: str | None = None

    @property
    def done(self) -> bool:
        return self.finished_at is not None

    def out(self) -> dict:
        return {
            "job_id": self.job_id,
            "runner_id": self.runner_id,
            "engines": list(self.engines),
            "version": self.version,
            "status": self.status,
            "progress": [dict(step) for step in self.progress],
            "result": self.result,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


class InstallJobs:
    def __init__(self, ring: int = RING) -> None:
        self._ring = ring
        self._jobs: dict[str, InstallJob] = {}

    def new(self, runner_id: str, engines: list[str], version: str | None,
            timeout_s: float) -> InstallJob:
        job = InstallJob(runner_id=runner_id, engines=list(engines),
                         version=version or "", timeout_s=timeout_s)
        self._jobs[job.job_id] = job
        while len(self._jobs) > self._ring:        # oldest first — dict keeps order
            self._jobs.pop(next(iter(self._jobs)))
        return job

    def get(self, runner_id: str, job_id: str) -> InstallJob | None:
        job = self._jobs.get(job_id)
        return job if job is not None and job.runner_id == runner_id else None

    def progress_for(self, runner_id: str) -> InstallJob | None:
        """The job currently dispatched to `runner_id` (`install_in_progress`)."""
        return next((job for job in self._jobs.values()
                     if job.runner_id == runner_id and not job.done), None)

    def on_progress(self, job: InstallJob, event: dict) -> None:
        if job.done:
            return
        if job.status == "dispatched":
            job.status = "running"
        phase = event.get("phase")
        job.progress.append({
            "engine": str(event.get("engine") or ""),
            "phase": phase if phase in PHASES else str(phase or ""),
            "message": str(event.get("message") or "")[:2000],
            "at": str(event.get("at") or iso_now()),
        })

    def finish(self, job: InstallJob, result: dict | None, status: str) -> None:
        job.status = status
        job.result = result
        job.finished_at = iso_now()


install_jobs = InstallJobs()