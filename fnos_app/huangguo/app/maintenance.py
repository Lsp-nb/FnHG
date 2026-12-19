"""Bound storage used by generated files, leaving user downloads untouched."""
import re
import time


def prune(directory, pattern, days, budget, keep=()):
    cutoff = time.time() - days * 86400
    entries = []
    for path in directory.iterdir():
        if not re.fullmatch(pattern, path.name) or path.name in keep or path.is_symlink():
            continue
        try:
            info = path.stat()
            entries.append((info.st_mtime, path, info.st_size))
        except OSError:
            continue
    for modified, path, size in sorted(entries, reverse=True):
        if modified >= cutoff and size <= budget:
            budget -= size
            continue
        try:
            if path.stat().st_mtime == modified:
                path.unlink()
        except OSError:
            continue


def maintain(state, cache, stop, log):
    tick = 0
    while not stop.is_set():
        try:
            if tick % 360 == 0:
                state.routes.launch("refresh")
            state.media.cleanup()
            state.playback.cleanup()
            if tick % 60 == 0:
                prune(cache, r"[0-9a-f]{64}\.(jpg|jpeg|png|gif|webp|bmp)", 30, 256 << 20)
                jobs = state.jobs
                with jobs.lock:
                    keep = {job.log_path.name for job in jobs.jobs.values()}
                prune(jobs.logs_dir, r"[0-9a-f]{12}\.log(\.1)?", 30, 32 << 20, keep)
        except OSError as exc:
            log("清理缓存失败: %s" % exc)
        tick += 1
        stop.wait(60)
