"""Gateway-bound playback of indexed downloads and site-issued HLS playlists."""
from pathlib import Path
import http.client
import os
import stat
import re
import secrets
import threading
import time
import ssl
import urllib.error
import urllib.request
from urllib.parse import urljoin, urlsplit

from hg_site import HttpClient, MediaHTTPSHandler, public_addresses, image_ext
from hg_common import HEADERS, HGCoreError
from hg_download import _folder_marker, _looks_like_video, _ep_from_filename


COVER_LIMIT = 12 * 1024 * 1024
COVER_NAME = re.compile(r"cover[.](?:jpg|jpeg|png|gif|webp|bmp)", re.I)


def cover_names(folder):
    candidates = []
    for path in folder.iterdir():
        if not COVER_NAME.fullmatch(path.name):
            continue
        try:
            info = path.lstat()
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode) and 0 < info.st_size <= COVER_LIMIT:
            candidates.append((info.st_mtime_ns, path.name))
    return [name for _, name in sorted(candidates, reverse=True)]


def local_cover(root, sid, name):
    """Only serve a marked series' own image, never a client-supplied file path."""
    if not re.fullmatch(r"[0-9]{1,15}", sid) or not name or name in (".", "..") or any(
            c in name for c in ("/", chr(92), chr(0), ":")):
        return None
    folder = root / name
    if folder.is_symlink() or folder.resolve().parent != root.resolve() or not folder.is_dir():
        return None
    if _folder_marker(folder) not in {sid, "series:" + sid}:
        return None
    for filename in cover_names(folder):
        path = folder / filename
        # Pin both directory and file on fnOS, even if renamed during the request.
        if os.open in os.supports_dir_fd:
            parent = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            finally:
                os.close(parent)
            stream = os.fdopen(fd, "rb")
        else:
            if path.is_symlink() or path.resolve().parent != folder.resolve():
                continue
            stream = path.open("rb")
        with stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                continue
            data = stream.read(COVER_LIMIT + 1)
        ext = image_ext(data)
        if ext and len(data) <= COVER_LIMIT:
            return data, "image/" + ("jpeg" if ext == "jpg" else ext)
    return None


def local_series(root):
    items, seen = {}, {}
    if root.is_dir():
        for folder in root.iterdir():
            try:
                if folder.is_symlink() or not folder.is_dir():
                    continue
                marker = _folder_marker(folder) or ""
                if not re.fullmatch(r"(?:series:)?[0-9]{1,15}", marker):
                    continue
                sid = int(marker.split(":")[-1])
                episodes = {_ep_from_filename(p.name) for p in folder.glob("*.mp4")
                            if not p.is_symlink() and ".part" not in p.name.lower() and _looks_like_video(p)}
                episodes.discard(None)
                if not episodes:
                    continue
                item = items.setdefault(sid, {"id": sid, "disk": True, "title": folder.name})
                seen.setdefault(sid, set()).update(episodes)
                item["ep_count"] = len(seen[sid])
                if "cover_folder" not in item and cover_names(folder):
                    item["cover_folder"] = folder.name
            except OSError:
                continue
    return sorted(items.values(), key=lambda v: v["id"], reverse=True)


def downloaded(root, sid):
    found = {}
    if not root.is_dir():
        return found
    for folder in root.iterdir():
        if folder.is_symlink() or not folder.is_dir():
            continue
        if _folder_marker(folder) not in {str(sid), f"series:{sid}"}:
            continue
        for path in folder.glob("*.mp4"):
            if path.is_symlink() or ".part" in path.name.lower():
                continue
            ep = _ep_from_filename(path.name)
            if ep and _looks_like_video(path):
                found[ep] = path
    return found


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


CDN_HOSTS = frozenset({"yd-lphu-hls.bustvg.cn", "tp1.xafakw.cn", "tp2.xafakw.cn"})
CDN_SUFFIXES = (".tjyyjk.cn", ".huangguoai.com", ".hfdqcn.cn", ".aluxvl.cn")


def trusted_hosts(config):
    if config is None:
        return CDN_HOSTS
    try:
        names = Path(config).read_text(encoding="utf-8-sig").lower().splitlines()
    except (OSError, UnicodeError):
        return CDN_HOSTS
    return CDN_HOSTS.union(host.strip() for host in names if
                           re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,63}", host.strip()))


