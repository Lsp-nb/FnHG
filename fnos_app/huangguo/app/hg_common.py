from pathlib import Path
import json
import os
import threading
import tempfile
import time

import fn_access

# ==================== 配置 ====================
DEFAULT_BASE = "https://huangguoai.com"
FALLBACK_BASES = [
    "https://huangguoai.com",
    "https://www.huangguoai.com",
]
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9",
}
TIMEOUT = 25
MAX_RETRY = 2
MAX_PAGES_PER_MODULE = 100
MAX_TOPIC_PAGES = 10
VIDEO_EXTS = (".mp4", ".mkv", ".ts", ".avi", ".flv", ".webm", ".mov", ".m4v")
MIN_VIDEO_SIZE = 10000

_RECORDS_LOCK = threading.Lock()

COVER_MEDIA_KEY_RAW = "102_53_100_57_54_53_100_102_55_53_51_51_54_50_55_48"
COVER_MEDIA_IV_RAW = "57_55_98_54_48_51_57_52_97_98_99_50_102_98_101_49"

MODULES = {
    "duanju": {
        "path": "/ai-duanju/", "name": "AI 成人短剧", "type": "video",
        "api": "/api/videos/category/ai-duanju", "size": 39,
    },
    "manju": {
        "path": "/ai-manju/", "name": "AI 成人漫剧", "type": "video",
        "api": "/api/videos/category/ai-manju", "size": 39,
    },
    "original": {
        "path": "/original/", "name": "黄果原创", "type": "video",
        "api": None, "params": {"is_original": 1}, "size": 39,
    },
    "topics": {
        "path": "/topics/", "name": "专题", "type": "topic", "size": 0,
    },
    "chigua": {
        "path": "/chigua/", "name": "黄果吃瓜", "type": "image",
        "api": "/api/posts", "size": 100,
    },
}

RANK_TYPES = {
    "hot": {"name": "热播榜", "api": "/api/ranks/hot"},
    "potential": {"name": "潜力榜", "api": "/api/ranks/potential"},
    "recommend": {"name": "推荐榜", "api": "/api/ranks/recommend"},
}

TAGS = {
    "dushi": "都市", "chongsheng": "重生", "chuanyue": "穿越", "xitong": "系统",
    "jiedi": "姐弟", "xiaoyuan": "校园", "tongxue": "同学", "xiangcun": "乡村",
    "qihuan": "奇幻", "xuanhuan": "玄幻", "xianxia": "仙侠", "wuxia": "武侠",
    "gufeng": "古风", "mori": "末日", "yiyuan": "医院",
    "gaoyanzhi": "高颜值", "duanfa": "短发",
    "juru": "巨乳", "meiru": "美乳", "pinru": "贫乳", "fenxue": "粉穴",
    "baihu": "白虎", "youmao": "有毛",
    "houru": "后入", "qicheng": "骑乘", "koujiao": "口交",
    "tianyin": "舔阴", "shoujiao": "手交", "zhengchangwei": "正常位",
    "luanlun": "乱伦", "shunv": "熟女", "lvmao": "绿帽", "dananzhu": "大男主",
    "muxi": "母子", "lingyi": "灵异", "nantong": "男同", "baihe": "百合",
    "oumei": "欧美", "huanlian": "换脸", "mogai": "魔改",
}


class HGCoreError(Exception):
    pass


class Cancelled(Exception):
    pass


def _log_noop(msg):
    pass


