"""NAS-side site discovery, ranking and playback diagnostics."""
import json
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit

from hg_common import DEFAULT_BASE, HGCoreError
from hg_download import _atomic_write
from hg_site import HttpClient, _first_url

GITHUB = "https://huangguotv.github.io"
GITLAB = "https://gitlab.com"
GITLAB_README = "/huangguotv/huangguotv/-/raw/main/README.md"
PUBLISHERS = (GITHUB, GITLAB, "https://huangguo88.pages.dev", "https://huang-guo.pages.dev")
BACKUP = "https://huangguoai.pages.dev"
ROOTS = {"qgfhbtzekrm.cc", "kovhqpvfbfi.cc", "gcnvuvpqf.cc", "ebjztzjm.cc"}
CLOUD = ("https://d2f1636icqru0f.cloudfront.net", "https://d2prlw64zv3q3a.cloudfront.net")
SEEDS = [DEFAULT_BASE, *CLOUD]
MAX_SITES = 19
MIRROR = re.compile(r"https://[a-z0-9]{2,12}\.([a-z0-9]{1,63}\.cc)")


def trusted(url, roots=ROOTS):
    return isinstance(url, str) and (url in SEEDS or (
        MIRROR.fullmatch(url) and url.split(".", 1)[1] in roots))


def published_urls(script, publisher):
    if publisher == GITLAB:
        return re.findall(r"\]\((https://[a-z0-9.]+)/?\)", script)
    if publisher == GITHUB:
        lines = re.search(r"\bSPEED_LINES\s*=\s*\[([^\]]+)\]", script)
        return re.findall(r"""\burl\s*:\s*['"](https://[a-z0-9.]+)/?['"]""", lines[1]) if lines else []

    def array(name):
        match = re.search(r"\b" + name + r"\s*=\s*\[([^\]]+)\]", script)
        return re.findall(r"""['"]([a-z0-9.]+)/?['"]""", match[1]) if match else []
    names = [n for n in array("subdomains") if re.fullmatch("[a-z0-9]{2,12}", n)]
    roots = [r for r in array("urls") if re.fullmatch(r"[a-z0-9]{1,63}\.cc", r)]
    if not roots:
        return []
    return ["https://" + n + "." + roots[i % len(roots)]
            for i, n in enumerate(names[:MAX_SITES - len(SEEDS)])]


def verified_sites(pages):
    # The pages.dev copies are one source. Require independent confirmation
    # before using a new root, and never trust unknown roots from disk alone.
    groups = {}
    for publisher, urls in pages.items():
        group = publisher if publisher in (GITHUB, GITLAB) else "pages.dev"
        roots = groups.setdefault(group, set())
        for url in urls:
            match = MIRROR.fullmatch(url)
            if match:
                roots.add(match[1])
    votes = Counter(root for group in groups.values() for root in group)
    verified = ROOTS | {root for root, count in votes.items() if count >= 2}
    urls = [url for page in pages.values() for url in page if trusted(url, verified)]
    return list(dict.fromkeys(SEEDS + urls))[:MAX_SITES]