class Playlist:
    def __init__(self, source, base, proxies=(), hosts=CDN_HOSTS, confirm=None):
        self.hosts = hosts
        self.addresses = {}
        self.proxies = proxies
        self.initial = None
        self.urls = {}
        self.by_key = []
        self._openers = {}
        self.lock = threading.Lock()
        site = urlsplit(base)
        origin = site.scheme + "://" + site.netloc.rsplit("@", 1)[-1] + "/"
        self.headers = {"User-Agent": HEADERS["User-Agent"], "Referer": origin}
        self.auth_headers = {}
        for name, value in source.get("headers", {}).items():
            if name.lower() in ("x-cdn-app", "x-cdn-auth") and not any(c in value for c in "\r\n"):
                self.auth_headers[name] = value
        self.host = urlsplit(source["url"]).hostname
        self.add(source["url"], confirm)

    def add(self, url, confirm=None):
        parsed = urlsplit(url)
        host = parsed.hostname
        if (parsed.scheme != "https" or not host or parsed.netloc.lower() not in (host, host + ":443")
                or "\\" in url or any(c in url for c in "\r\n\t")):
            raise HGCoreError("播放源未获授权（%s）" % (host or "未知域名"))
        if host not in self.hosts and not host.endswith(CDN_SUFFIXES) and host not in self.addresses:
            if not confirm or len(self.addresses) >= 8 or not confirm(host):
                raise HGCoreError("播放源未获授权（%s）" % host)
            addresses = public_addresses(host)
            with self.lock:
                if host not in self.addresses and len(self.addresses) >= 8:
                    raise HGCoreError("播放列表中的域名过多")
                self.addresses.setdefault(host, addresses)
        with self.lock:
            existing = self.urls.get(url)
            if existing is not None:
                return existing
            if len(self.urls) >= 8192:
                raise HGCoreError("播放列表过长")
            key = str(len(self.by_key))
            self.urls[url] = key
            self.by_key.append(url)
            return key

    def rewrite(self, url, content):
        # Only the original playlist or an approved CDN can introduce a host.
        # A segment server cannot pass that permission on to another network.
        issuer = urlsplit(url).hostname
        can_delegate = url in self.urls and (issuer == self.host or issuer in self.hosts or issuer.endswith(CDN_SUFFIXES))

        def link(path, media_reference):
            return self.add(urljoin(url, path), lambda host: can_delegate and media_reference)

        lines = []
        media_pending = False
        for line in content.decode("utf-8-sig").splitlines():
            line = line.strip()
            if line.startswith("#"):
                if line.startswith(("#EXTINF:", "#EXT-X-STREAM-INF:")):
                    media_pending = True
                resource = line.startswith(("#EXT-X-KEY:", "#EXT-X-MAP:", "#EXT-X-MEDIA:",
                                            "#EXT-X-SESSION-KEY:", "#EXT-X-I-FRAME-STREAM-INF:"))
                line = re.sub(r'URI="([^"]+)"', lambda m: 'URI="' + link(m[1], resource) + '"', line)
            elif line:
                line = link(line, media_pending)
                media_pending = False
            lines.append(line)
        return ("\n".join(lines) + "\n").encode()

    def open(self, req):
        error = None
        cert_error = None
        host = urlsplit(req.full_url).hostname
        addresses = self.addresses.get(host)
        attempts = [(None, ip) for ip in addresses[:2]] if addresses else [(None, None)]
        attempts.extend((p, addresses[0] if addresses else None) for p in self.proxies[:2])
        for proxy, address in attempts:
            try:
                # Proxy handlers can mutate a request. Each route needs a clean copy.
                attempt = urllib.request.Request(req.full_url, headers=dict(req.header_items()))
                with self.lock:
                    opener = self._openers.get((proxy, address))
                if opener is None:
                    opener = (MediaHTTPSHandler.opener(address, proxy) if address
                              else HttpClient._make_opener(proxy, NoRedirect()))
                    with self.lock:
                        self._openers.setdefault((proxy, address), opener)
                return opener.open(attempt, timeout=12)
            except urllib.error.HTTPError:
                raise
            except OSError as exc:
                error = exc
                reason = getattr(exc, "reason", exc)
                if isinstance(reason, ssl.SSLCertVerificationError):
                    cert_error = reason
        if cert_error is not None:
            code = getattr(cert_error, "verify_code", None)
            cause = {10: "证书已过期，请等待线路更新或播放已下载视频",
                     9: "证书尚未生效，请核对 NAS 时间",
                     18: "证书为自签名，请检查代理和证书信任设置",
                     19: "证书链含自签名证书，请检查代理和证书信任设置",
                     62: "证书域名不匹配，请检查 DNS 和代理"}.get(code, "证书验证失败，请检查代理和证书链")
            raise HGCoreError("视频源 %s %s" % (urlsplit(req.full_url).hostname, cause)) from cert_error
        raise error

    def fetch(self, key, byte_range):
        if key == "0" and self.initial:
            return self.initial
        url = None
        if isinstance(key, str) and key.isdecimal():
            idx = int(key)
            with self.lock:
                if 0 <= idx < len(self.by_key):
                    url = self.by_key[idx]
        if not url:
            raise HGCoreError("无效片段")
        # Playlists and segments can live on different approved CDNs. Keep
        # playback context on both, but scope credentials to the original host.
        headers = self.headers.copy()
        if urlsplit(url).hostname == self.host:
            headers.update(self.auth_headers)
        if byte_range and re.fullmatch(r"bytes=\d+-\d*", byte_range):
            headers["Range"] = byte_range
        req = urllib.request.Request(url, headers=headers)
        with self.open(req) as res:
            try:
                data = res.read((16 << 20) + 1)
            except http.client.IncompleteRead as exc:
                raise HGCoreError("分片读取不完整") from exc
            if len(data) > 16 << 20:
                raise HGCoreError("分片过大")
            length = res.headers.get("Content-Length")
            if not data or (length and length.isdecimal() and len(data) != int(length)):
                raise HGCoreError("分片读取不完整")
            if data.startswith((b"#EXTM3U", b"\xef\xbb\xbf#EXTM3U")):
                return self.rewrite(url, data), "application/vnd.apple.mpegurl", None
            if key == "0":
                raise HGCoreError("无效播放列表")
            return data, "application/octet-stream", res.headers.get("Content-Range")


