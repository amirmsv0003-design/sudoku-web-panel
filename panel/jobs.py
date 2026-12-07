"""Tiny in-memory job runner for long operations (upgrade, WARP, uninstall)."""
from __future__ import annotations

import subprocess
import threading
import time
import traceback
import uuid
from collections import deque
from typing import Callable


class Job:
    def __init__(self, name: str) -> None:
        self.id = uuid.uuid4().hex[:12]
        self.name = name
        self.state = "queued"  # queued | running | done | failed
        self.log: deque[str] = deque(maxlen=600)
        self.created = time.time()
        self.started: float | None = None
        self.finished: float | None = None
        self.error = ""
        self.result: dict | None = None
        self.lock = threading.Lock()

    def append(self, line: str) -> None:
        with self.lock:
            for part in str(line).splitlines():
                self.log.append(part)

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "id": self.id,
                "name": self.name,
                "state": self.state,
                "log": list(self.log)[-120:],
                "error": self.error,
                "created": self.created,
                "started": self.started,
                "finished": self.finished,
                "result": self.result,
            }


class Jobs:
    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def recent(self) -> list[dict]:
        with self._lock:
            jobs = sorted(self._jobs.values(), key=lambda j: j.created, reverse=True)
        return [j.snapshot() for j in jobs[:10]]

    def submit(self, name: str, fn: Callable[[Job], dict | None]) -> Job:
        job = Job(name)
        with self._lock:
            self._jobs[job.id] = job
            # Keep the table small.
            if len(self._jobs) > 30:
                for jid, j in sorted(self._jobs.items(), key=lambda kv: kv[1].created)[:10]:
                    if j.state in ("done", "failed"):
                        self._jobs.pop(jid, None)

        def _run() -> None:
            job.state = "running"
            job.started = time.time()
            try:
                job.result = fn(job) or {}
                job.state = "done"
            except Exception as exc:  # noqa: BLE001
                job.state = "failed"
                job.error = str(exc)
                job.append(traceback.format_exc(limit=6))
            finally:
                job.finished = time.time()

        threading.Thread(target=_run, name=f"job-{name}", daemon=True).start()
        return job

    def run_cmd(
        self,
        job: Job,
        cmd: list[str],
        env: dict | None = None,
        timeout: int = 1800,
        cwd: str | None = None,
    ) -> int:
        """Run a command streaming its output into the job log."""
        import os

        full_env = dict(os.environ)
        full_env["PATH"] = (
            "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:"
            + full_env.get("PATH", "")
        )
        if env:
            full_env.update(env)
        job.append("$ " + " ".join(cmd))
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env=full_env,
            cwd=cwd,
            text=True,
            errors="replace",
            start_new_session=True,
        )
        deadline = time.time() + timeout
        assert proc.stdout is not None
        for line in proc.stdout:
            job.append(line.rstrip("\n"))
            if time.time() > deadline:
                proc.kill()
                job.append("[panel] timeout; killed")
                return 124
        proc.stdout.close()
        rc = proc.wait(timeout=30)
        job.append(f"[panel] exit code {rc}")
        return rc
