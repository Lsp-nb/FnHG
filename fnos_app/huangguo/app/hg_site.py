from aes_pure import aes_cbc_decrypt
from homepage import parse_catalog, parse_home
import gzip
import io
import html as html_lib
from html.parser import HTMLParser
import http.client
import ipaddress
import json
import queue
import re
import socket
import ssl
import threading
import time
import urllib.request
from hg_common import (COVER_MEDIA_IV_RAW, COVER_MEDIA_KEY_RAW, DEFAULT_BASE, FALLBACK_BASES, HEADERS, HGCoreError, MAX_RETRY, MODULES, RANK_TYPES, TIMEOUT, _log_noop)

# ==================== HTTP ====================
def _recv_exact(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise HGCoreError("SOCKS5 代理连接中断")
        buf += chunk
    return buf


def _socks5_connect(proxy_url, host, port, timeout):
    p = urllib.parse.urlparse(proxy_url)
    scheme = (p.scheme or "").lower()
    if scheme not in ("socks5", "socks5h"):
        raise HGCoreError("不支持的 SOCKS 代理: %s" % proxy_url)
    if not p.hostname:
        raise HGCoreError("SOCKS 代理地址无效: %s" % proxy_url)
    username = urllib.parse.unquote(p.username) if p.username is not None else None
    password = urllib.parse.unquote(p.password) if p.password is not None else None
    sock = socket.create_connection((p.hostname, p.port or 1080), timeout=timeout)
    try:
        sock.settimeout(timeout)
        methods = [0x00]
        if username is not None:
            methods.append(0x02)
        sock.sendall(bytes([0x05, len(methods)]) + bytes(methods))
        resp = _recv_exact(sock, 2)
        if resp[0] != 0x05:
            raise HGCoreError("SOCKS5 代理响应无效")
        method = resp[1]
        if method == 0x02:
            if username is None:
                raise HGCoreError("SOCKS5 代理需要认证")
            u = username.encode("utf-8")
            pw = (password or "").encode("utf-8")
            if len(u) > 255 or len(pw) > 255:
                raise HGCoreError("SOCKS5 用户名或密码过长")
            sock.sendall(bytes([0x01, len(u)]) + u + bytes([len(pw)]) + pw)
            auth = _recv_exact(sock, 2)
            if auth[1] != 0:
                raise HGCoreError("SOCKS5 代理认证失败")
        elif method != 0x00:
            raise HGCoreError("SOCKS5 代理不支持无认证连接")

        host = str(host)
        addr_type = 0x03
        addr_data = b""
        if scheme == "socks5":
            try:
                infos = socket.getaddrinfo(host, int(port), type=socket.SOCK_STREAM)
                fam, _, _, _, sa = infos[0]
                if fam == socket.AF_INET:
                    addr_type = 0x01
                    addr_data = socket.inet_aton(sa[0])
                elif fam == socket.AF_INET6:
                    addr_type = 0x04
                    addr_data = socket.inet_pton(socket.AF_INET6, sa[0])
            except Exception:
                pass
        if addr_type == 0x03:
            try:
                addr_data = socket.inet_pton(socket.AF_INET6, host)
                addr_type = 0x04
            except OSError:
                try:
                    addr_data = socket.inet_aton(host)
                    addr_type = 0x01
                except OSError:
                    raw = host.encode("idna")
                    if len(raw) > 255:
                        raise HGCoreError("SOCKS5 目标域名过长")
                    addr_type = 0x03
                    addr_data = bytes([len(raw)]) + raw

        req = bytes([0x05, 0x01, 0x00, addr_type]) + addr_data + int(port).to_bytes(2, "big")
        sock.sendall(req)
        rep = _recv_exact(sock, 4)
        if rep[0] != 0x05 or rep[1] != 0x00:
            raise HGCoreError("SOCKS5 代理连接目标失败 (code=%s)" % rep[1])
        atyp = rep[3]
        if atyp == 0x01:
            _recv_exact(sock, 4)
        elif atyp == 0x04:
            _recv_exact(sock, 16)
        elif atyp == 0x03:
            n = _recv_exact(sock, 1)[0]
            _recv_exact(sock, n)
        _recv_exact(sock, 2)
        return sock
    except Exception:
        try:
            sock.close()
        except Exception:
            pass
        raise


class _Socks5HTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, proxy, **kwargs):
        super().__init__(host, **kwargs)
        self._socks_proxy = proxy

    def connect(self):
        self.sock = _socks5_connect(self._socks_proxy, self.host, self.port, self.timeout)


class _Socks5HTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, proxy, **kwargs):
        super().__init__(host, **kwargs)
        self._socks_proxy = proxy

    def connect(self):
        raw = _socks5_connect(self._socks_proxy, self.host, self.port, self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


class _Socks5HTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, proxy):
        super().__init__()
        self.proxy = proxy

    def http_open(self, req):
        return self.do_open(
            lambda host, **kw: _Socks5HTTPConnection(host, self.proxy, **kw), req)


class _Socks5HTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, proxy, context):
        super().__init__(context=context)
        self.proxy = proxy
        self._ctx = context

    def https_open(self, req):
        return self.do_open(
            lambda host, **kw: _Socks5HTTPSConnection(host, self.proxy, **kw),
            req, context=self._ctx)


class ApiRejected(HGCoreError):
    """The server responded, but rejected this particular request."""


IMAGE_HOSTS = frozenset({"pic.hfdqcn.cn", "pic.xafakw.cn"})
IMAGE_SUFFIXES = (".hfdqcn.cn", ".aluxvl.cn", ".huangguoai.com")
IMAGE_TIMEOUT = 6
IMAGE_MAX_BYTES = 12 * 1024 * 1024
_SSL_CONTEXT = ssl.create_default_context()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def public_addresses(host):
    if len(host) > 253 or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host):
        raise HGCoreError("媒体源域名无效")
    addresses = []
    for result in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM):
        ip = ipaddress.ip_address(result[4][0])
        if not ip.is_global or ip.is_multicast or ip.is_reserved or getattr(ip, "ipv4_mapped", None):
            raise HGCoreError("媒体源必须使用公网地址")
        if str(ip) not in addresses:
            addresses.append(str(ip))
    if not addresses:
        raise HGCoreError("媒体源域名解析失败")
    return addresses


