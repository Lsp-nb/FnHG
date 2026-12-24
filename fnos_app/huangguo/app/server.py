#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""飞牛黄果 fnOS 应用后端（标准库 HTTP 服务）。"""

import gzip
import hashlib
import json
import mimetypes
import os
import re
import secrets
import signal
import threading
import time
import traceback
from collections import OrderedDict
from concurrent.futures import Future
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import ThreadingMixIn
from urllib.parse import parse_qs, unquote, urlparse

try:
    from socketserver import UnixStreamServer
except ImportError:
    UnixStreamServer = None

import hg_core as core
from hg_site import IMAGE_HOSTS, known_image_host
from personal import Personal, SECTIONS
from jobs import JobManager
from media import MediaService
from routes import Routes
from playback import Playback, downloaded, local_series, local_cover, cover_names
from maintenance import maintain

APP_DIR = Path(os.environ.get("APP_DIR") or Path(__file__).resolve().parent)
STATE_DIR = Path(os.environ.get("STATE_DIR") or (APP_DIR / "state"))
DOWNLOAD_DIR = Path(os.environ.get("DOWNLOAD_DIR") or (STATE_DIR / "downloads"))
GATEWAY_PREFIX = (os.environ.get("GATEWAY_PREFIX") or "/app/huangguo").rstrip("/")
SOCKET_PATH = os.environ.get("SOCKET_PATH") or ""
PORT = int(os.environ.get("PORT") or 0)
WWW_DIR = APP_DIR / "www"
VERSION = "0.1.4"
VERSION_LABEL = "正式版"
# Operations open to a signed-in non-administrator. All NAS operations are
# administrator-only even if the desktop entry is visible to all users.
VIEWER_GET = frozenset({"/api/health", "/api/status", "/api/home", "/api/rank", "/api/catalog",
                        "/api/search", "/api/topics", "/api/topic", "/api/module", "/api/recent",
                        "/api/detail", "/api/post", "/api/image"})
PLAYBACK_POST = frozenset({"/api/play", "/api/post-play", "/api/release"})

STATE_DIR.mkdir(parents=True, exist_ok=True)
DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
CACHE_DIR = STATE_DIR / "cache" / "images"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
}


