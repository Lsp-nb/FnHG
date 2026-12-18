"""串行任务队列，重启后保留历史和可手动重试的任务参数。"""

import json
import threading
import time
import traceback
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import hg_core as core

ACTIVE = {"queued", "running", "cancelling"}
RETRYABLE = {"interrupted", "cancelled", "partial", "error"}
LABELS = {"done": "任务完成", "partial": "部分完成", "error": "任务失败",
          "interrupted": "任务中断", "cancelled": "任务已取消"}


class Job:
    def __init__(self, jid, kind, title, params, logs_dir):
        self.id = jid
        self.kind = kind
        self.title = title
        self.params = params
        self.status = "queued"
        self.progress = {"done": 0, "total": 0, "text": ""}
        self.error = ""
        self.result = None
        self.created_at = time.time()
        self.started_at = None
        self.finished_at = None
        self.cancel = threading.Event()
        self.logs = deque(maxlen=500)
        self.lock = threading.Lock()
        self.log_path = logs_dir / (jid + ".log")

    def log(self, msg):
        line = "[%s] %s" % (time.strftime("%H:%M:%S"), str(msg)[:8192])
        with self.lock:
            self.logs.append(line)
            try:
                if self.log_path.exists() and self.log_path.stat().st_size >= 1024 * 1024:
                    self.log_path.replace(self.log_path.with_suffix(".log.1"))
                with self.log_path.open("a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except OSError as exc:
                print("任务日志写入失败: %s" % exc, flush=True)

    def progress_cb(self, done, total, text=""):
        with self.lock:
            self.progress = {"done": int(done), "total": int(total), "text": text}

    def snapshot(self, include_logs=False):
        with self.lock:
            data = {
                "id": self.id, "kind": self.kind, "title": self.title,
                "status": self.status, "can_retry": self.status in RETRYABLE,
                "progress": dict(self.progress), "error": self.error, "result": self.result,
                "created_at": self.created_at, "started_at": self.started_at,
                "finished_at": self.finished_at,
            }
            if include_logs:
                data["logs"] = list(self.logs)
            return data


class JobManager:
    def __init__(self, state_dir, run_job):
        self.path = Path(state_dir) / "jobs.json"
        self.logs_dir = self.path.parent / "logs"
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.run_job = run_job
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.jobs = {}
        self.lock = threading.Lock()
        self.stopping = False
        self._restore()

    def _restore(self):
        if not self.path.is_file():
            return
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print("读取任务历史失败: %s" % exc, flush=True)
            return
        for row in rows if isinstance(rows, list) else []:
            try:
                jid = row["id"]
                if len(jid) != 12 or any(c not in "0123456789abcdef" for c in jid):
                    continue
                job = Job(jid, row["kind"], row["title"], row["params"], self.logs_dir)
                for key in ("created_at", "started_at", "finished_at", "status", "progress", "result", "error"):
                    setattr(job, key, row[key])
                if not isinstance(job.progress, dict) or not isinstance(job.params, dict):
                    continue
                if job.status in ACTIVE:
                    job.status = "interrupted"
                    job.finished_at = time.time()
                    job.error = "应用重启，任务已中断，可手动重试"
                self.jobs[jid] = job
                if job.log_path.is_file():
                    with job.log_path.open("rb") as f:
                        f.seek(max(0, job.log_path.stat().st_size - 65536))
                        job.logs.extend(f.read().decode("utf-8", "replace").splitlines())
            except (OSError, ValueError, TypeError, KeyError) as exc:
                print("读取单条任务记录失败: %s" % exc, flush=True)

    def _save_locked(self):
        finished = [j for j in self.jobs.values() if j.status not in ACTIVE]
        for job in finished[:-50]:
            del self.jobs[job.id]
        try:
            self._write_history(self.jobs)
        except OSError as exc:
            print("保存任务历史失败: %s" % exc, flush=True)

    def _write_history(self, jobs):
        rows = [dict(job.snapshot(), params=job.params) for job in jobs.values()]
        core._atomic_write(self.path, json.dumps(rows, ensure_ascii=False).encode("utf-8"))

    def remove_history(self, ids):
        if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
            raise core.HGCoreError("请指定要删除的任务记录")
        with self.lock:
            selected = [self.jobs[i] for i in dict.fromkeys(ids) if i in self.jobs]
            if any(job.status not in LABELS for job in selected):
                raise core.HGCoreError("只能删除已结束的任务记录")
            if not selected:
                raise core.HGCoreError("记录已不存在，请刷新列表")
            remaining = self.jobs.copy()
            for job in selected:
                del remaining[job.id]
            try:
                self._write_history(remaining)
            except OSError as exc:
                raise core.HGCoreError("删除失败，无法保存任务历史") from exc
            self.jobs = remaining
        failed = 0
        for job in selected:
            for path in (job.log_path, job.log_path.with_suffix(".log.1")):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    failed += 1
        return {"removed": [job.id for job in selected], "log_errors": failed}

    def submit(self, kind, title, params):
        with self.lock:
            if self.stopping:
                raise core.HGCoreError("应用正在停止")
            for other in self.jobs.values():
                if other.status in ACTIVE and other.kind == kind and (kind == "sync" or other.params == params):
                    raise core.HGCoreError("相同任务正在执行或排队")
            job = Job(uuid.uuid4().hex[:12], kind, title, params, self.logs_dir)
            self.jobs[job.id] = job
            self._save_locked()
            self.executor.submit(self._run, job)
            return job

    def _run(self, job):
        with self.lock:
            if self.stopping or job.cancel.is_set():
                return
            with job.lock:
                job.status = "running"
                job.started_at = time.time()
        job.log("任务开始")
        result, error, status = None, "", "done"
        try:
            result = self.run_job(job)
            if result.get("ok") is False or result.get("failed"):
                succeeded = result.get("downloaded") or result.get("skipped") or result.get("partial")
                status = "partial" if succeeded else "error"
                error = result.get("error") or ("失败 %d 项，请查看日志" % result.get("failed", 0))
        except core.Cancelled:
            status = "cancelled"
        except Exception as exc:
            status, error = "error", str(exc)
            if not isinstance(exc, core.HGCoreError):
                job.log(traceback.format_exc())
        with self.lock:
            with job.lock:
                if job.cancel.is_set():
                    status = "interrupted" if self.stopping else "cancelled"
                    error = "应用停止，任务已中断" if self.stopping else ""
                job.status, job.error, job.result = status, error, result
                job.finished_at = time.time()
            job.log(LABELS[status] + (": " + error if error else ""))
            self._save_locked()

    def cancel(self, job):
        with self.lock:
            with job.lock:
                if job.status not in ("queued", "running"):
                    return
                job.cancel.set()
                if job.status == "queued":
                    job.status = "cancelled"
                    job.finished_at = time.time()
                else:
                    job.status = "cancelling"
            job.log("排队任务已取消" if job.status == "cancelled" else "收到取消请求")
            self._save_locked()

    def shutdown(self):
        with self.lock:
            self.stopping = True
            for job in self.jobs.values():
                with job.lock:
                    if job.status in ACTIVE:
                        job.cancel.set()
                        job.status = "interrupted"
                        job.error = "应用停止，任务已中断"
                        job.finished_at = time.time()
            self._save_locked()
        self.executor.shutdown(wait=True, cancel_futures=True)

    def get(self, jid):
        with self.lock:
            return self.jobs.get(jid)

    def list(self, limit=20):
        with self.lock:
            jobs = list(reversed(self.jobs.values()))
            active = [j for j in reversed(jobs) if j.status in ACTIVE]
            history = [j for j in jobs if j.status not in ACTIVE]
            return active + (history if limit is None else history[:max(0, limit - len(active))])