class MediaHTTPSHandler(urllib.request.HTTPSHandler):
    """Connect to the checked IP, preserving the original Host and TLS name."""
    def __init__(self, address, proxy):
        super().__init__(context=_SSL_CONTEXT)
        self.address = address
        self.socks = proxy if proxy and urllib.parse.urlsplit(proxy).scheme in ("socks5", "socks5h") else None

    @classmethod
    def opener(cls, address, proxy):
        handler = cls(address, proxy)
        proxies = {"https": proxy} if proxy and not handler.socks else {}
        return urllib.request.build_opener(urllib.request.ProxyHandler(proxies), _NoRedirect(), handler)

    def https_open(self, req):
        address, socks = self.address, self.socks
        hostname = urllib.parse.urlsplit(req.full_url).hostname

        class Connection(http.client.HTTPSConnection):
            def connect(self):
                if socks:
                    raw = _socks5_connect(socks, address, 443, self.timeout)
                elif self._tunnel_host:
                    # urllib has already set the proxy credentials and CONNECT headers.
                    self._tunnel_host = address
                    http.client.HTTPConnection.connect(self)
                    raw = self.sock
                else:
                    raw = socket.create_connection((address, 443), self.timeout)
                self.sock = _SSL_CONTEXT.wrap_socket(raw, server_hostname=hostname)

        return self.do_open(Connection, req, context=_SSL_CONTEXT)


def known_image_host(host, *, https=True):
    # Older catalogue entries may still contain plain HTTP links.
    return (https and host in IMAGE_HOSTS) or any(host == s[1:] or host.endswith(s) for s in IMAGE_SUFFIXES)


class ImageConnections:
    """Reuse successful TLS connections to the catalogue CDN across request threads."""
    def __init__(self):
        self.slots = threading.BoundedSemaphore(4)
        self.idle = queue.LifoQueue()

    def fetch(self, parts, base):
        if not self.slots.acquire(timeout=IMAGE_TIMEOUT):
            raise HGCoreError("图片请求繁忙")
        conn = None
        try:
            now = time.monotonic()
            while True:
                try:
                    candidate, used = self.idle.get_nowait()
                except queue.Empty:
                    break
                if now - used > 20 or candidate.host != parts.hostname:
                    candidate.close()
                    continue
                conn = candidate
                break
            if conn is None:
                conn = http.client.HTTPSConnection(parts.hostname, timeout=IMAGE_TIMEOUT, context=_SSL_CONTEXT)
            target = parts.path + ("?" + parts.query if parts.query else "")
            conn.request("GET", target, headers={**HEADERS, "Referer": base + "/", "Accept": "*/*"})
            response = conn.getresponse()
            if response.status != 200:
                response.close()
                if 300 <= response.status < 400:
                    raise HGCoreError("图片服务不允许重定向")
                raise HGCoreError("图片服务返回 HTTP %d" % response.status)
            data = response.read(IMAGE_MAX_BYTES + 1)
            if len(data) > IMAGE_MAX_BYTES:
                response.close()
                raise HGCoreError("图片内容过大")
            if not response.will_close:
                self.idle.put((conn, time.monotonic()))
                conn = None
            return data
        finally:
            self.slots.release()
            if conn is not None:
                conn.close()