class StreamSession:
    """Keep local segment numbers stable when signed VOD URLs change."""
    def __init__(self, playlist, renew):
        self.playlist = playlist
        self.renew = renew
        self.retry_at = 0
        self.lock = threading.Lock()
        self._cond = threading.Condition(self.lock)
        self._renewing = False
        self.refresh_at = time.monotonic() + 450

    @property
    def host(self):
        return self.playlist.host

    def current(self, failed=None):
        with self._cond:
            if failed is not None and failed is not self.playlist:
                return self.playlist
            if self._renewing:
                if failed is None:
                    return self.playlist
                self._cond.wait(timeout=15)
                return self.playlist
            now = time.monotonic()
            if not (now >= self.refresh_at or (failed is not None and now >= self.retry_at)):
                return self.playlist
            self._renewing = True
            self.refresh_at = self.retry_at = now + 30
            expected = self.playlist
        fresh = None
        try:
            fresh = self.renew()
        except (HGCoreError, OSError, ValueError):
            pass  # Existing signed segments may still work.
        with self._cond:
            try:
                if (fresh is not None and fresh.initial and expected is self.playlist
                        and b"#EXTINF:" in fresh.initial[0]
                        and fresh.initial[0] == self.playlist.initial[0]):
                    self.playlist = fresh
                    self.refresh_at = time.monotonic() + 450
            finally:
                self._renewing = False
                self._cond.notify_all()
            return self.playlist

    def fetch(self, key, byte_range):
        playlist = self.current()
        try:
            return playlist.fetch(key, byte_range)
        except OSError as exc:
            if isinstance(exc, urllib.error.HTTPError) and exc.code not in (401, 403, 404, 410, 502, 503, 504):
                raise
            fresh = self.current(playlist)
            if fresh is playlist:
                raise
            if isinstance(exc, urllib.error.HTTPError):
                exc.close()
            return fresh.fetch(key, byte_range)