# ==================== 设置 ====================
class Settings:
    def __init__(self, state_dir, default_download_dir):
        self.state_dir = Path(state_dir)
        self.default_download_dir = Path(default_download_dir)
        self.path = self.state_dir / "config.json"
        self.lock = threading.RLock()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.default_download_dir.mkdir(parents=True, exist_ok=True)
        self._uses_api = bool(os.environ.get("TRIM_API_TOKEN"))
        self._access_expires = 0.0
        self.accessible_paths = [] if self._uses_api else self._read_accessible_paths()
        self.data = self._defaults()
        self.load()

    @staticmethod
    def _read_accessible_paths():
        raw = os.environ.get("TRIM_DATA_ACCESSIBLE_PATHS", "") or ""
        paths = []
        for item in raw.split(os.pathsep):
            item = item.strip()
            if not item:
                continue
            try:
                p = fn_access.folder_path(item)
            except ValueError:
                continue
            if p not in paths:
                paths.append(p)
        return paths

    def refresh_access(self):
        """Replace the extra roots with the current fnOS shared grants."""
        with self.lock:
            if not self._uses_api and not os.environ.get("TRIM_API_TOKEN"):
                # The launch-time list is independent of the front-end SDK.
                return False
            self._uses_api = True
            paths = fn_access.shared_folders()
            # Never union a stale environment snapshot with newer grants. On
            # failure only the app's own data-share remains available.
            self.accessible_paths = paths or []
            self._access_expires = time.monotonic() + 2
            return paths is not None

    def refresh_access_info(self):
        """Report the source of trusted grants separately from picker eligibility."""
        with self.lock:
            live = self.refresh_access()
            version = fn_access.system_version()
            return {
                'access_mode': 'live' if live else ('unavailable' if self._uses_api else 'startup'),
                'system_version': '%d.%d.%04d' % version if version else '',
                'picker_supported': live or version is None or version >= (1, 2, 401),
            }

    def _defaults(self):
        return {
            "base": "",  # Empty selects the fastest healthy route.
            "route_mode": "auto",
            "fallback_bases": list(FALLBACK_BASES),
            "proxy": "",
            "proxies": [],
            "output_dir": "",
            "ffmpeg": "",
            "workers": 4,
            "retries": MAX_RETRY,
            "timeout": TIMEOUT,
            "max_pages": MAX_PAGES_PER_MODULE,
        }

    def load(self):
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if raw.get("base") == DEFAULT_BASE and "route_mode" not in raw:
                    raw["base"] = ""
                for k, v in raw.items():
                    if k in self.data:
                        self.data[k] = v
        except Exception:
            pass

    def save(self, updates=None):
        with self.lock:
            candidate = dict(self.data)
            if updates:
                candidate.update({k: v for k, v in updates.items() if k in candidate})
            f = tempfile.NamedTemporaryFile(dir=self.state_dir, encoding="utf-8", mode="w", delete=False)
            tmp = Path(f.name)
            try:
                with f:
                    json.dump(candidate, f, ensure_ascii=False, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, self.path)
                self.data = candidate
            finally:
                tmp.unlink(missing_ok=True)

    def proxy_urls(self):
        with self.lock:
            raw = self.data.get("proxies")
            if isinstance(raw, str):
                raw = [x.strip() for x in raw.splitlines()]
            if not isinstance(raw, list):
                raw = []
            urls = [str(x).strip() for x in raw if str(x).strip()]
            if not urls:
                one = str(self.data.get("proxy") or "").strip()
                if one:
                    urls = [one]
            return urls

    def allowed_roots(self):
        with self.lock:
            roots = [self.default_download_dir.resolve()]
            for p in self.accessible_paths:
                try:
                    # A link substituted for a granted directory must not
                    # promote its target to another authorised root.
                    if p.resolve() == p and p not in roots:
                        roots.append(p)
                except (OSError, RuntimeError, ValueError):
                    continue
            return roots

    def public(self):
        with self.lock:
            data = dict(self.data)
            data["proxies"] = self.proxy_urls()
            data["accessible_paths"] = [str(p) for p in self.accessible_paths]
            data["allowed_roots"] = [str(p) for p in self.allowed_roots()]
            data["download_dir"] = str(self.default_download_dir)
            return data

    def output_root(self, create=True, *, candidate=None):
        with self.lock:
            value = self.data.get("output_dir") if candidate is None else candidate
            raw = str(value or "").strip()
            if raw:
                p = Path(raw).expanduser()
                root = p if p.is_absolute() else (self.default_download_dir / p)
            else:
                root = self.default_download_dir
            root = root.resolve()
            if not root.is_relative_to(self.default_download_dir.resolve()):
                # Recheck writes and configuration changes immediately. Playback
                # can make many read-only range requests for the same file.
                if create or candidate is not None or time.monotonic() >= self._access_expires:
                    self.refresh_access()
                if not any(root.is_relative_to(a) for a in self.allowed_roots()):
                    raise HGCoreError("输出目录未获授权或授权已失效，请在下载设置中重新授权，或使用默认目录。")
            if create:
                root.mkdir(parents=True, exist_ok=True)
                if not os.access(root, os.W_OK | os.X_OK):
                    raise HGCoreError("输出目录无法写入，请检查飞牛中的读写权限。")
            return root


def _noop(*args, **kwargs):
    pass