def server_log(msg):
    print("[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)


def browser_scope(directory):
    """Keep a stable namespace across upgrades. A clean install gets a new one."""
    path = directory / "browser.id"
    if not path.exists():
        legacy = any((directory / f).is_file() for f in
                     ("config.json", "routes.json", "jobs.json", "upgrade.log", "library.json"))
        core._atomic_write(path, b"legacy" if legacy else secrets.token_hex(16).encode("ascii"))
    value = path.read_bytes()
    return "legacy" if value == b"legacy" else hashlib.sha256(value).hexdigest()[:32]


class AppState:
    def __init__(self):
        self.browser_scope = browser_scope(STATE_DIR)
        self.settings = core.Settings(STATE_DIR, DOWNLOAD_DIR)
        self.personal = Personal(STATE_DIR)
        self.media = MediaService(lambda: self.settings.output_root(create=False))
        self.playback = Playback(self, STATE_DIR / "media_hosts.txt")
        self.library = core.Library(STATE_DIR, log=server_log)
        self.routes = Routes(self, STATE_DIR / "routes.json")
        self.client = None
        self.client_error = "正在连接站点..."
        self._client_lock = threading.Lock()
        self.ffmpeg = core.find_ffmpeg(self.settings)
        self._retry_at = 0
        self.jobs = JobManager(STATE_DIR, self.run_job)
        threading.Thread(target=self.reset_client, daemon=True).start()

    def run_job(self, job):
        params = job.params
        client = self.get_client()
        if job.cancel.is_set():
            raise core.Cancelled()
        if job.kind == "sync":
            return self.library.sync(client, **params, log=job.log, cancel=job.cancel,
                                     workers=self.settings.data["workers"], progress=job.progress_cb)
        downloader = core.Downloader(client, self.settings, STATE_DIR, log=job.log,
                                     progress=job.progress_cb, cancel=job.cancel)
        if job.kind == "download":
            return downloader.download_series(**params)
        if job.kind == "post":
            return downloader.download_post(**params)
        raise core.HGCoreError("未知任务类型")

    def use_site(self, url, expected_base):
        with self._client_lock:
            if self.settings.data.get("base") != expected_base:
                return
            if self.client is None or self.client.base != url:
                client = core.SiteClient(self.settings, log=server_log)
                client.routes = self.routes
                client.base = url
                client._http = client._new_http(url)
                client.detected = True
                self.client = client
                self.client_error = ""
                with self.routes.lock:
                    self.routes.video = {}
            self.routes.remember(url)

    def reset_client(self, force=False):
        # Publish a provisional client before probing the remote mirrors. The
        # first page request can then proceed immediately instead of waiting
        # for a serial route probe to finish under this lock.
        with self._client_lock:
            if not force and (self.client is not None or time.monotonic() < self._retry_at):
                return
            try:
                client = core.SiteClient(self.settings, log=server_log)
                client.routes = self.routes
                self.client = client
                self.client_error = "正在连接站点..."
            except Exception as e:
                self.client = None
                self.client_error = str(e)
                self._retry_at = time.monotonic() + 10
                server_log("站点连接失败: %s" % e)
                return
        try:
            client.detect_base()
        except Exception as e:
            with self._client_lock:
                if self.client is client:
                    self.client = None
                    self.client_error = str(e)
                    self._retry_at = time.monotonic() + 10
            server_log("站点连接失败: %s" % e)
        else:
            with self._client_lock:
                if self.client is client:
                    self.client_error = ""
        self.ffmpeg = core.find_ffmpeg(self.settings)

    def get_client(self):
        client = self.client
        if client is None:
            self.reset_client()
            client = self.client
        if client is None:
            raise core.HGCoreError(self.client_error or "站点未连接")
        return client

    def status(self):
        client = self.client
        output_error = ""
        try:
            output_dir = str(self.settings.output_root(create=False))
        except (OSError, ValueError, RuntimeError, core.HGCoreError) as exc:
            output_dir = ""
            output_error = str(exc)
        return {
            "version": VERSION,
            "version_label": VERSION_LABEL,
            "routes": self.routes.status(),
            "site": client.base if client else self.settings.data.get("base"),
            "last_browse": getattr(client, "last_browse", ""),
            "site_error": self.client_error,
            "proxy_count": len(self.settings.proxy_urls()),
            "download_dir": str(self.settings.default_download_dir),
            "accessible_paths": [str(p) for p in self.settings.accessible_paths],
            "allowed_roots": [str(p) for p in self.settings.allowed_roots()],
            "output_dir": output_dir,
            "output_error": output_error,
            "ffmpeg": self.ffmpeg,
            "library": self.library.stats(),
            "jobs": [{"status": j.status} for j in self.jobs.list(0)],
        }

    def download_records(self):
        p = STATE_DIR / "download_records.json"
        try:
            if p.exists():
                return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
        return {}


class AppHandler(BaseHTTPRequestHandler):
    state = None
    timeout = 30
    protocol_version = "HTTP/1.1"

    def log_request(self, code="-", size="-"):
        # Do not log background polls, search queries or signed image URLs.
        if isinstance(code, int) and code >= 400:
            self.log_message("%s %s HTTP %s", self.command, self.path.split("?", 1)[0], code)

    def log_message(self, fmt, *args):
        if "/api/media/" in getattr(self, "path", "") or "/api/hls/" in getattr(self, "path", ""):
            return
        server_log("%s - %s" % (self.address_string(), fmt % args))

    def address_string(self):
        try:
            return str(self.client_address[0])
        except Exception:
            return "unix"

    def viewer(self):
        if not SOCKET_PATH:
            return "loopback"
        uid = self.headers.get("X-Trim-Userid", "")
        return uid if uid.isascii() and uid.isdecimal() else ""

    def is_admin(self):
        # Local development is bound to loopback. Gateway identities and roles
        # are supplied by fnOS, never by a request body or a browser preference.
        return not SOCKET_PATH or (bool(self.viewer()) and self.headers.get("X-Trim-Isadmin", "").lower() == "true")

    def admin_required(self):
        return self.send_json({"ok": False, "error": "仅飞牛管理员可执行此操作"}, 403)

    def do_HEAD(self):
        if "/api/media/" in self.path or "/api/hls/" in self.path:
            return self.do_GET()
        self.send_error(405)

    def do_GET(self):
        try:
            parsed = urlparse(self.path)
            raw_path = unquote(parsed.path)
            # The fnOS desktop opens the bare prefix in an iframe. Serve it
            # directly so the gateway need not redirect a newly opened tab.
            path = raw_path
            if path == GATEWAY_PREFIX or path.startswith(GATEWAY_PREFIX + "/"):
                path = path[len(GATEWAY_PREFIX):] or "/"
            if path.startswith("/api/"):
                return self.api_get(path, parse_qs(parsed.query))
            query = parse_qs(parsed.query)
            versioned = bool(query.get("rev") or (query.get("v") and path in (
                "/artplayer.min.js", "/hls.min.js", "/trim-app.mjs", "/mediabunny.min.mjs")))
            if path in ("/", "/index.html"):
                return self.serve_static("index.html", versioned=False)
            if path in ("/fn-access.js", "/fn-callback.html", "/fn-callback.js", "/trim-app.mjs", "/style.css", "/browse.css", "/catalog.css", "/state.js", "/orientation.js", "/artplayer.min.js", "/art-bridge.js", "/cinema.css", "/player.js", "/inline.js", "/mediabunny.min.mjs", "/hls.min.js", "/app.js", "/favicon.ico", "/fruit.svg"):
                return self.serve_static(path.lstrip("/"), versioned=versioned)
            return self.serve_static("index.html", versioned=False)
        except Exception:
            server_log("GET error: %s" % traceback.format_exc())
            self.send_json({"ok": False, "error": "服务器内部错误"}, 500)

    def do_POST(self):
        try:
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            if path == GATEWAY_PREFIX or path.startswith(GATEWAY_PREFIX + "/"):
                path = path[len(GATEWAY_PREFIX):] or "/"
            if not path.startswith("/api/"):
                return self.send_json({"ok": False, "error": "not found"}, 404)
            if not self.viewer():
                self.close_connection = True
                return self.send_json({"ok": False, "error": "需要飞牛网关登录"}, 403)
            if self.headers.get_content_type() != "application/json":
                self.close_connection = True
                return self.send_json({"ok": False, "error": "请使用 JSON 请求"}, 415)
            body = self.read_json()
            return self.api_post(path, body)
        except core.HGCoreError as e:
            self.send_json({"ok": False, "error": str(e)}, 400)
        except Exception:
            server_log("POST error: %s" % traceback.format_exc())
            self.send_json({"ok": False, "error": "服务器内部错误"}, 500)

    # ---------- helpers ----------
    def read_json(self):
        sizes = self.headers.get_all("Content-Length", [])
        if (self.headers.get("Transfer-Encoding") or len(sizes) != 1 or
                len(sizes[0]) > 10 or not sizes[0].isascii() or not sizes[0].isdecimal()):
            self.close_connection = True
            raise core.HGCoreError("请求长度无效")
        length = int(sizes[0])
        if length > 1024 * 1024:
            self.close_connection = True
            raise core.HGCoreError("请求体过大")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            value = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            raise core.HGCoreError("JSON 格式无效")
        if not isinstance(value, dict):
            raise core.HGCoreError("请求必须为 JSON 对象")
        return value

    def send_json(self, obj, status=200, compress=False):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if compress and len(data) > 2048 and "gzip" in self.headers.get("Accept-Encoding", "").lower():
            data = gzip.compress(data, compresslevel=1)
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def send_bytes(self, data, content_type, status=200, cache=True):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "private, max-age=86400" if cache else "no-store")
        self.end_headers()
        self.wfile.write(data)

    _static_lock = threading.Lock()
    _static_cache = {}
    _COMPRESSIBLE = frozenset({".js", ".mjs", ".css", ".svg", ".json"})

    def _cached_static(self, target):
        info = target.stat()
        sig = (info.st_mtime_ns, info.st_size)
        with self._static_lock:
            entry = self._static_cache.get(target)
            if entry and entry[0] == sig:
                return entry[1], entry[2], entry[3]
        raw = target.read_bytes()
        etag = '"%s"' % hashlib.sha256(raw).hexdigest()[:16]
        gz = gzip.compress(raw, compresslevel=6) if (
            target.suffix.lower() in self._COMPRESSIBLE and len(raw) >= 1024) else None
        if gz is not None and len(gz) >= len(raw):
            gz = None
        with self._static_lock:
            self._static_cache[target] = (sig, raw, gz, etag)
        return raw, gz, etag

    def serve_static(self, rel, versioned=False):
        rel = rel.replace("\\", "/").lstrip("/")
        target = (WWW_DIR / rel).resolve()
        try:
            if WWW_DIR.resolve() not in target.parents and target != WWW_DIR.resolve():
                return self.send_json({"ok": False, "error": "forbidden"}, 403)
        except Exception:
            return self.send_json({"ok": False, "error": "forbidden"}, 403)
        if not target.is_file():
            target = WWW_DIR / "index.html"
        ctype = CONTENT_TYPES.get(target.suffix.lower()) or mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if target.name == "index.html":
            try:
                data = target.read_bytes()
            except Exception:
                return self.send_json({"ok": False, "error": "not found"}, 404)
            data = data.replace(b"__HG_BROWSER_SCOPE__", self.state.browser_scope.encode("ascii"))
            role = b"admin" if self.is_admin() else b"viewer"
            data = data.replace(b"__HG_ROLE__", role)
            return self.send_bytes(data, ctype, cache=False)
        try:
            raw, gz, etag = self._cached_static(target)
        except Exception:
            return self.send_json({"ok": False, "error": "not found"}, 404)
        cache_control = "public, max-age=31536000, immutable" if versioned else "no-cache"
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", cache_control)
            self.end_headers()
            return
        use_gz = gz is not None and "gzip" in (self.headers.get("Accept-Encoding") or "").lower()
        body = gz if use_gz else raw
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", cache_control)
        if gz is not None:
            self.send_header("Vary", "Accept-Encoding")
        if use_gz:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    _image_lock = threading.Lock()
    _pending_images = {}
    _catalog_images = OrderedDict()

    def send_catalog(self, payload, **kwargs):
        # Remember exact upstream covers, never URLs from personal records or
        # viewer input. A new CDN gets no general-purpose proxy access.
        def covers(item):
            if isinstance(item, list):
                for child in item:
                    yield from covers(child)
            elif isinstance(item, dict):
                for key in ("cover", "banner", "mobile_banner"):
                    value = item.get(key)
                    if isinstance(value, str) and value.startswith("https://"):
                        yield value
                for key in ("featured", "sections", "items"):
                    yield from covers(item.get(key))

        with self._image_lock:
            for url in covers(payload["data"]):
                digest = hashlib.sha256(url.encode("utf8")).digest()
                self._catalog_images[digest] = None
                self._catalog_images.move_to_end(digest)
                if len(self._catalog_images) > 4096:
                    self._catalog_images.popitem(last=False)
        return self.send_json(payload, **kwargs)

    @staticmethod
    def image_cache_path(url):
        h = hashlib.sha256(url.encode("utf-8")).hexdigest()
        for ext in ("jpg", "png", "webp", "gif", "jpeg", "bmp"):
            path = CACHE_DIR / (h + "." + ext)
            if path.is_file():
                return path
        return CACHE_DIR / (h + ".bin")

    def handle_image(self, url):
        if not url:
            raise core.HGCoreError("缺少 url")
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or parsed.username is not None or parsed.password is not None:
            raise core.HGCoreError("图片 URL 无效")
        try:
            port = parsed.port
        except ValueError:
            raise core.HGCoreError("图片 URL 无效")
        if port not in (None, 80, 443):
            raise core.HGCoreError("图片 URL 无效")
        host = (parsed.hostname or "").lower()
        secure = parsed.scheme == "https" and port in (None, 443)
        if not known_image_host(host, https=secure):
            with self._image_lock:
                issued = hashlib.sha256(url.encode("utf8")).digest() in self._catalog_images
            if (not issued or not host or not secure or parsed.netloc.lower() not in (host, host + ":443")
                    or "\\" in url or any(c in url for c in "\r\n\t")):
                raise core.HGCoreError("图片域名不在白名单")
        # Only the catalogue CDN's expiring signature is independent of content.
        # Keep the original signed URL for network requests and legacy cache hits.
        key = url
        if (parsed.scheme == "https" and parsed.netloc in IMAGE_HOSTS
                and parsed.path.startswith("/upload_01/") and not parsed.params
                and re.fullmatch(r"auth_key=[0-9]{10}-[0-9]+-[0-9]+-[a-fA-F0-9]{32}", parsed.query)):
            key = parsed._replace(query="", fragment="").geturl()
        with self._image_lock:
            pending = self._pending_images.get(key)
            owner = pending is None
            if owner:
                self._pending_images[key] = pending = Future()
        if owner:
            try:
                pending.set_result(self.load_image(url, key))
            except Exception as exc:
                pending.set_exception(exc)
            finally:
                with self._image_lock:
                    self._pending_images.pop(key, None)
        data, ext = pending.result()
        return self.send_bytes(data, CONTENT_TYPES["." + ext])

    def load_image(self, url, key):
        cache_path = self.image_cache_path(key)
        source = cache_path
        if source.suffix == ".bin" and key != url:
            source = self.image_cache_path(url)
        try:
            cached = source.read_bytes()
        except OSError:
            cached = b""
        ext = core.image_ext(cached)
        if ext == "jpg" and b"\xff\xd9" not in cached:
            ext = ""
        if ext and source == cache_path:
            return cached, ext
        if ext:
            data = cached
        else:
            data, ext = self.state.get_client().image_bytes(url, preview=True)
            if ext == "jpg" and b"\xff\xd9" not in data:
                raise core.HGCoreError("图片数据不完整")
        out = CACHE_DIR / (cache_path.stem + "." + ext)
        try:
            core._atomic_write(out, data)
        except OSError:
            pass
        return data, ext

    @staticmethod
    def _int_param(value, name="参数", default=None):
        if value in (None, ""):
            if default is not None:
                return default
            raise core.HGCoreError("缺少" + name)
        try:
            if isinstance(value, bool):
                raise ValueError
            return int(value)
        except (TypeError, ValueError):
            raise core.HGCoreError("无效的" + name)

    @staticmethod
    def _float_param(value, name="参数", default=0.0):
        if value in (None, ""):
            return default
        try:
            if isinstance(value, bool):
                raise ValueError
            return float(value)
        except (TypeError, ValueError):
            raise core.HGCoreError("无效的" + name)

    # ---------- GET ----------
    def api_get(self, path, query):
        state = self.state
        try:
            owner = self.viewer()
            if path != "/api/health" and not owner:
                return self.send_json({"ok": False, "error": "需要飞牛网关登录"}, 403)
            if path == '/api/personal/resumes':
                return self.send_json({'ok': True, 'data': state.personal.resumes(owner)})
            if path.startswith('/api/personal/') and path.removeprefix('/api/personal/') in SECTIONS:
                page = (query.get('page') or ['1'])[0]
                if not page.isdecimal() or len(page) > 8:
                    raise core.HGCoreError('无效的页码')
                q = (query.get('q') or [''])[0]
                data = state.personal.listing(owner, path.split('/')[-1], int(page), q)
                return self.send_json({'ok': True, 'data': data})
            admin = self.is_admin()
            if not admin and path not in VIEWER_GET and not path.startswith("/api/hls/"):
                return self.admin_required()
            if path.startswith(("/api/media/", "/api/hls/")):
                parts = path.split("/")
                if parts[2] == "media" and len(parts) == 4:
                    return state.media.serve(self, owner, parts[3])
                if parts[2] == "hls" and len(parts) == 5:
                    return state.playback.serve(self, owner, *parts[3:])
                return self.send_error(404)
            if path == "/api/health":
                return self.send_json({"ok": True, "data": {"version": VERSION, "prefix": GATEWAY_PREFIX}})
            if path == "/api/status":
                data = state.status() if admin else {"version": VERSION, "version_label": VERSION_LABEL}
                data["is_admin"] = admin
                if admin:
                    data["setup_storage"] = (STATE_DIR / ".choose-download-dir").is_dir()
                return self.send_json({"ok": True, "data": data})
            if path in ("/api/settings", "/api/storage"):
                settings = state.settings
                with settings.lock:
                    access = settings.refresh_access_info()
                    if path == "/api/settings":
                        data = settings.public()
                    else:
                        data = {"allowed_roots": [str(p) for p in settings.allowed_roots()],
                                "download_dir": str(settings.default_download_dir)}
                    data.update(access)
                return self.send_json({"ok": True, "data": data})
            if path == "/api/home":
                refresh = "no-cache" in self.headers.get("Cache-Control", "").lower()
                return self.send_catalog({"ok": True, "data": state.get_client().cached_home(refresh)}, compress=True)
            if path == "/api/rank":
                typ = (query.get("type") or ["hot"])[0]
                return self.send_catalog({"ok": True, "data": state.get_client().rank(typ)})
            if path in ("/api/catalog", "/api/search", "/api/topics", "/api/topic"):
                def param(name, default=""):
                    return (query.get(name) or [default])[0]
                key = param("key") if path == "/api/catalog" else path.rsplit("/", 1)[1]
                items, pg = state.get_client().catalog_page(
                    key, self._int_param(param("page", "1"), "页码", 1), param("view"), param("slug"), param("q"))
                if path in ("/api/topics", "/api/topic"):
                    return self.send_catalog({"ok": True, "data": items, "pagination": pg}, compress=True)
                return self.send_catalog({"ok": True, "data": {"items": items, "pagination": pg}}, compress=True)
            if path == "/api/module":
                key = (query.get("key") or ["duanju"])[0]
                if key not in core.MODULES:
                    raise core.HGCoreError("未知模块")
                page = self._int_param((query.get("page") or ["1"])[0], "页码", 1)
                sort = "new" if query.get("sort") == ["new"] else None
                items, pg = state.get_client().module_page(key, page, sort=sort)
                return self.send_catalog({"ok": True, "data": {"items": items, "pagination": pg}})
            if path == "/api/recent":
                limit = self._int_param((query.get("limit") or ["50"])[0], "数量限制", 50)
                return self.send_catalog({"ok": True, "data": state.get_client().recent(limit)})
            if path == "/api/local-cover":
                try:
                    result = local_cover(state.settings.output_root(create=False),
                                         query.get("id", [""])[0], query.get("folder", [""])[0])
                except (OSError, ValueError, core.HGCoreError):
                    result = None
                if not result:
                    return self.send_json({"ok": False, "error": "没有可用的本地封面"}, 404)
                return self.send_bytes(*result, cache=False)
            if path == "/api/downloaded":
                return self.send_json({"ok": True, "data": local_series(state.settings.output_root(create=False))})
            if path == "/api/detail":
                sid = self._int_param((query.get("id") or ["0"])[0], "作品编号", 0)
                try:
                    local = downloaded(state.settings.output_root(create=False), sid) if admin else {}
                except (core.HGCoreError, OSError):
                    local = {}
                try:
                    if local and query.get("disk") == ["1"]:
                        raise core.HGCoreError("本地播放")
                    detail = state.get_client().series(sid)
                except (core.HGCoreError, OSError):
                    if not local:
                        raise
                    detail = {"id": sid, "title": next(iter(local.values())).parent.name,
                              "episodes": sorted(local), "total": max(local)}
                detail = dict(detail, local=sorted(local), personal=state.personal.state(owner, "video", sid))
                if not admin:
                    detail.pop("cover_folder", None)
                for folder in dict.fromkeys(p.parent for p in local.values()):
                    try:
                        if cover_names(folder):
                            detail["cover_folder"] = folder.name
                            break
                    except OSError:
                        continue
                return self.send_catalog({"ok": True, "data": detail})
            if path == "/api/post":
                pid = self._int_param((query.get("id") or ["0"])[0], "文章编号", 0)
                post = dict(state.get_client().post(pid))
                post.pop("video_url", None)
                post["personal"] = state.personal.state(owner, "post", pid)
                return self.send_catalog({"ok": True, "data": post})
            if path == "/api/library":
                q = (query.get("q") or [""])[0]
                module = (query.get("module") or [""])[0] or None
                min_score = self._float_param((query.get("min_score") or ["0"])[0], "最低评分", 0.0)
                limit = self._int_param((query.get("limit") or ["100"])[0], "数量限制", 100)
                return self.send_json({"ok": True, "data": {
                    "items": state.library.search(q, module, min_score, limit),
                    "stats": state.library.stats(),
                }})
            if path == "/api/records":
                return self.send_json({"ok": True, "data": state.download_records()})
            if path == "/api/jobs":
                return self.send_json({"ok": True, "data": [j.snapshot() for j in state.jobs.list(limit=None)]})
            if path.startswith("/api/jobs/"):
                jid = path.split("/")[-1]
                job = state.jobs.get(jid)
                if not job:
                    raise core.HGCoreError("任务不存在")
                return self.send_json({"ok": True, "data": job.snapshot(include_logs=True)})
            if path == "/api/image":
                url = (query.get("url") or [""])[0]
                return self.handle_image(url)
            return self.send_json({"ok": False, "error": "not found"}, 404)
        except core.HGCoreError as e:
            self.send_json({"ok": False, "error": str(e)}, 400)
        except Exception:
            server_log("GET %s error: %s" % (path, traceback.format_exc()))
            self.send_json({"ok": False, "error": "服务器内部错误"}, 500)

    @staticmethod
    def complete_storage_setup():
        try:
            (STATE_DIR / ".choose-download-dir").rmdir()
        except FileNotFoundError:
            pass

    # ---------- POST ----------
    def api_post(self, path, body):
        state = self.state
        try:
            if path == "/api/open":
                if not self.viewer() or self.headers.get_content_type() != "application/json":
                    return self.send_json({"ok": False, "error": "需要飞牛网关登录"}, 403)
                # Every viewer may start the fixed check, without access to route
                # settings, site addresses or administrative actions.
                state.routes.on_open()
                return self.send_json({"ok": True, "data": True})
            if path.startswith('/api/personal/'):
                data = state.personal.change(self.viewer(), path.removeprefix('/api/personal/'), body)
                return self.send_json({'ok': True, 'data': data})
            admin = self.is_admin()
            if not admin and path not in PLAYBACK_POST:
                return self.admin_required()
            if path in PLAYBACK_POST:
                owner = self.viewer()
                if not owner or self.headers.get_content_type() != "application/json":
                    return self.send_json({"ok": False, "error": "需要飞牛网关登录"}, 403)
                if path == "/api/release":
                    state.playback.release(owner, str(body.get("path", "")))
                    return self.send_json({"ok": True, "data": True})
                if path == "/api/post-play":
                    index = body.get("index")
                    if type(index) is not int or not 0 <= index <= 99999:
                        raise core.HGCoreError("无效的文章视频编号")
                    data = state.playback.start(owner, self._int_param(body.get("id"), "文章编号", 0), 1, True, post_index=index)
                    return self.send_json({"ok": True, "data": data})
                line = body.get("line", "auto")
                if line == "local" and not admin:
                    return self.admin_required()
                data = state.playback.start(owner, self._int_param(body.get("id"), "作品编号"),
                                            self._int_param(body.get("ep"), "集数"),
                                            not admin or body.get("online") is True, line)
                return self.send_json({"ok": True, "data": data})
            if path == "/api/storage/dismiss":
                self.complete_storage_setup()
                return self.send_json({"ok": True, "data": True})
            if path == "/api/settings":
                updates = {}
                for k in ("base", "output_dir", "ffmpeg"):
                    if k in body:
                        updates[k] = str(body.get(k) or "").strip()

                raw_proxies = body.get("proxies", body.get("proxy", None))
                if raw_proxies is not None:
                    if isinstance(raw_proxies, str):
                        proxies = [x.strip() for x in raw_proxies.splitlines() if x.strip()]
                    elif isinstance(raw_proxies, list):
                        proxies = [str(x).strip() for x in raw_proxies if str(x).strip()]
                    else:
                        proxies = []
                    for p in proxies:
                        parsed = urlparse(p)
                        scheme = (parsed.scheme or "").lower()
                        if scheme not in ("http", "https", "socks5", "socks5h") or not parsed.hostname:
                            raise core.HGCoreError(
                                "代理仅支持 http://、https://、socks5://、socks5h:// 且必须包含主机名")
                    updates["proxies"] = proxies
                    updates["proxy"] = proxies[0] if proxies else ""

                for k, lo, hi in (("workers", 1, 16), ("retries", 0, 10), ("timeout", 5, 120)):
                    if k in body:
                        try:
                            value = int(body[k])
                        except (TypeError, ValueError):
                            raise core.HGCoreError("%s 必须是整数" % k)
                        if not lo <= value <= hi:
                            raise core.HGCoreError("%s 必须在 %d 到 %d 之间" % (k, lo, hi))
                        updates[k] = value
                if "base" in updates:
                    updates["base"] = updates["base"].rstrip("/")
                    updates["route_mode"] = "manual" if updates["base"] else "auto"
                if updates.get("base"):
                    if any(c in updates["base"] for c in "\r\n"):
                        raise core.HGCoreError("站点地址必须为有效的 HTTP 或 HTTPS 地址")
                    base = urlparse(updates["base"])
                    if base.scheme not in ("http", "https") or not base.hostname:
                        raise core.HGCoreError("站点地址必须为有效的 HTTP 或 HTTPS 地址")

                warnings = []
                with state.settings.lock:
                    if "output_dir" in updates:
                        try:
                            state.settings.output_root(candidate=updates["output_dir"])
                        except (OSError, ValueError, RuntimeError, core.HGCoreError) as exc:
                            updates.pop("output_dir")
                            warnings.append(str(exc))
                    changed = {k for k,v in updates.items() if state.settings.data.get(k) != v}
                    if changed:
                        state.settings.save(updates)
                if "output_dir" in updates:
                    self.complete_storage_setup()
                state.ffmpeg = core.find_ffmpeg(state.settings)
                if changed.intersection({"base", "proxies", "proxy", "timeout", "retries"}):
                    with state.routes.lock:
                        state.routes.video = {}
                    state.client_error = "正在连接站点..."
                    threading.Thread(target=state.reset_client, args=(True,), daemon=True).start()
                    if changed.intersection({"base", "proxies", "proxy"}):
                        state.routes.launch("speed", queue=True)
                data = state.status()
                data["warnings"] = warnings
                return self.send_json({"ok": True, "data": data})
            if path in ("/api/download", "/api/download_post"):
                state.settings.output_root(create=False)
            if path == "/api/download":
                sid = self._int_param(body.get("id"), "短剧 ID", 0)
                if not sid:
                    raise core.HGCoreError("缺少短剧 ID")
                eps = str(body.get("eps") or "all")
                do_download = bool(body.get("download", True))
                cover = bool(body.get("cover", False))

                params = dict(series_id=sid, eps=eps, do_download=do_download, cover=cover)
                job = state.jobs.submit("download", "下载短剧 #%s" % sid, params)
                return self.send_json({"ok": True, "data": job.snapshot()})
            if path == "/api/download_post":
                pid = self._int_param(body.get("id"), "吃瓜 ID", 0)
                if not pid:
                    raise core.HGCoreError("缺少吃瓜 ID")
                params = dict(post_id=pid, cover=bool(body.get("cover", False)))
                job = state.jobs.submit("post", "下载吃瓜 #%s" % pid, params)
                return self.send_json({"ok": True, "data": job.snapshot()})
            if path == "/api/sync":
                params = dict(incremental=bool(body.get("incremental", True)),
                              with_detail=bool(body.get("with_detail", False)),
                              detail_limit=self._int_param(body.get("detail_limit"), "详情数量", 0))
                job = state.jobs.submit("sync", "同步全库", params)
                return self.send_json({"ok": True, "data": job.snapshot()})
            if path == "/api/routes":
                if not self.viewer() or self.headers.get_content_type() != "application/json":
                    return self.send_json({"ok": False, "error": "需要飞牛网关登录"}, 403)
                if not state.routes.launch(body.get("action")):
                    raise core.HGCoreError("已有检测正在运行")
                return self.send_json({"ok": True, "data": state.routes.status()})
            if path == "/api/jobs/remove":
                if not self.viewer() or self.headers.get_content_type() != "application/json":
                    return self.send_json({"ok": False, "error": "需要飞牛网关登录"}, 403)
                result = state.jobs.remove_history(body.get("ids") if isinstance(body, dict) else None)
                return self.send_json({"ok": True, "data": result})
            if path.startswith("/api/jobs/") and path.endswith(("/cancel", "/retry")):
                job = state.jobs.get(path.split("/")[-2])
                if not job:
                    raise core.HGCoreError("任务不存在")
                if path.endswith("/cancel"):
                    state.jobs.cancel(job)
                else:
                    if not job.snapshot()["can_retry"]:
                        raise core.HGCoreError("当前任务不可重试")
                    job = state.jobs.submit(job.kind, job.title, job.params)
                return self.send_json({"ok": True, "data": job.snapshot()})
            return self.send_json({"ok": False, "error": "not found"}, 404)
        except core.HGCoreError as e:
            self.send_json({"ok": False, "error": str(e)}, 400)
        except Exception:
            server_log("POST %s error: %s" % (path, traceback.format_exc()))
            self.send_json({"ok": False, "error": "服务器内部错误"}, 500)


