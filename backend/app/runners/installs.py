"""In-memory store of remote engine-install jobs (docs/worker-engines-api.md §2-3).

A job's whole life is one dispatch: `new()` → worker progress events → `finish()`.
Nothing is persisted — a backend restart drops the history, so the polling
endpoint answers 404 afterwards (`unknown_job` is never returned by the store).
The history is a ring: the newest `RING` jobs overall, kept for the UI's "what
just happened" view even after they finished — including the last failure, which
is the only place a worker's install error is visible once the panel closed.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

RING = 50

# Worker phases (WORKER_SPEC) — kept here so the route can validate defensively.
# `output` is one line of the installer's own output, streamed while it runs.
PHASES = ("checking", "installing", "verifying", "output", "done", "error")
MILESTONES = ("checking", "installing", "verifying", "done", "error")
# Job statuses the poll endpoint may report, in addition to the worker's own
# result statuses (succeeded|partial|failed|refused|cancelled|timeout).
OPEN_STATUSES = ("dispatched", "running")
FINAL_STATUSES = ("succeeded", "partial", "failed", "refused", "cancelled", "timeout")
FAILED_STATUSES = ("partial", "failed", "refused", "timeout", "unknown_job")

# How much of a chatty installer we keep: a `curl | sh` run can print thousands
# of lines. Milestones are never dropped — the tail of the output is what the
# user needs, so the oldest `output` lines go first.
PROGRESS_CAP = 600


def iso_now() -> str:
    return datetime.now(UTC).isoformat()


def trim_result(result: dict | None, text_cap: int = 4000,
                tail_cap: int = 2000) -> dict | None:
    """A worker result is heavy (a per-engine output tail). The views and the WS
    only need the reason and the end of the log."""
    if not isinstance(result, dict):
        return None
    out = dict(result)
    if isinstance(out.get("text"), str):
        out["text"] = out["text"][-text_cap:]
    entries = out.get("engines_out")
    if isinstance(entries, list):
        out["engines_out"] = [{**entry, "output_tail": str(entry.get("output_tail") or "")[-tail_cap:]}
                              for entry in entries if isinstance(entry, dict)]
    return out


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
    # The resolved per-engine specs (installer command included) the worker was
    # given — kept so the job record explains itself without the registry.
    specs: list[dict] = field(default_factory=list)

    @property
    def done(self) -> bool:
        return self.finished_at is not None

    @property
    def failed(self) -> bool:
        """The job did not install everything it was asked to."""
        return self.done and self.status in FAILED_STATUSES

    def error(self) -> str:
        """The reason a failed job failed — the worker's message, or the
        transport error the server recorded instead of one."""
        if self.result is None:
            return ""
        return str(self.result.get("error") or "")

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

    def last_out(self, progress_tail: int = 150, text_cap: int = 4000) -> dict:
        """`install_last` on the machine details: the finished job in full enough
        to explain itself without a second request — but trimmed, because the
        panel that opens with it is not the one that watched it run."""
        result = trim_result(self.result, text_cap=text_cap)
        return {
            "job_id": self.job_id,
            "runner_id": self.runner_id,
            "engines": list(self.engines),
            "version": self.version,
            "status": self.status,
            "error": self.error(),
            "progress": [dict(step) for step in self.progress[-progress_tail:]],
            "result": result,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


class InstallJobs:
    def __init__(self, ring: int = RING) -> None:
        self._ring = ring
        self._jobs: dict[str, InstallJob] = {}

    def new(self, runner_id: str, engines: list[str], version: str | None,
            timeout_s: float, specs: list[dict] | None = None) -> InstallJob:
        job = InstallJob(runner_id=runner_id, engines=list(engines),
                         version=version or "", timeout_s=timeout_s,
                         specs=[dict(spec) for spec in (specs or [])])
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

    def last_for(self, runner_id: str) -> InstallJob | None:
        """The newest finished job of `runner_id` — the panel's "what happened
        last time", so an error stays visible after the install window closed."""
        return next((job for job in reversed(list(self._jobs.values()))
                     if job.runner_id == runner_id and job.done), None)

    def last_status(self) -> dict[str, str]:
        """{runner_id: status} of the newest finished job — one chip per machine
        in the list, without shipping the whole log."""
        out: dict[str, str] = {}
        for job in self._jobs.values():            # dict order = oldest first
            if job.done:
                out[job.runner_id] = job.status
        return out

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
        self._trim(job)

    @staticmethod
    def _trim(job: InstallJob) -> None:
        """Keep the record bounded: drop the oldest streamed output first, the
        phase milestones last of all."""
        overflow = len(job.progress) - PROGRESS_CAP
        if overflow <= 0:
            return
        dropped = 0
        keep: list[dict] = []
        for step in job.progress:
            if dropped < overflow and step.get("phase") not in MILESTONES:
                dropped += 1
                continue
            keep.append(step)
        job.progress = keep

    def finish(self, job: InstallJob, result: dict | None, status: str) -> None:
        job.status = status
        job.result = result
        job.finished_at = iso_now()


install_jobs = InstallJobs()