class HttpClient:
    def __init__(self, base, proxies=None, proxy="", timeout=TIMEOUT, retries=MAX_RETRY, log=None):
        self.base = (base or DEFAULT_BASE).rstrip("/")
        self.log = log or _log_noop
        self.timeout = max(5, int(timeout or TIMEOUT))
        self.retries = max(0, int(retries or 0))
        self.proxies = self._normalize_proxies(proxies, proxy)
        self.proxy = self.proxies[0] if self.proxies else ""
        self._direct = self._make_opener(None)
        self._page_idle = queue.LifoQueue(3)
        self._images = ImageConnections()
        self._proxy_openers = []
        for index, p in enumerate(self.proxies, 1):
            try:
                self._proxy_openers.append(self._make_opener(p))
            except Exception as e:
                self.log("第 %d 个代理不可用，请检查类型和地址（%s）" % (index, type(e).__name__))

    @staticmethod
    def _normalize_proxies(proxies, proxy):
        if isinstance(proxies, str):
            proxies = [x.strip() for x in proxies.splitlines()]
        if not isinstance(proxies, list):
            proxies = []
        urls = [str(x).strip() for x in proxies if str(x).strip()]
        if not urls and proxy:
            urls = [str(proxy).strip()]
        result = []
        for u in urls:
            if u not in result:
                result.append(u)
        return result

    @staticmethod
    def _make_opener(proxy, *extra_handlers):
        context = _SSL_CONTEXT
        if not proxy:
            handlers = [
                urllib.request.ProxyHandler({}),
                urllib.request.HTTPSHandler(context=context),
            ]
        else:
            scheme = (urllib.parse.urlparse(proxy).scheme or "").lower()
            if scheme in ("socks5", "socks5h"):
                handlers = [
                    urllib.request.ProxyHandler({}),
                    _Socks5HTTPHandler(proxy),
                    _Socks5HTTPSHandler(proxy, context),
                ]
            elif scheme in ("http", "https"):
                handlers = [
                    urllib.request.ProxyHandler({"http": proxy, "https": proxy}),
                    urllib.request.HTTPSHandler(context=context),
                ]
            else:
                raise HGCoreError("不支持的代理类型")
        return urllib.request.build_opener(*handlers, *extra_handlers)

    def _openers(self, prefer_direct):
        openers = list(self._proxy_openers)
        if prefer_direct:
            return [self._direct] + openers
        return openers + [self._direct]

    def ffmpeg_proxy(self):
        for p in self.proxies:
            if p.lower().startswith(("http://", "https://")):
                return p
        return ""

    @staticmethod
    def _read_body(resp, limit, page):
        if limit is None:
            return resp.read()
        body = resp.read(limit + 1)
        if len(body) > limit:
            raise HGCoreError("页面内容过大")
        if page and resp.headers.get("Content-Encoding", "").lower() == "gzip":
            with gzip.GzipFile(fileobj=io.BytesIO(body)) as stream:
                body = stream.read(limit + 1)
            if len(body) > limit:
                raise HGCoreError("页面内容过大")
        return body

    def _direct_page(self, req, timeout, limit):
        # Only reuse direct, same-origin TLS connections for public page GETs.
        # Let urllib handle redirects with its normal policy.
        while True:
            try:
                conn, used = self._page_idle.get_nowait()
            except queue.Empty:
                conn = http.client.HTTPSConnection(req.host, timeout=timeout, context=_SSL_CONTEXT)
                break
            if conn.sock is not None and time.monotonic() - used < 25:
                break
            conn.close()
        reused = conn.sock is not None
        try:
            if reused:
                conn.timeout = timeout
                conn.sock.settimeout(timeout)
            conn.request("GET", req.selector, headers=dict(req.header_items()))
            with conn.getresponse() as resp:
                if 300 <= resp.status < 400:
                    return None
                if resp.status >= 400:
                    raise urllib.error.HTTPError(req.full_url, resp.status, resp.reason, resp.headers, None)
                data = self._read_body(resp, limit, True)
                if resp.length:
                    raise http.client.IncompleteRead(data, resp.length)
                if not resp.will_close:
                    try:
                        self._page_idle.put_nowait((conn, time.monotonic()))
                        conn = None
                    except queue.Full:
                        pass
                return data
        except (ConnectionError, http.client.HTTPException):
            if not reused:
                raise
            return None  # Server closed an idle connection. Retry once via urllib.
        finally:
            if conn is not None:
                conn.close()

    def request(self, method, path, params=None, json_body=None, headers=None,
                timeout=None, prefer_direct=False, retries=None, max_bytes=None, allow_redirects=True,
                page_timings=None):
        if path.startswith("http://") or path.startswith("https://"):
            url = path
        else:
            url = self.base + path
        if params:
            clean = {k: v for k, v in params.items() if v is not None}
            if clean:
                url += ("&" if "?" in url else "?") + urllib.parse.urlencode(clean, doseq=True)

        hdrs = {
            "User-Agent": HEADERS["User-Agent"],
            "Accept-Language": HEADERS["Accept-Language"],
            "Referer": self.base + "/",
        }
        hdrs.update(headers or {})
        page = page_timings is not None and method == "GET" and max_bytes is not None and allow_redirects
        if page:
            hdrs["Accept-Encoding"] = "gzip"
        data = None
        if json_body is not None:
            data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            hdrs["Content-Type"] = "application/json"

        attempts = (self.retries if retries is None else max(0, int(retries))) + 1
        last_err = None
        routes = {}
        for attempt in range(attempts):
            openers = self._openers(prefer_direct) if allow_redirects else self._image_openers(prefer_direct)
            for opener in openers:
                if allow_redirects:
                    route = "直连" if opener is self._direct else "代理%d" % (self._proxy_openers.index(opener) + 1)
                else:
                    route = "直连" if opener is self._no_redirect_direct else "代理%d" % (self._no_redirect_proxies.index(opener) + 1)
                req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
                if page:
                    start = time.monotonic()
                    success = False
                try:
                    body = None
                    if page and opener is self._direct and req.type == "https" and req.host == urllib.parse.urlsplit(self.base).netloc:
                        body = self._direct_page(req, timeout or self.timeout, max_bytes)
                    if body is None:
                        with opener.open(req, timeout=timeout or self.timeout) as resp:
                            body = self._read_body(resp, max_bytes, page)
                    success = True
                    return body
                except urllib.error.HTTPError as e:
                    routes[route] = "HTTP %s" % e.code
                    try:
                        body = e.read(4096)
                    except Exception:
                        body = b""
                    finally:
                        try:
                            e.close()
                        except Exception:
                            pass
                    if not allow_redirects and 300 <= e.code < 400:
                        raise HGCoreError("不允许重定向")
                    error = ApiRejected if e.code in (400, 404, 422) else HGCoreError
                    last_err = error("HTTP %s: %s" % (
                        e.code, body[:200].decode("utf-8", "ignore")))
                    if error is ApiRejected:
                        raise last_err
                except Exception as e:
                    last_err = e
                    reason = getattr(e, "reason", e)
                    if isinstance(reason, ssl.SSLCertVerificationError):
                        routes[route] = "证书校验失败 (%s)" % getattr(reason, "verify_message", str(reason))
                    else:
                        routes[route] = type(reason).__name__
                finally:
                    if page:
                        ms = round((time.monotonic() - start) * 1000)
                        page_timings.append(f"{route} {ms} ms" + ("" if success else "（失败）"))
            if attempt < attempts - 1:
                time.sleep(0.4 * (attempt + 1))
        if any(msg.startswith("证书校验失败") for msg in routes.values()):
            summary = "，".join(k + ": " + v for k, v in routes.items())
            raise HGCoreError("%s 请求失败：%s" % (urllib.parse.urlsplit(url).hostname, summary))
        if isinstance(last_err, HGCoreError):
            raise last_err
        raise HGCoreError("请求失败: %s" % (last_err,))

    def api_get(self, path, params=None):
        raw = self.request("GET", path, params=params, headers={"Accept": "application/json"})
        return self._parse_api(raw, path)

    def api_post(self, path, payload=None):
        raw = self.request("POST", path, json_body=payload or {},
                           headers={"Accept": "application/json"})
        return self._parse_api(raw, path)

    @staticmethod
    def _parse_api(raw, path):
        try:
            j = json.loads(raw.decode("utf-8"))
        except Exception:
            raise HGCoreError("接口返回非 JSON: %s" % path)
        if j.get("status") != 1:
            raise ApiRejected(j.get("msg") or ("接口错误: %s" % path))
        return j.get("data") or {}

    def get_bytes(self, url, prefer_direct=True, timeout=20, max_bytes=IMAGE_MAX_BYTES):
        return self.request("GET", url, headers={"Accept": "*/*"},
                            timeout=timeout, prefer_direct=prefer_direct, retries=1, max_bytes=max_bytes)

    def _image_openers(self, prefer_direct):
        if not hasattr(self, "_no_redirect_direct"):
            self._no_redirect_direct = self._make_opener(None, _NoRedirect())
            self._no_redirect_proxies = []
            for p in self.proxies:
                try:
                    self._no_redirect_proxies.append(self._make_opener(p, _NoRedirect()))
                except Exception:
                    pass
        openers = list(self._no_redirect_proxies)
        if prefer_direct:
            return [self._no_redirect_direct] + openers
        return openers + [self._no_redirect_direct]

    def get_image(self, url):
        parts = urllib.parse.urlsplit(url)
        pooled = parts.scheme == "https" and parts.netloc in IMAGE_HOSTS and parts.path.startswith("/")
        if parts.hostname and not known_image_host(parts.hostname):
            # The gateway only forwards exact cover URLs issued by the catalogue.
            addresses = public_addresses(parts.hostname)
            attempts = [(address, None) for address in addresses[:2]]
            attempts.extend((addresses[0], proxy) for proxy in self.proxies[:2])
            for address, proxy in attempts:
                opener = MediaHTTPSHandler.opener(address, proxy)
                req = urllib.request.Request(url, headers={**HEADERS, "Referer": self.base + "/", "Accept": "*/*"})
                try:
                    with opener.open(req, timeout=IMAGE_TIMEOUT) as response:
                        return self._read_body(response, IMAGE_MAX_BYTES, False)
                except urllib.error.HTTPError as exc:
                    exc.close()
                    raise HGCoreError("图片服务返回 HTTP %d" % exc.code) from exc
                except (OSError, http.client.HTTPException):
                    continue
            raise HGCoreError("图片连接失败")
        if pooled:
            # Retry quick resets on a fresh or already working connection. A slow
            # timeout should yield to another route rather than occupy a slot twice.
            for attempt in range(3):
                try:
                    data = self._images.fetch(parts, self.base)
                    if data is not None:
                        return data
                    break
                except HGCoreError:
                    if self._proxy_openers:
                        break
                    raise
                except (OSError, http.client.HTTPException) as exc:
                    if self._proxy_openers:
                        break
                    if attempt == 2 or isinstance(exc, (TimeoutError, ssl.SSLCertVerificationError)):
                        raise HGCoreError("图片连接失败") from exc
                    time.sleep(0.15 * (attempt + 1))
        return self.request("GET", url, headers={"Accept": "*/*"}, timeout=IMAGE_TIMEOUT,
                            prefer_direct=not pooled, retries=0, max_bytes=IMAGE_MAX_BYTES, allow_redirects=False)


