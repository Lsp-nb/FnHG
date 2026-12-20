"""Internal media service. Only trusted backend code may issue grants."""
import os
import re
import secrets
import stat
import threading
import time
from pathlib import Path

from hg_common import HGCoreError

CHUNK = 128 * 1024


def byte_range(header, size):
    if header is None:
        return 0, size
    match = re.fullmatch(r"bytes=([0-9]{0,20})-([0-9]{0,20})", header.strip())
    if not match or not size:
        raise ValueError
    left, right = match.groups()
    if left:
        start = int(left)
        stop = min(size, int(right) + 1) if right else size
    else:
        start, stop = max(0, size - int(right)), size
    if start >= stop:
        raise ValueError
    return start, stop


class MediaService:
    def __init__(self, root, slots=12, ttl=600):
        self.root = root
        self.ttl = ttl
        self.slots = threading.BoundedSemaphore(slots)
        self.lock = threading.Lock()
        self.grants = {}

    def cleanup(self):
        with self.lock:
            now = time.monotonic()
            self.grants = {k: v for k, v in self.grants.items() if v[0] > now}

    def grant(self, owner, completed_file):
        """Caller must verify the user and select a completed download."""
        path = Path(completed_file).resolve(strict=True)
        root = Path(self.root()).resolve(strict=True)
        info = path.stat()
        if (not owner or not path.is_relative_to(root) or path.suffix.lower() != ".mp4"
                or not stat.S_ISREG(info.st_mode)):
            raise PermissionError
        self.cleanup()
        with self.lock:
            if len(self.grants) >= 64:
                raise RuntimeError("播放会话已满")
            token = secrets.token_urlsafe(32)
            self.grants[token] = (time.monotonic() + self.ttl, owner, path, info)
            return token

    def serve(self, handler, owner, token):
        handler.close_connection = True
        if not self.slots.acquire(False):
            return handler.send_error(503)
        try:
            handler.connection.settimeout(15)
            with self.lock:
                grant = self.grants.get(token)
            if not grant or grant[0] <= time.monotonic() or grant[1] != owner:
                return handler.send_error(403)
            _, _, path, original = grant
            try:
                root = Path(self.root()).resolve(strict=True)
                if not path.resolve(strict=True).is_relative_to(root):
                    raise PermissionError
                stream = path.open("rb")
            except (OSError, RuntimeError, HGCoreError):
                return handler.send_error(403)
            with stream:
                info = os.fstat(stream.fileno())
                if not os.path.samestat(info, original) or info.st_size != original.st_size:
                    return handler.send_error(403)
                size = info.st_size
                header = handler.headers.get("Range")
                try:
                    start, stop = byte_range(header, size)
                except ValueError:
                    handler.send_response(416)
                    handler.send_header("Content-Range", f"bytes */{size}")
                    handler.send_header("Content-Length", "0")
                    handler.end_headers()
                    return
                # Renew only an existing, authorized grant. Never resurrect one
                # explicitly released while the file was being validated.
                with self.lock:
                    current = self.grants.get(token)
                    if current and current[1] == owner:
                        self.grants[token] = (time.monotonic() + self.ttl, *current[1:])
                handler.send_response(206 if header is not None else 200)
                if header is not None:
                    handler.send_header("Content-Range", f"bytes {start}-{stop-1}/{size}")
                handler.send_header("Accept-Ranges", "bytes")
                handler.send_header("Content-Type", "video/mp4")
                handler.send_header("Cache-Control", "private, no-store")
                handler.send_header("Content-Length", str(stop-start))
                handler.end_headers()
                if handler.command == "HEAD":
                    return
                stream.seek(start)
                while start < stop:
                    chunk = stream.read(min(CHUNK, stop-start))
                    if not chunk:
                        break
                    handler.wfile.write(chunk)
                    start += len(chunk)
        except OSError:
            handler.close_connection = True
        finally:
            self.slots.release()