class Playback:
    def __init__(self, state, host_file=None, slots=6):
        self.host_file = host_file
        self.state = state
        self.sessions = {}
        self.slots = threading.BoundedSemaphore(slots)
        self.lock = threading.Lock()

    def cleanup(self):
        with self.lock:
            self.sessions = {k: v for k, v in self.sessions.items() if v[0] > time.monotonic()}

    def release(self, owner, path):
        parts = path.split("/")
        if len(parts) < 3:
            return
        media = self.state.media
        lock, table = (self.lock, self.sessions) if parts[1] == "hls" else (media.lock, media.grants)
        with lock:
            session = table.get(parts[2])
            if session and session[1] == owner:
                table.pop(parts[2], None)

    def prepare(self, client, source, url, sid, ep, post_index=None):
        base = client.base

        def confirm(host):
            return self.state.routes.confirm_media_host(base, host, sid, ep, post_index) is True

        playlist = Playlist(dict(source, url=url), base, self.state.settings.proxy_urls(),
                            trusted_hosts(self.host_file), confirm)
        initial = playlist.fetch("0", None)
        if len(initial[0]) > 512 * 1024:
            raise HGCoreError("播放列表过长")
        playlist.initial = initial
        return playlist

    def start(self, owner, sid, ep, online, line="auto", *, post_index=None):
        if line not in ("auto", "local", "main", "hevc"):
            raise HGCoreError("无效播放线路")
        if not owner or sid < 1 or ep < 1:
            raise HGCoreError("缺少用户或集数")
        if post_index is None and (line == "local" or (not online and line == "auto")):
            path = downloaded(self.state.settings.output_root(create=False), sid).get(ep)
            if path:
                return {"kind": "local", "path": "/media/" + self.state.media.grant(owner, path)}
            if line == "local":
                raise HGCoreError("本集没有本地 MP4，请切换为自动或在线")
        client = self.state.get_client()
        slots = self.slots
        if not slots.acquire(False):
            raise HGCoreError("播放连接已满，请稍后再试")
        def get_source():
            if post_index is not None:
                return client.post_playback(sid, post_index)
            return client.playback(sid, ep)

        try:
            source = get_source()
            lines = source.get("lines") or {"main": source["url"]}
            if line != "auto" and line not in lines:
                raise HGCoreError("当前集没有所选线路，请切换为自动")
            choices = list(lines.items()) if line == "auto" else [(line, lines[line])]
            if line == "auto":
                choices.extend(("main", url) for url in source.get("alternatives", []))
            failure = None
            for selected, url in choices:
                try:
                    playlist = self.prepare(client, source, url, sid, ep, post_index)
                    break
                except (HGCoreError, OSError) as exc:
                    if failure is None:
                        failure = exc
            else:
                if isinstance(failure, HGCoreError):
                    raise failure
                raise HGCoreError("在线源连接失败，请稍后重试") from failure
        finally:
            slots.release()
        def renew():
            updated = get_source()
            updated_url = (updated.get("lines") or {"main": updated["url"]}).get(selected)
            if not updated_url:
                raise HGCoreError("线路已变更")
            return self.prepare(client, updated, updated_url, sid, ep, post_index)

        session = StreamSession(playlist, renew)
        token = secrets.token_urlsafe(24)
        self.cleanup()
        with self.lock:
            if len(self.sessions) >= 64:
                raise HGCoreError("播放会话已满")
            self.sessions[token] = (time.monotonic() + 600, owner, session)
        return {"kind": "hls", "line": selected, "available": list(lines), "path": "/hls/" + token + "/0.m3u8"}

    def serve(self, handler, owner, token, key):
        # Give native players an HLS suffix, while keeping old session URLs valid.
        if key == "0.m3u8":
            key = "0"
        with self.lock:
            session = self.sessions.get(token)
            if not session or session[0] <= time.monotonic() or session[1] != owner:
                return handler.send_error(403)
            self.sessions[token] = (time.monotonic() + 600, owner, session[2])
        slots = self.slots
        if not slots.acquire(timeout=0.5):
            return handler.send_error(503)
        try:
            handler.connection.settimeout(15)
            try:
                data, mime, span = session[2].fetch(key, handler.headers.get("Range"))
            except urllib.error.HTTPError as exc:
                exc.close()
                return handler.send_error(416 if exc.code == 416 else 502)
            except (OSError, ValueError, HGCoreError):
                return handler.send_error(502)
            handler.send_response(206 if span else 200)
            if span:
                handler.send_header("Content-Range", span)
            handler.send_header("Content-Type", mime)
            handler.send_header("Content-Length", str(len(data)))
            handler.send_header("Cache-Control", "private, no-store")
            handler.send_header("X-Content-Type-Options", "nosniff")
            handler.end_headers()
            if handler.command != "HEAD":
                handler.wfile.write(data)
        except OSError:
            handler.close_connection = True
        finally:
            slots.release()