class Routes:
    def __init__(self, state, path):
        self.state = state
        self.path = path
        self.lock = threading.RLock()
        self.busy = ""
        self.pending = ""
        self.opening = False
        self.refresh_after = 0
        self.warning = ""
        self.checked = 0
        self.video = {}
        self.results = {}
        try:
            cache = json.loads(path.read_text("utf-8"))
            self.sites = list(dict.fromkeys(SEEDS + [u for u in cache["sites"] if trusted(u)]))[:MAX_SITES]
            self.last = cache.get("last") if cache.get("last") in self.sites else ""
        except (ValueError, OSError, KeyError, TypeError, AttributeError):
            self.sites, self.last = SEEDS[:], ""

    def save(self):
        try:
            _atomic_write(self.path, json.dumps(dict(sites=self.sites, last=self.last)).encode())
        except OSError:
            self.warning = "线路缓存写入失败"

    def remember(self, url):
        with self.lock:
            if url in self.sites and url != self.last:
                self.last = url
                self.save()

    def candidates(self):
        with self.lock:
            base = self.state.settings.data.get("base")
            urls = sorted(self.sites, key=lambda u: self.results.get(u) or float("inf"))
            return list(dict.fromkeys(filter(None, [base, self.last, *urls])))

    def status(self):
        with self.lock:
            return dict(busy=self.busy, warning=self.warning, checked=self.checked,
                        video=self.video if self.video.get("site") == getattr(self.state.client, "base", None) else {},
                        sites=[dict(url=u, ms=self.results.get(u),
                        tested=u in self.results) for u in self.candidates()])

    def launch(self, action, *, queue=False):
        if action not in ("refresh", "speed", "video", "reconnect"):
            raise HGCoreError("未知线路操作")
        with self.lock:
            if self.busy:
                if queue and action == "speed" and not self.pending:
                    self.pending = "speed"
                return False
            self.busy = action
            if action != "video":
                self.warning = ""
            if action == "refresh":
                self.refresh_after = time.monotonic() + 300
        threading.Thread(target=self.run, args=(action,), daemon=True).start()
        return True

    def on_open(self):
        """Share a refresh and subsequent video probe across concurrent opens."""
        with self.lock:
            if self.opening:
                return
            self.opening = True
            if not self.busy:
                self.launch("refresh")
            elif self.busy != "refresh":
                # A refresh includes a speed test, so it covers any queued one.
                self.pending = "refresh"

    def recover(self):
        # Concurrent player requests should trigger at most one background scan.
        with self.lock:
            if time.monotonic() >= self.refresh_after:
                self.launch("refresh")

    def http(self, base):
        return HttpClient(base, proxies=self.state.settings.proxy_urls(), retries=0, timeout=5)

    def discover_from(self, publisher):
        http = self.http(publisher)
        if publisher == GITLAB:
            readme = http.request("GET", GITLAB_README, max_bytes=512 << 10)
            return published_urls(readme.decode("utf8", "ignore"), publisher)
        page = http.request("GET", "/", max_bytes=512 << 10).decode("utf8", "ignore")
        src = re.search(r"""\bsrc\s*=\s*["']/?(publish\.js(?:\?[\w.=&-]+)?)["']""", page)
        if not src:
            raise HGCoreError("发布页格式已变化")
        script = http.request("GET", "/" + src[1], max_bytes=512 << 10)
        return published_urls(script.decode("utf8", "ignore"), publisher)

    def discover(self):
        def read(publisher):
            try:
                return self.discover_from(publisher)
            except (HGCoreError, OSError):
                return []

        with ThreadPoolExecutor(max_workers=4) as pool:
            pages = dict(zip(PUBLISHERS, pool.map(read, PUBLISHERS)))
        sites = verified_sites(pages)
        if sites == SEEDS:
            pages[BACKUP] = read(BACKUP)
            sites = verified_sites(pages)
        if sites == SEEDS:
            raise HGCoreError("发布页未返回已核验的镜像域名")
        return sites

    def measure(self, url):
        try:
            start = time.monotonic()
            data = self.http(url).api_get("/api/ranks/hot")
            if data.get("items"):
                return max(1, round((time.monotonic() - start) * 1000))
        except Exception:
            pass
        return None

    def confirm_media_host(self, site, host, sid, ep, post_index=None):
        # Never use the editable custom URL as a second vote. Check the same
        # episode on a different verified mirror without sending CDN credentials.
        with self.lock:
            if site not in self.sites:
                return False
            mirrors = [u for u in self.candidates() if u in self.sites and u != site]
            mirrors.sort(key=lambda u: (not self.results.get(u), u in SEEDS))
        if post_index is None:
            path = f"/api/videos/{sid}/episodes/{ep}/playback"
        else:
            path = f"/api/posts/{sid}/playback"
        for mirror in mirrors[:3]:
            try:
                http = self.http(mirror)
                raw = http.request("POST", path, json_body={}, headers={"Accept": "application/json"},
                                   max_bytes=512 << 10, allow_redirects=False, timeout=3)
                data = HttpClient._parse_api(raw, path)
                if post_index is None:
                    streams = data.get("streams") or {}
                    urls = [_first_url(streams.get(k)) for k in ("main", "hevc", "preview")]
                    urls.append(data.get("video_url"))
                else:
                    urls = [item.get("url") for item in data.get("videos", [])
                            if str(item.get("index")) == str(post_index)]
                for value in urls:
                    if not isinstance(value, str) or not value:
                        continue
                    parsed = urlsplit(urljoin(mirror + "/", value))
                    if parsed.scheme == "https" and parsed.netloc.lower() in (host, host + ":443"):
                        return True
            except (HGCoreError, OSError, ValueError, TypeError, AttributeError):
                continue
        self.recover()
        return False

    def test_video(self, site):
        items = site.rank("hot")
        if not items:
            raise HGCoreError("没有可检测的剧集")
        source = site.playback(items[0]["id"], 1)
        pl = self.state.playback.prepare(site, source, source["url"], items[0]["id"], 1)
        key = "0"
        for _ in range(3):
            data, mime, _ = pl.fetch(key, "bytes=0-1023" if key != "0" else None)
            if mime == "application/octet-stream":
                if not data or data.lstrip().startswith((b"<", b"{")):
                    raise HGCoreError("分片无效")
                return
            key = next((line for line in data.decode().splitlines() if line.isdecimal()), None)
            if not key:
                break
        raise HGCoreError("播放列表没有可检测的分片")

    def run(self, action):
        site = None
        try:
            if action == "reconnect":
                with self.lock:
                    self.video = {}
                self.state.reset_client(force=True)
                with self.lock:
                    self.warning = self.state.client_error
                return
            if action == "video":
                site = self.state.get_client()
                slots = self.state.playback.slots
                if not slots.acquire(False):
                    raise HGCoreError("播放连接已满，请稍后检测")
                try:
                    self.test_video(site)
                except HTTPError as exc:
                    exc.close()
                    raise HGCoreError(f"视频源请求失败（HTTP {exc.code}）") from exc
                finally:
                    slots.release()
                with self.lock:
                    self.video = dict(site=site.base, ok=True, at=time.time(), text="播放列表和首个分片可访问")
                return
            if action == "refresh":
                try:
                    found = self.discover()
                    with self.lock:
                        self.sites = found
                        if self.last not in found:
                            self.last = ""
                        self.save()
                except Exception:
                    with self.lock:
                        self.warning = "发布页更新失败，已沿用缓存或内置线路"
            base = self.state.settings.data.get("base")
            urls = self.candidates()
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = dict(zip(urls, pool.map(self.measure, urls)))
            with self.lock:
                self.results = results
                self.checked = time.time()
            valid = [url for url in urls if results[url]]
            if not valid:
                with self.lock:
                    self.warning = "全部线路检测失败，请检查 NAS 网络与代理"
            elif base == self.state.settings.data.get("base"):
                chosen = base if base in valid else min(valid, key=results.get)
                self.state.use_site(chosen, base)
        except Exception as exc:
            with self.lock:
                if action == "video":
                    self.video = dict(site=getattr(site, "base", None), ok=False, at=time.time(),
                                      text=str(exc)[:90] if isinstance(exc, HGCoreError) else "视频源连接失败")
                else:
                    self.warning = "测速失败，请稍后重试"
        finally:
            with self.lock:
                self.busy = ""
                if self.pending:
                    # Apply settings changes before probing the selected site.
                    follow_up, self.pending = self.pending, ""
                    self.launch(follow_up)
                elif self.opening:
                    if action == "video":
                        self.opening = False
                    else:
                        self.launch("video")