# ==================== 解析工具 ====================
def _norm_video(it, module_key):
    return {
        "id": int(it.get("id") or it.get("video_id") or 0),
        "title": (it.get("title") or "").strip(),
        "score": float(it.get("score") or 0),
        "ep_count": int(it.get("episode_count") or it.get("total_episodes") or 0),
        "cover": it.get("cover") or "",
        "desc": it.get("description") or "",
        "created_at": it.get("created_at") or "",
        "hot": int(it.get("hot") or 0),
        "is_original": int(it.get("is_original") or 0),
        "tags": it.get("tags") or [],
        "module": module_key,
        "type": "video",
    }


def _norm_post(it):
    return {
        "id": int(it.get("id") or 0),
        "title": (it.get("title") or "").strip(),
        "cover": it.get("cover") or "",
        "desc": _strip_html(it.get("desc") or it.get("description") or ""),
        "created_at": it.get("publish_time") or it.get("created_at") or "",
        "hot": int(it.get("hot") or 0),
        "tags": it.get("tags") or [],
        "module": "chigua",
        "type": "image",
        "score": 0,
        "ep_count": 0,
    }


def parse_video_list_html(html):
    main_m = re.search(r'class="[^"]*\bhg-list-page\b', html)
    if main_m:
        html = html[main_m.start():]
    items = []
    seen = set()
    blocks = re.split(r'(?=<[^>]*class="[^"]*hg-drama-card[" ])', html)
    for b in blocks[1:]:
        mid = re.search(r'/(?:video|detail)/(\d+)/', b)
        if not mid:
            continue
        sid = int(mid.group(1))
        if sid in seen:
            continue
        seen.add(sid)
        title_m = re.search(r'hg-drama-card__title[^>]*>(?:<a[^>]*>)?(.*?)</a>', b, re.S) or \
                  re.search(r'hg-drama-card__title[^>]*>(.*?)</div>', b, re.S) or \
                  re.search(r'title="([^"]+)"', b) or re.search(r'alt="([^"]+)"', b)
        title = html_lib.unescape(re.sub(r"<[^>]+>", "", title_m.group(1)).strip()) if title_m else "ID-%s" % sid
        if "addEventListener" in title or "function" in title or len(title) > 120:
            title = "ID-%s" % sid
        score_m = re.search(r'hg-drama-card__score[^>]*>\s*([\d.]+)', b)
        ep_m = re.search(r'(?:更新至|全)\s*(\d+)\s*集', b)
        cover_m = re.search(r'data-src="([^"]+)"', b)
        tags = [html_lib.unescape(re.sub(r"<[^>]+>", "", t).strip())
                for t in re.findall(r'<a[^>]*class="[^"]*hg-tag[^"]*"[^>]*>(.*?)</a>', b, re.S)]
        items.append({
            "id": sid, "title": title,
            "score": float(score_m.group(1)) if score_m else 0,
            "ep_count": int(ep_m.group(1)) if ep_m else 0,
            "cover": cover_m.group(1).strip() if cover_m else "",
            "desc": "", "created_at": "", "hot": 0, "is_original": 0,
            "tags": tags, "module": "", "type": "video",
        })
    return items


def parse_topic_list_html(html):
    items = []
    seen = set()
    blocks = re.split(r'(?=<[^>]*class="[^"]*hg-topic-card[" ])', html)
    for b in blocks[1:]:
        href_m = re.search(r'href="(/topics/([^/"]+)/)"', b)
        if not href_m:
            continue
        slug = href_m.group(2)
        if slug in seen:
            continue
        seen.add(slug)
        title_m = re.search(r'hg-topic-card__title[^>]*>(.*?)</h2>', b, re.S)
        desc_m = re.search(r'hg-topic-card__desc[^>]*>(.*?)</p>', b, re.S)
        count_m = re.search(r'(\d+)\s*部剧集', b)
        cover_m = re.search(r'data-src="([^"]+)"', b)
        items.append({
            "slug": slug,
            "title": html_lib.unescape(re.sub(r"<[^>]+>", "", title_m.group(1)).strip()) if title_m else slug,
            "desc": html_lib.unescape(re.sub(r"<[^>]+>", "", desc_m.group(1)).strip()) if desc_m else "",
            "count": int(count_m.group(1)) if count_m else 0,
            "cover": cover_m.group(1).strip() if cover_m else "",
        })
    return items


def extract_initial_data(html):
    m = re.search(r'<script[^>]*id=["\']videoInitialData["\'][^>]*>(.*?)</script>', html, re.S | re.I)
    if not m:
        return None
    try:
        return json.loads(m.group(1).strip())
    except Exception:
        return None