if UnixStreamServer is not None:
    class UnixHTTPServer(ThreadingMixIn, UnixStreamServer):
        request_queue_size = 64
        daemon_threads = True
        allow_reuse_address = True
else:
    UnixHTTPServer = None


def bind_gateway(sock, factory):
    # Bind before starting any worker threads, never expose a world-writable socket.
    previous = os.umask(0o177)
    try:
        server = factory(str(sock), AppHandler)
    finally:
        os.umask(previous)
    try:
        group = os.environ.get("HUANGGUO_GATEWAY_GID")
        if group:
            if not group.isdecimal() or int(group) >= 2**32 - 1:
                raise ValueError("无效的网关组 ID")
            os.chown(sock, -1, int(group))
        os.chmod(sock, 0o660 if group else 0o600)
        return server
    except Exception:
        server.server_close()
        sock.unlink(missing_ok=True)
        raise


def main():
    if SOCKET_PATH:
        if UnixHTTPServer is None:
            raise RuntimeError("当前 Python 不支持 Unix Socket,请设置 PORT 本地测试")
        sock = Path(SOCKET_PATH)
        sock.parent.mkdir(parents=True, exist_ok=True)
        try:
            sock.unlink(missing_ok=True)
        except Exception:
            pass
        httpd = bind_gateway(sock, UnixHTTPServer)
        server_log("listening unix socket %s" % sock)
    else:
        port = PORT or 8088
        httpd = ThreadingHTTPServer(("127.0.0.1", port), AppHandler)
        server_log("listening http://127.0.0.1:%d" % port)
    state = AppState()
    AppHandler.state = state
    stopping = threading.Event()
    cleaner = threading.Thread(target=maintain, args=(state, CACHE_DIR, stopping, server_log), daemon=True)
    cleaner.start()

    def stop(signum, frame):
        # shutdown 必须从 serve_forever 所在线程之外调用。
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    ready = STATE_DIR / "ready"
    try:
        core._atomic_write(ready, str(os.getpid()).encode("ascii"))
        httpd.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        stopping.set()
        cleaner.join(timeout=2)
        httpd.server_close()
        ready.unlink(missing_ok=True)
        state.jobs.shutdown()
        if SOCKET_PATH:
            try:
                Path(SOCKET_PATH).unlink(missing_ok=True)
            except Exception:
                pass


if __name__ == "__main__":
    main()
