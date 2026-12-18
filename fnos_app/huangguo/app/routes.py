"""NAS-side site discovery, ranking and playback diagnostics."""
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from hg_common import DEFAULT_BASE, HGCoreError
from hg_download import _atomic_write
from hg_site import HttpClient
from playback import Playlist, trusted_hosts

PUBLISH = "https://huangguoai.pages.dev"
ROOTS = {"gcnvuvpqf.cc", "ebjztzjm.cc"}
CLOUD = ("https://d2f1636icqru0f.cloudfront.net", "https://d2prlw64zv3q3a.cloudfront.net")
SEEDS = [DEFAULT_BASE, *CLOUD]


def trusted(url):
    return isinstance(url, str) and (url in SEEDS or (
        re.fullmatch(r"https://[a-z0-9]{2,12}\.[a-z0-9]+\.cc", url)
        and url.split(".", 1)[1] in ROOTS))


def mirrors(script):
    def array(name):
        match = re.search(r"\b" + name + r"\s*=\s*\[([^\]]+)\]", script)
        return re.findall(r"""['"]([a-z0-9.]+)/?['"]""", match[1]) if match else []
    names = [n for n in array("subdomains") if re.fullmatch("[a-z0-9]{2,12}", n)]
    roots = [r for r in array("urls") if r in ROOTS]
    if not names or not roots:
        raise HGCoreError("发布页未返回已核验的镜像域名")
    return list(dict.fromkeys(SEEDS + ["https://" + n + "." + roots[i % len(roots)]
                                     for i, n in enumerate(names[:16])]))


class Routes:
    def __init__(self, state, path):
        self.state = state
        self.path = path
        self.lock = threading.RLock()
        self.busy = ""
        self.pending_speed = False
        self.warning = ""
        self.checked = 0
        self.video = {}
        self.results = {}
        try:
            cache = json.loads(path.read_text("utf-8"))
            self.sites = list(dict.fromkeys(SEEDS + [u for u in cache["sites"] if trusted(u)]))[:19]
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
                if queue and action == "speed":
                    self.pending_speed = True
                return False
            self.busy, self.warning = action, ""
        threading.Thread(target=self.run, args=(action,), daemon=True).start()
        return True

    def http(self, base):
        return HttpClient(base, proxies=self.state.settings.proxy_urls(), retries=0, timeout=5)

    def discover(self):
        http = self.http(PUBLISH)
        page = http.request("GET", "/").decode("utf8", "ignore")
        src = re.search(r"""src=["']/?(publish\.js(?:\?[\w.-]+)?)["']""", page)
        if not src:
            raise HGCoreError("发布页格式已变化")
        return mirrors(http.request("GET", "/" + src[1]).decode("utf8", "ignore"))

    def measure(self, url):
        try:
            start = time.monotonic()
            data = self.http(url).api_get("/api/ranks/hot")
            if data.get("items"):
                return max(1, round((time.monotonic() - start) * 1000))
        except Exception:
            pass
        return None

    def test_video(self, site):
        items = site.rank("hot")
        if not items:
            raise HGCoreError("没有可检测的剧集")
        source = site.playback(items[0]["id"], 1)
        pl = Playlist(source, site.base, self.state.settings.proxy_urls(),
                      trusted_hosts(self.state.playback.host_file))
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
                self.video = {}
                self.state.reset_client(force=True)
                self.warning = self.state.client_error
                return
            if action == "video":
                site = self.state.get_client()
                slots = self.state.media.slots
                if not slots.acquire(False):
                    raise HGCoreError("播放连接已满，请稍后检测")
                try:
                    self.test_video(site)
                finally:
                    slots.release()
                self.video = dict(site=site.base, ok=True, at=time.time(), text="播放列表和首个分片可访问")
                return
            if action == "refresh":
                try:
                    found = self.discover()
                    with self.lock:
                        self.sites = found
                        self.save()
                except Exception:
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
                self.warning = "全部线路检测失败，请检查 NAS 网络与代理"
            elif base == self.state.settings.data.get("base"):
                chosen = base if base in valid else min(valid, key=results.get)
                self.state.use_site(chosen, base)
        except Exception as exc:
            if action == "video":
                self.video = dict(site=getattr(site, "base", None), ok=False, at=time.time(),
                                  text=str(exc)[:90] if isinstance(exc, HGCoreError) else "视频源连接失败")
            else:
                self.warning = "测速失败，请稍后重试"
        finally:
            with self.lock:
                self.busy = ""
                if self.pending_speed:
                    self.pending_speed = False
                    self.launch("speed")