def _strip_html(s):
    s = re.sub(r"<script.*?</script>", "", s or "", flags=re.S | re.I)
    s = re.sub(r"<style.*?</style>", "", s, flags=re.S | re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html_lib.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


class PostBody(HTMLParser):
    """Convert article markup into ordered, non-executable display blocks."""
    boundaries = {"br", "p", "div", "li", "blockquote", "section", "figure", "figcaption",
                  "h1", "h2", "h3", "h4", "h5", "h6"}
    hidden = {"script", "style", "noscript", "iframe", "template"}

    def __init__(self, base, page=False):
        super().__init__()
        self.base = base
        self.blocks = []
        self.text = []
        self.skip = None
        self.page = page
        self.depth = 0
        self.container = None
        self.videos = set()

    def flush(self):
        text = "".join(self.text).strip()
        self.text.clear()
        if text:
            self.blocks.append({"type": "text", "text": text})

    def handle_data(self, data):
        if not self.skip and (not self.page or self.depth):
            self.text.append(data)

    def handle_starttag(self, tag, attrs):
        if self.skip:
            return
        if tag in self.hidden:
            self.skip = tag
            return
        a = {k: v or "" for k, v in attrs}
        classes = a.get("class", "").split()
        if self.page:
            if not self.depth:
                if not {"article-body", "hg-post-detail__body", "post-content"}.intersection(classes):
                    return
                self.container = tag
            if tag == self.container:
                self.depth += 1
        if tag in self.boundaries:
            self.flush()
        if tag == "img":
            raw = a.get("data-src") or a.get("data-original") or a.get("src") or ""
            if not raw or raw.startswith("data:"):
                raw = (a.get("data-srcset") or a.get("srcset") or "").split(",")[0].strip().split(" ")[0]
            if not raw or "/static/" in raw or "cover-placeholder" in raw:
                return
            url = urllib.parse.urljoin(self.base + "/", raw)
            if url.startswith(("https://", "http://")):
                self.flush()
                self.blocks.append({"type": "image", "url": url})
        elif "post-video-player" in classes or tag == "video":
            raw = a.get("data-video-index", str(len(self.videos)))
            if re.fullmatch("[0-9]{1,5}", raw) and int(raw) not in self.videos:
                self.flush()
                self.videos.add(int(raw))
                self.blocks.append({"type": "video", "index": int(raw)})

    def handle_endtag(self, tag):
        if self.skip:
            if tag == self.skip:
                self.skip = None
            return
        if tag in self.boundaries:
            self.flush()
        if self.page and tag == self.container and self.depth:
            self.depth -= 1


def post_content(content, base, page=False, video_url=""):
    parser = PostBody(base, page)
    parser.feed(content or "")
    parser.close()
    parser.flush()
    if video_url and not parser.videos:
        parser.blocks.append({"type": "video", "index": 0})
    images = list(dict.fromkeys(b["url"] for b in parser.blocks if b["type"] == "image"))
    return {"blocks": parser.blocks, "images": images,
            "video_indexes": [b["index"] for b in parser.blocks if b["type"] == "video"]}


def content_images(content):
    return post_content(content, DEFAULT_BASE)["images"]


def cdn_headers(data):
    cdn = data.get("cdn") or {}
    headers = {}
    if cdn.get("authKey") and cdn.get("authValue"):
        headers[str(cdn["authKey"])] = str(cdn["authValue"])
        if cdn.get("app"):
            headers["x-cdn-app"] = str(cdn["app"])
    return headers


# ==================== 站点客户端 ====================
class SiteClient:
    def __init__(self, settings, log=None):
        self.settings = settings
        self.log = log or _log_noop
        self.base = (settings.data.get("base") or DEFAULT_BASE).rstrip("/")
        self._http = self._new_http(self.base)
        self._default_http = None
        self._home_probe = None
        self._home_lock = threading.Lock()
        self._home_cache = None
        self.last_browse = ""
        self.detected = False
        self._detect_lock = threading.Lock()
        self.routes = None

    def _new_http(self, base, retries=None):
        return HttpClient(
            base,
            proxies=self.settings.proxy_urls(),
            timeout=self.settings.data.get("timeout") or TIMEOUT,
            retries=self.settings.data.get("retries") if retries is None else retries,
            log=self.log,
        )

    @property
    def http(self):
        return self._http

    def detect_base(self, force=False, failed_base=None):
        if self.detected and not force:
            return self.base
        with self._detect_lock:
            if self.detected and not force:
                return self.base
            if force and failed_base and self.detected and self.base != failed_base:
                return self.base
            candidates = []
            preferred = self.routes.candidates() if self.routes else [self.settings.data.get("base")]
            for b in preferred + list(self.settings.data.get("fallback_bases") or []) + FALLBACK_BASES:
                b = (b or "").rstrip("/")
                if b and b not in candidates:
                    candidates.append(b)
            if force and self.base in candidates:
                candidates.remove(self.base)
                candidates.append(self.base)
            for b in candidates[:4]:
                try:
                    h = self._http if b == self.base else self._new_http(b)
                    timings = []
                    raw = h.request("GET", "/", retries=0, timeout=5, max_bytes=4 << 20, page_timings=timings)
                    text = raw.decode("utf-8", "ignore")
                    if "hg-drama-card" in text or "hg-card-grid" in text or "黄果" in text:
                        self.base = b
                        self._http = h
                        self.detected = True
                        # The probe already fetched the public home page. Keep
                        # it briefly so the first browser request does not
                        # download the same document a second time.
                        self._home_probe = (b, raw, time.monotonic(), timings)
                        if self.routes:
                            self.routes.remember(b)
                        self.log("站点: %s" % b)
                        return b
                except Exception:
                    continue
            if self.routes:
                self.routes.recover()
            raise HGCoreError("无法连接站点,请检查网络或代理设置")

    def _api_get(self, path, params=None):
        base = self.base
        try:
            return self._http.api_get(path, params=params)
        except ApiRejected:
            raise
        except HGCoreError:
            self.detect_base(force=True, failed_base=base)
            return self._http.api_get(path, params=params)

    def _api_post(self, path, payload=None):
        base = self.base
        try:
            return self._http.api_post(path, payload=payload)
        except ApiRejected:
            raise
        except HGCoreError:
            self.detect_base(force=True, failed_base=base)
            return self._http.api_post(path, payload=payload)

    def _catalog_sources(self):
        # Fast mirrors can lag behind the public catalogue. Respect an explicit
        # route, and never change the playback/download client for browsing.
        if self.base != DEFAULT_BASE and not self.settings.data.get("base"):
            if getattr(self, "_default_http", None) is None:
                self._default_http = self._new_http(DEFAULT_BASE, retries=0)
            if time.monotonic() < getattr(self, "_official_retry", 0):
                yield self.base, self._http
                yield DEFAULT_BASE, self._default_http
                return
            yield DEFAULT_BASE, self._default_http
        yield self.base, self._http

    def _browse(self, base, client, path, timings, params=None):
        try:
            raw = client.request("GET", path, params=params, timeout=6 if path == "/" else 8,
                                 retries=0, max_bytes=4 << 20, page_timings=timings)
        except HGCoreError as exc:
            if base == DEFAULT_BASE and not isinstance(exc, ApiRejected):
                self._official_retry = time.monotonic() + 30
            raise
        finally:
            self.last_browse = " → ".join(timings)
        if base == DEFAULT_BASE:
            self._official_retry = 0
        return raw

    def cached_home(self, refresh=False):
        # Only the public feed is shared. Resume and library data stay separate.
        with self._home_lock:
            cached = self._home_cache
            if not refresh and cached and cached[0] == self.base and time.monotonic() - cached[1] < 60:
                return cached[2]
            if refresh:
                self._home_probe = None
            feed = self.home()
            if feed.get("source") == "site":
                self._home_cache = (self.base, time.monotonic(), feed)
            return feed

    def home(self):
        timings = []
        for base, http in self._catalog_sources():
            try:
                probe = getattr(self, "_home_probe", None)
                if probe and probe[0] == base and time.monotonic() - probe[2] < 15:
                    raw = probe[1]
                    self.last_browse = " → ".join(timings + probe[3]) + "（复用首页探测）"
                    self._home_probe = None
                else:
                    if probe and time.monotonic() - probe[2] >= 15:
                        self._home_probe = None
                    raw = self._browse(base, http, "/", timings)
                feed = parse_home(raw.decode("utf-8", "ignore"), base)
                if any(s["kind"] == "video" for s in feed["sections"]):
                    feed["site"] = base
                    return feed
            except (HGCoreError, ValueError, AssertionError) as exc:
                self.log("首页暂不可用 (%s)" % type(exc).__name__)
        # Ask for new releases explicitly when the page does not contain shelves.
        try:
            data = self._api_get("/api/videos", {"page": 1, "sort": "new"})
        except HGCoreError:
            data = {}
        videos = []
        seen = set()
        for raw_item in (data.get("items") or []) if isinstance(data, dict) else []:
            if not isinstance(raw_item, dict):
                continue
            try:
                video = _norm_video(raw_item, "latest")
            except (TypeError, ValueError, AttributeError, OverflowError):
                continue
            if video["id"] > 0 and video["id"] not in seen:
                seen.add(video["id"])
                videos.append(video)
                if len(videos) == 12:
                    break
        if not videos:
            videos = self.recent(12, include_modules=["duanju", "manju", "original"])
        if not videos:
            raise HGCoreError("首页暂时无法加载，请刷新或检查站点线路")
        return {"source": "catalog", "featured": videos[:6], "tags": [], "sections": [
            {"title": "最新更新", "kind": "video", "target": "latest", "items": videos[:12]}
        ]}

    def catalog_page(self, key, page=1, view="", slug="", keyword=""):
        """Use the public page for browsing. Library sync keeps its separate API."""
        page = max(1, min(10000, int(page)))
        kind, panel, params = "video", "", {}
        suffix = f"{page}/" if page > 1 else ""
        if key in ("duanju", "manju"):
            panel = view if view in ("latest", "random") else "hot"
            prefix = panel + "/" if panel == "random" or (page > 1 and panel == "hot") else ""
            path = f"/ai-{key}/{prefix}{suffix}"
        elif key == "original":
            prefix = view + "/" if view in ("manju", "duanju") else ""
            path = f"/original/{prefix}{suffix}"
        elif key in ("newest", "recommend"):
            path = "/" + key + ("/" + suffix if suffix else "")
        elif key in ("tag", "topic"):
            if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", slug):
                raise HGCoreError("标签或专题地址无效")
            path = f"/topics/{slug}/{suffix}" if key == "topic" else f"/tag/{slug}/" + ("page/" + suffix if suffix else "")
        elif key == "topics":
            kind = "topic"
            path = "/topics/" + ("page/" + suffix if suffix else "")
        elif key == "chigua":
            kind = "image"
            path = "/blog/" + (view + "/" if view in ("gossip", "reviews") else "")
            path += "page/" + suffix if suffix else ""
        elif key == "rank":
            view = view if view in ("potential", "recommend") else "hot"
            path = f"/ranks/{view}/"
        elif key in ("search", "post"):
            if not keyword.strip() or keyword in (".", "..") or len(keyword) > 200:
                raise HGCoreError("请输入有效的搜索关键词")
            kind = "video" if key == "search" else "image"
            part = urllib.parse.quote(keyword, safe="")
            path = f"/search/{'video' if key == 'search' else 'post'}/{part}/{suffix}"
            if view in ("hot", "new"):
                params["sort"] = view
        else:
            raise HGCoreError("未知栏目")
        timings = []
        for base, http in self._catalog_sources():
            try:
                raw = self._browse(base, http, path, timings, params)
                html = raw.decode("utf-8", "ignore")
                items, pg = parse_catalog(html, base, kind, panel)
                if not items and 'class="hg-empty' not in html and 'class="hg-search-results' not in html:
                    continue
                if key == "rank":
                    for index, item in enumerate(items, 1):
                        item['rank'] = index
                return items, pg
            except (HGCoreError, ValueError, AssertionError) as exc:
                self.log("栏目暂不可用 (%s)" % type(exc).__name__)
        # Older mirrors can still expose the original catalogue endpoints.
        if key == "search" and not view:
            return self.search(keyword, page)
        if key == "rank":
            return self.rank(view), {"pages": 1}
        if key == "topic":
            items, pages = self.topic_page(slug, page)
            return items, {"pages": pages or page}
        if key in ("duanju", "manju", "original", "chigua") and view in ("", "latest", "hot"):
            return self.module_page(key, page, sort="new" if view == "latest" else None)
        raise HGCoreError("暂时无法读取该栏目，请刷新或检查站点线路")

    def rank(self, rank_type="hot"):
        data = self._api_get(RANK_TYPES.get(rank_type, RANK_TYPES["hot"])["api"])
        items = []
        for i, it in enumerate(data.get("items") or [], 1):
            sid = int(it.get("video_id") or it.get("id") or 0)
            if not sid:
                continue
            items.append({
                "rank": it.get("rank") or i,
                "id": sid,
                "title": it.get("title") or "",
                "score": float(it.get("score") or 0),
                "ep_count": int(it.get("episode_count") or 0),
                "heat": int(it.get("metric_value") or 0),
                "cover": it.get("cover") or "",
                "tags": it.get("tags") or [],
            })
        return items[:20]

    def search(self, keyword, page=1):
        data = self._api_get("/api/search", {"q": keyword, "page": max(1, int(page))})
        return ([_norm_video(it, "search") for it in data.get("items") or []],
                data.get("pagination") or {})

    def module_page(self, module_key, page=1, sort=None):
        mod = MODULES.get(module_key)
        if not mod or mod["type"] == "topic":
            return [], {}
        params = {"page": max(1, int(page)), "size": mod.get("size", 39)}
        if sort:
            params["sort"] = sort
        if mod["type"] == "image":
            data = self._api_get(mod.get("api") or "/api/posts", params)
            return [_norm_post(it) for it in data.get("items") or []], data.get("pagination") or {}
        if mod.get("api"):
            data = self._api_get(mod["api"], params)
        else:
            params.update(mod.get("params") or {})
            data = self._api_get("/api/videos", params)
        return [_norm_video(it, module_key) for it in data.get("items") or []], data.get("pagination") or {}

    def recent(self, per_module_limit=50, include_modules=None):
        include = include_modules or [k for k in MODULES if MODULES[k]["type"] != "topic"]
        merged = {}
        for k in include:
            mod = MODULES.get(k)
            if not mod or mod["type"] == "topic":
                continue
            try:
                items, _ = self.module_page(k, page=1, sort="new")
            except Exception as e:
                self.log("最近更新 %s 失败: %s" % (mod["name"], e))
                continue
            if per_module_limit and per_module_limit > 0:
                items = items[:per_module_limit]
            for it in items:
                key = (mod["type"], it["id"])
                if key in merged:
                    if k not in merged[key]["_modules"]:
                        merged[key]["_modules"].append(k)
                    continue
                rec = dict(it)
                rec["module"] = k
                rec["_modules"] = [k]
                rec["type"] = mod["type"]
                merged[key] = rec
        return sorted(merged.values(),
                      key=lambda x: ((x.get("created_at") or ""), x["id"]), reverse=True)

    def topics(self):
        raw = self._http.request("GET", "/topics/")
        return parse_topic_list_html(raw.decode("utf-8", "ignore"))

    def topic_videos(self, slug, page=1, raise_errors=False):
        try:
            return self.topic_page(slug, page)[0]
        except HGCoreError:
            if raise_errors:
                raise
            return []

    def topic_page(self, slug, page):
        path = "/topics/%s/" % urllib.parse.quote(slug, safe="")
        if page > 1:
            path += "%d/" % page
        html = self._http.request("GET", path).decode("utf-8", "ignore")
        items = parse_video_list_html(html)
        for it in items:
            it["module"] = "topics"
            it["type"] = "video"
        pages = re.search(r'<[^>]*data-hg-pager-jump[^>]*data-pages="(\d+)"', html)
        count = re.search(r'<[^>]*hg-topic-lead__total[^>]*>[^<0-9]*(\d+)', html)
        total = int(count[1]) if count else None
        if not items and (total != 0 or page > 1):
            raise HGCoreError("专题页面未解析到作品")
        last_page = int(pages[1]) if pages else None
        if last_page is None and page == 1 and total == len({it["id"] for it in items}):
            last_page = 1
        return items, last_page

    def series(self, series_id):
        try:
            d = self._api_get("/api/videos/%s" % int(series_id))
            return self._meta_from_api(d, series_id)
        except Exception as e:
            self.log("详情接口失败(%s), 尝试网页解析" % e)
            return self._meta_from_html(series_id)

    def _meta_from_api(self, d, series_id):
        episodes = []
        for ep in d.get("episodes") or []:
            try:
                episodes.append(int(ep.get("ep_num")))
            except Exception:
                pass
        episodes = sorted(set(episodes))
        total = max(episodes) if episodes else 0
        total = max(total, int(d.get("episode_count") or 0), int(d.get("total_episodes") or 0))
        tracking = d.get("tracking") or {}
        type_id = str(tracking.get("drama_type_id") or "")
        if d.get("is_original"):
            module = "original"
        elif type_id == "25":
            module = "manju"
        else:
            module = "duanju"
        return {
            "id": int(d.get("id") or series_id),
            "title": (d.get("title") or "").strip(),
            "total": total,
            "episodes": episodes,
            "cover": d.get("cover") or "",
            "desc": d.get("description") or "",
            "score": float(d.get("score") or 0),
            "tags": d.get("tags") or [],
            "author": (d.get("author") or {}).get("name") or "",
            "author_id": (d.get("author") or {}).get("id") or d.get("user_id"),
            "created_at": d.get("created_at") or "",
            "is_original": int(d.get("is_original") or 0),
            "module": module,
            "type": "video",
        }

    def _meta_from_html(self, series_id):
        raw = self._http.request("GET", "/video/%s/" % int(series_id))
        page = raw.decode("utf-8", "ignore")
        data = extract_initial_data(page) or {}
        title = (data.get("title") or "").strip()
        if not title:
            m = re.search(r"<h1[^>]*>\s*([^<]+)", page)
            title = m.group(1).strip() if m else "series_%s" % series_id
        cover = data.get("coverSrc") or data.get("posterSrc") or ""
        if not cover:
            m = re.search(r'<meta[^>]*property="og:image"[^>]*content="([^"]+)"', page, re.I)
            if m:
                cover = m.group(1).strip()
        desc = (data.get("description") or "").strip()
        if not desc:
            m = re.search(r'<meta[^>]*name="description"[^>]*content="([^"]+)"', page, re.I)
            if m:
                desc = m.group(1).strip()
        episodes = []
        for k in (data.get("trackingEpisodes") or {}).keys():
            try:
                episodes.append(int(k))
            except Exception:
                pass
        if not episodes and data.get("ep"):
            try:
                episodes = [int(data["ep"])]
            except Exception:
                episodes = []
        tracking = data.get("tracking") or {}
        total = int(tracking.get("total_episode") or 0)
        if episodes:
            total = max(total, max(episodes))
        if total <= 0:
            total = 1
        names = " ".join((x.get("name") or "") for x in (data.get("breadcrumb") or []))
        type_id = str(tracking.get("drama_type_id") or "")
        if "原创" in names:
            module = "original"
        elif type_id == "25":
            module = "manju"
        else:
            module = "duanju"
        return {
            "id": int(series_id), "title": title, "total": total, "episodes": sorted(set(episodes)),
            "cover": cover, "desc": desc, "score": 0, "tags": data.get("tags") or [],
            "author": data.get("author") or "", "created_at": data.get("time") or "",
            "is_original": 1 if module == "original" else 0, "module": module,
            "type": "video",
        }

    def playback(self, series_id, ep):
        err = ""
        paths = ["/api/videos/%s/episodes/%s/playback" % (int(series_id), int(ep))]
        if int(ep) == 1:
            paths.append("/api/videos/%s/playback" % int(series_id))
        for path in paths:
            try:
                d = self._api_post(path, {})
                streams = d.get("streams") or {}
                url = (streams.get("main") or streams.get("hevc") or
                       streams.get("preview") or d.get("video_url") or "")
                url = _first_url(url)
                if url:
                    if url.startswith("//"):
                        url = "https:" + url
                    elif url.startswith("/"):
                        url = self.base + url
                    headers = cdn_headers(d)
                    lines = {}
                    for name in ("main", "hevc"):
                        raw_url = _first_url(streams.get(name))
                        if raw_url:
                            lines[name] = urllib.parse.urljoin(self.base + "/", raw_url)
                    if not lines:
                        lines["preview" if streams.get("preview") else "main"] = url
                    return {"url": url, "headers": headers, "lines": lines}
                err = "接口无播放地址"
            except Exception as e:
                err = str(e)
        try:
            raw = self._http.request("GET", "/video/%s/" % int(series_id))
            data = extract_initial_data(raw.decode("utf-8", "ignore")) or {}
            ep_srcs = data.get("epPlaySrcs") or {}
            url = _first_url(ep_srcs.get(str(ep)) or ep_srcs.get(ep) or "")
            if not url and int(ep) == 1:
                url = data.get("videoSrc") or data.get("previewSrc") or ""
            if url:
                return {"url": url, "headers": {}}
        except Exception as e:
            err = str(e)
        raise HGCoreError("第%s集播放地址获取失败: %s" % (ep, err))

    def post_playback(self, post_id, index):
        if post_id <= 0 or not 0 <= index <= 99999:
            raise HGCoreError("无效的文章视频编号")
        try:
            data = self._api_post("/api/posts/%d/playback" % post_id, {})
        except ApiRejected:
            raise
        except HGCoreError:
            if index:
                raise
            data = {}
        for video in data.get("videos") or []:
            if str(video.get("index")) == str(index) and video.get("url"):
                return {"url": urllib.parse.urljoin(self.base + "/", video["url"]),
                        "headers": cdn_headers(data)}
        if index == 0 and not data.get("videos"):
            direct = self.post(post_id).get("video_url")
            if direct:
                return {"url": urllib.parse.urljoin(self.base + "/", direct), "headers": {}}
        raise HGCoreError("这段视频暂不可用")

    def post(self, post_id):
        try:
            d = self._api_get("/api/posts/%s" % int(post_id))
            content = d.get("content") or ""
            body = post_content(content, self.base, video_url=d.get("video_url"))
            images = body["images"]
            cover = d.get("cover") or ""
            if not images and cover:
                images = [cover]
            return {
                "id": int(d.get("id") or post_id),
                "title": (d.get("title") or "").strip() or "post_%s" % post_id,
                "desc": _strip_html(d.get("desc") or d.get("description") or ""),
                **body, "images": images,
                "cover": cover,
                "video_url": d.get("video_url") or "",
                "tags": d.get("tags") or [],
                "author": (d.get("author") or {}).get("name") or "",
                "author_id": (d.get("author") or {}).get("id") or d.get("user_id"),
                "created_at": d.get("publish_time") or d.get("created_at") or "",
                "type": "image",
            }
        except Exception as e:
            self.log("吃瓜接口失败(%s), 尝试网页解析" % e)
        raw = self._http.request("GET", "/archives/%s/" % int(post_id))
        page = raw.decode("utf-8", "ignore")
        title_m = re.search(r"<h1[^>]*>\s*([^<]+)", page) or \
                  re.search(r'<meta[^>]*property="og:title"[^>]*content="([^"]+)"', page)
        title = html_lib.unescape(title_m.group(1).strip()) if title_m else "post_%s" % post_id
        desc_m = re.search(r'<meta[^>]*name="description"[^>]*content="([^"]+)"', page) or \
                 re.search(r'<meta[^>]*property="og:description"[^>]*content="([^"]+)"', page)
        desc = html_lib.unescape(desc_m.group(1).strip()) if desc_m else ""
        return {
            "id": int(post_id), "title": title, "desc": desc,
            **post_content(page, self.base, page=True), "cover": "", "video_url": "",
            "tags": [], "author": "", "created_at": "", "type": "image",
        }

    def image_bytes(self, url, *, preview=False):
        raw = self._http.get_image(url) if preview else self._http.get_bytes(url, prefer_direct=True)
        if not raw:
            raise HGCoreError("图片下载失败")
        data, ext = decode_image(raw)
        if not data:
            raise HGCoreError("图片解密失败")
        return data, ext


def _first_url(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        for x in value:
            u = _first_url(x)
            if u:
                return u
    if isinstance(value, dict):
        for k in ("url", "src", "main", "m3u8", "video_url"):
            if k in value:
                u = _first_url(value[k])
                if u:
                    return u
    return ""


# ==================== 图片解密 ====================
def _v0(s):
    return "".join(chr(int(x)) for x in s.split("_"))


_KEY = _v0(COVER_MEDIA_KEY_RAW).encode()
_IV = _v0(COVER_MEDIA_IV_RAW).encode()


def _strip_pkcs7(data):
    if not data:
        return data
    n = data[-1]
    if 1 <= n <= 16 and data[-n:] == bytes([n]) * n:
        return data[:-n]
    return data


def image_ext(data):
    if not data:
        return ""
    if data[:2] == b"\xff\xd8":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:2] == b"BM":
        return "bmp"
    return ""


def decode_image(raw):
    if not raw:
        return None, ""
    ext = image_ext(raw)
    if ext:
        return raw, ext
    if len(raw) % 16 == 0:
        try:
            data = aes_cbc_decrypt(_KEY, _IV, raw)
        except Exception:
            return None, ""
        ext = image_ext(data)
        if ext:
            return _strip_pkcs7(data), ext
    return None, ""
