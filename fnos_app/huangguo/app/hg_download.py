from collections import deque
from pathlib import Path
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
from hg_common import (Cancelled, HEADERS, HGCoreError, MAX_RETRY, MIN_VIDEO_SIZE, VIDEO_EXTS, _RECORDS_LOCK, _log_noop)

# ==================== 文件夹与续传 ====================
def safe_name(text):
    text = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", text or "").strip()
    name = text[:80].encode("utf-8")[:220].decode("utf-8", "ignore").rstrip(" .")
    return name or "unknown"


def _folder_marker(folder):
    marker = Path(folder) / ".folder_id.txt"
    if marker.is_symlink() or not marker.is_file():
        return None
    try:
        return marker.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return None


def _folder_matches_id(folder, series_id):
    return series_id is not None and _folder_marker(folder) == str(series_id)


def _legacy_kind(folder):
    try:
        for path in folder.iterdir():
            if re.search(r"_EP\d+\.mp4$", path.name, re.I):
                return "series"
            if re.fullmatch(r"\d+\.(jpg|jpeg|png|gif|webp)", path.name, re.I):
                return "post"
    except OSError:
        return None
    return None


def _checked_folder(root, folder):
    if folder.is_symlink() or folder.resolve().parent != root:
        raise HGCoreError("条目目录必须位于输出目录内且不能是链接")
    return folder


def resolve_output_folder(root, title, series_id=None, prefix="", kind="series"):
    root = Path(root).resolve()
    base_name = safe_name((prefix + title).strip() or ("unknown_%s" % series_id))
    candidate = _checked_folder(root, root / base_name)
    key = "%s:%s" % (kind, series_id)
    if candidate.is_dir() and _folder_matches_id(candidate, key):
        return candidate

    # 旧版只存数字 ID。仅复用同名旧目录，或有集号可确认的已改名短剧目录。
    legacy = None
    if series_id is not None and root.is_dir():
        for d in root.iterdir():
            if d.is_symlink() or not d.is_dir():
                continue
            marker_id = _folder_marker(d)
            if marker_id == key:
                return _checked_folder(root, d)
            if marker_id == str(series_id):
                old_kind = _legacy_kind(d)
                if d == candidate and old_kind in (None, kind):
                    legacy = d
                elif legacy is None and old_kind == kind:
                    legacy = d
    if legacy is not None:
        return _checked_folder(root, legacy)
    marker = candidate / ".folder_id.txt"
    if not candidate.exists() or (candidate.is_dir() and not marker.exists() and not marker.is_symlink()):
        return candidate
    for i in range(2, 1000):
        folder = root / ("%s_%d" % (base_name, i))
        if not folder.is_symlink() and not folder.exists():
            return _checked_folder(root, folder)
    raise HGCoreError("同名目录过多，无法创建条目目录")


def _atomic_write(path, data, fsync=False):
    f = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(f.name)
    try:
        with f:
            f.write(data)
            if fsync:
                f.flush()
                os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def write_folder_marker(folder, series_id, kind="series"):
    key = "%s:%s" % (kind, series_id)
    if not _folder_matches_id(folder, key):
        _atomic_write(Path(folder) / ".folder_id.txt", key.encode("utf-8"))


_EP_PATTERNS = (
    re.compile(r"_EP([0-9]{1,6})$", re.I),
    re.compile(r"(?i)(?:^|[_\-\s.])EP?(\d{1,4})(?:[_\-\s.]|$)"),
    re.compile(r"第\s*(\d{1,4})\s*[集话]"),
    re.compile(r"(?i)S\d{1,2}E(\d{1,4})"),
    re.compile(r"^(\d{1,4})$"),
    re.compile(r"[_\-\s.](\d{1,4})$"),
)


def _ep_from_filename(name):
    stem = Path(name).stem
    for pat in _EP_PATTERNS:
        m = pat.search(stem)
        if m:
            try:
                return int(m.group(1))
            except Exception:
                continue
    return None


def _looks_like_video(path, min_size=MIN_VIDEO_SIZE):
    try:
        path = Path(path)
        if not path.is_file() or path.stat().st_size < min_size:
            return False
        with path.open("rb") as f:
            head = f.read(64)
        ext = path.suffix.lower()
        if ext in (".mp4", ".m4v", ".mov"):
            return (b"ftyp" in head) or (b"moov" in head) or (b"mdat" in head)
        if ext == ".ts":
            return head[:1] == b"\x47"
        if ext in (".mkv", ".webm"):
            return head[:4] == b"\x1aE\xdf\xa3"
        if ext == ".avi":
            return head[:4] == b"RIFF"
        if ext == ".flv":
            return head[:3] == b"FLV"
        return True
    except Exception:
        return False


def scan_downloaded_eps(folder, eps):
    wanted = set(int(e) for e in eps)
    found = {}
    folder = Path(folder)
    if not folder.is_dir():
        return found
    for p in folder.iterdir():
        try:
            if p.is_symlink() or not p.is_file() or p.suffix.lower() not in VIDEO_EXTS:
                continue
            if ".part" in p.name.lower():
                continue
            ep = _ep_from_filename(p.name)
            if ep is None or ep not in wanted:
                continue
            if not _looks_like_video(p):
                continue
            prev = found.get(ep)
            if prev is None or p.stat().st_size > prev.stat().st_size:
                found[ep] = p
        except OSError:
            continue
    return found


def merge_duplicate_folders(primary, series_id=None, log=None):
    log = log or _log_noop
    primary = Path(primary)
    root = primary.parent
    key = "series:%s" % series_id
    if series_id is None or primary.is_symlink() or not _folder_matches_id(primary, key):
        return []
    moved = []
    for d in root.iterdir():
        if d == primary or d.is_symlink() or not d.is_dir() or not _folder_matches_id(d, key):
            continue
        try:
            entries = list(d.iterdir())
        except OSError as exc:
            log("无法读取重复目录 %s: %s" % (d.name, exc))
            continue
        before = len(moved)
        dups = 0
        for p in entries:
            try:
                if p.is_symlink() or not p.is_file():
                    continue
                name = p.name
                if name == ".folder_id.txt" or ".part" in name.lower():
                    continue
                if p.suffix.lower() in VIDEO_EXTS:
                    if not _looks_like_video(p):
                        continue
                elif not (name.lower().startswith("cover.") or name == "m3u8_list.txt"):
                    continue
                dest = primary / name
                if dest.exists() or dest.is_symlink():
                    dups += 1
                    continue
                shutil.move(str(p), str(dest))
                moved.append((d.name, name))
            except OSError as exc:
                log("合并 %s 失败: %s" % (p.name, exc))
        if dups:
            log("%s 中有 %d 个同名文件未覆盖,已保留" % (d.name, dups))
        if len(moved) == before:
            continue
        try:
            leftovers = [x for x in d.iterdir() if x.name != ".folder_id.txt"]
            if not leftovers:
                (d / ".folder_id.txt").unlink(missing_ok=True)
                d.rmdir()
        except Exception:
            pass
    return moved


def parse_ep_range(text, total):
    text = (text or "").strip().lower()
    if text in ("all", "a", "*", "全部", ""):
        return list(range(1, int(total) + 1))
    result = set()
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            try:
                a, b = int(a), int(b)
            except ValueError:
                continue
            if a > b:
                a, b = b, a
            for i in range(max(1, a), min(int(total), b) + 1):
                result.add(i)
        else:
            try:
                n = int(part)
                if 1 <= n <= int(total):
                    result.add(n)
            except ValueError:
                pass
    return sorted(result)


def format_ep_list(eps, limit=30):
    eps = sorted(int(e) for e in eps)
    text = ",".join(str(e) for e in eps[:limit])
    if len(eps) > limit:
        text += "..."
    return text


# ==================== 下载 ====================
def find_ffmpeg(settings):
    candidates = [
        settings.data.get("ffmpeg") or "",
        os.environ.get("FFMPEG_PATH") or "",
        shutil.which("ffmpeg") or "",
        "/usr/bin/ffmpeg",
        "/usr/local/bin/ffmpeg",
        "/opt/ffmpeg/bin/ffmpeg",
        "/usr/trim/lib/mediasrv/bin/ffmpeg",
    ]
    for c in candidates:
        if c and Path(c).is_file():
            return c
    return ""


class _OutputChanged(HGCoreError):
    """Stop the entire job when the original destination is no longer available."""


class Downloader:
    def __init__(self, client, settings, state_dir, log=None, progress=None, cancel=None):
        self.client = client
        self.settings = settings
        self.state_dir = Path(state_dir)
        self.log = log or _log_noop
        self.progress = progress or (lambda done, total, text="": None)
        self.cancel = cancel
        self.records_path = self.state_dir / "download_records.json"
        self.ffmpeg = find_ffmpeg(settings)

    def _check_cancel(self):
        if self.cancel is not None and self.cancel.is_set():
            raise Cancelled("任务已取消")

    def _check_output(self, folder):
        self._check_cancel()
        try:
            root = self.settings.output_root(create=False)
            _checked_folder(root, folder)
            if folder.parent == root and os.access(folder, os.W_OK | os.X_OK):
                return
        except (HGCoreError, OSError, RuntimeError, ValueError):
            pass
        raise _OutputChanged("下载目录已变更或失去写入权限，任务已停止。请检查目录设置后重试。")

    def _load_records_unlocked(self):
        try:
            if self.records_path.exists():
                return json.loads(self.records_path.read_text(encoding="utf-8"))
        except Exception:
            pass
        return {}

    def load_records(self):
        with _RECORDS_LOCK:
            return self._load_records_unlocked()

    def _save_records_unlocked(self, rec):
        _atomic_write(self.records_path, json.dumps(rec, ensure_ascii=False, indent=2).encode("utf-8"), fsync=True)

    def _save_records(self, rec):
        with _RECORDS_LOCK:
            self._save_records_unlocked(rec)

    def save_records_bulk(self, series_id, eps):
        eps = [int(e) for e in eps]
        if not eps:
            return
        with _RECORDS_LOCK:
            rec = self._load_records_unlocked()
            sid = str(series_id)
            arr = set()
            for x in rec.get(sid) or []:
                try:
                    arr.add(int(x))
                except Exception:
                    pass
            arr.update(eps)
            rec[sid] = sorted(arr)
            try:
                self._save_records_unlocked(rec)
            except OSError as exc:
                self.log("下载记录写入失败，已下载文件仍保留: %s" % exc)

    def save_record(self, series_id, ep):
        self.save_records_bulk(series_id, [ep])

    def download_m3u8(self, url, out_file, headers=None):
        if not self.ffmpeg:
            raise HGCoreError("未找到 ffmpeg,请在设置中填写 ffmpeg 路径")
        url_str = str(url or "").strip()
        if any(c in url_str for c in "\r\n"):
            raise HGCoreError("下载地址无效")
        parsed_url = urllib.parse.urlsplit(url_str)
        if parsed_url.scheme not in ("http", "https") or not parsed_url.hostname:
            raise HGCoreError("下载地址必须为有效的 HTTP 或 HTTPS 链接")
        base_str = str(self.client.base or "")
        if any(c in base_str for c in "\r\n"):
            raise HGCoreError("下载请求头无效")
        out_file = Path(out_file)
        out_file.parent.mkdir(parents=True, exist_ok=True)
        temp = out_file.with_name(out_file.stem + ".part" + out_file.suffix)
        lines = ["Referer: %s/" % base_str,
                 "User-Agent: %s" % HEADERS["User-Agent"]]
        for k, v in (headers or {}).items():
            if not re.fullmatch(r"[A-Za-z0-9-]+", str(k)) or any(c in str(v) for c in "\r\n"):
                raise HGCoreError("下载请求头无效")
            lines.append("%s: %s" % (k, v))
        header = "\r\n".join(lines) + "\r\n"
        cmd = [
            self.ffmpeg, "-y", "-nostdin", "-nostats", "-loglevel", "warning",
            "-protocol_whitelist", "https,http,tcp,tls,crypto",
            "-rw_timeout", str(int(self.settings.data["timeout"]) * 1000000),
            "-headers", header, "-i", url_str,
            "-c", "copy", "-bsf:a", "aac_adtstoasc", str(temp),
        ]
        http_proxies = [p for p in self.client.http.proxies
                        if p.lower().startswith(("http://", "https://"))]
        variants = []
        child_env = os.environ.copy()
        child_env.pop("TRIM_API_TOKEN", None)
        for p in http_proxies:
            env = child_env.copy()
            for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
                env[k] = p
            variants.append(env)
        direct_env = child_env
        for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
            direct_env.pop(k, None)
        variants.append(direct_env)
        if self.client.http.proxies and not http_proxies:
            self.log("ffmpeg 不支持 SOCKS 代理,m3u8 将尝试直连")

        last_err = ""
        for idx, env in enumerate(variants, 1):
            if self.cancel is not None and self.cancel.is_set():
                raise Cancelled("任务已取消")
            temp.unlink(missing_ok=True)
            if http_proxies:
                if idx <= len(http_proxies):
                    self.log("ffmpeg 代理尝试 %d/%d" % (idx, len(http_proxies)))
                else:
                    self.log("ffmpeg 直连尝试")

            try:
                proc = subprocess.Popen(
                    cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding="utf-8", errors="ignore", env=env,
                )
            except OSError as e:
                last_err = "启动 ffmpeg 失败: %s" % e
                continue

            lines_buf = deque(maxlen=80)

            def reader(process=proc, buf=lines_buf):
                try:
                    for line in process.stdout:
                        # Keep diagnostics without persisting signed URLs or proxy credentials.
                        text = re.sub(r"(?i)(?:https?|socks5h?)://[^\s'\"]+", "[链接]", line.rstrip())
                        buf.append(text[:1024])
                except Exception:
                    pass

            t = threading.Thread(target=reader, daemon=True)
            t.start()
            deadline = time.monotonic() + 3600
            try:
                while proc.poll() is None:
                    self._check_cancel()
                    if time.monotonic() > deadline:
                        proc.kill()
                        proc.wait()
                        lines_buf.append("下载超时，已停止 FFmpeg")
                        break
                    time.sleep(0.25)
                self._check_cancel()
                if proc.returncode == 0 and _looks_like_video(temp):
                    os.replace(temp, out_file)
                    return True
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                t.join(timeout=2)
                proc.stdout.close()
                temp.unlink(missing_ok=True)
            tail = "\n".join(list(lines_buf)[-6:])
            last_err = ("输出视频无效或过小" if proc.returncode == 0 else tail or ("ffmpeg 返回码 %s" % proc.returncode))
            if tail:
                self.log("ffmpeg 失败: %s" % tail)

        raise HGCoreError("ffmpeg 下载失败: %s" % last_err)

    def save_image(self, url, folder, stem, overwrite=False):
        folder = Path(folder)
        self._check_output(folder)
        if not overwrite:
            for old in folder.glob(stem + ".*"):
                if not old.is_symlink() and old.is_file() and old.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp", ".gif") \
                        and old.stat().st_size > 1000:
                    return old, True
        data, ext = self.client.image_bytes(url)
        out = folder / (stem + "." + ext)
        self._check_output(folder)
        _atomic_write(out, data)
        return out, False

    def download_cover(self, url, folder):
        if not url:
            return None
        out = None
        for attempt in range(1, MAX_RETRY + 2):
            self._check_cancel()
            try:
                out, _ = self.save_image(url, folder, "cover", overwrite=True)
                break
            except (Cancelled, _OutputChanged):
                raise
            except Exception:
                if attempt <= MAX_RETRY:
                    time.sleep(1)
        if out:
            self.log("封面已保存: %s" % out.name)
        else:
            self.log("封面下载失败")
        return out

    def download_series(self, series_id, eps="all", do_download=True, cover=False):
        self._check_cancel()
        meta = self.client.series(series_id)
        title = meta.get("title") or "ID_%s" % series_id
        total = int(meta.get("total") or 0)
        selection = str(eps).replace("，", ",").replace("、", ",").replace("－", "-").replace("–", "-")
        if selection.strip().lower() in ("all", "a", "*", "全部", ""):
            available = sorted({n for n in meta.get("episodes") or [] if isinstance(n, int) and n > 0})
            ep_list = available if available and available[-1] == total else list(range(1, total + 1))
        else:
            ep_list = parse_ep_range(selection, total or 1)
        if not ep_list:
            raise HGCoreError("没有有效集数")

        self._check_cancel()
        root = self.settings.output_root(create=do_download)
        folder = resolve_output_folder(root, title, series_id)
        if not do_download:
            existing = scan_downloaded_eps(folder, ep_list)
            pending = [ep for ep in ep_list if ep not in existing]
            self.log("预览待下载 %d 集: %s" % (len(pending), format_ep_list(pending)))
            return {"ok": True, "folder": str(folder), "downloaded": 0, "pending": pending}
        folder.mkdir(parents=True, exist_ok=True)
        _checked_folder(root, folder)
        write_folder_marker(folder, series_id)
        moved = merge_duplicate_folders(folder, series_id, self.log)
        if moved:
            self.log("已合并 %d 个重复目录文件到 %s" % (len(moved), folder.name))
            for src, name in moved[:10]:
                self.log("  %s/%s" % (src, name))

        existing = scan_downloaded_eps(folder, ep_list)
        missing = [ep for ep in ep_list if ep not in existing]
        self.log("目录: %s" % folder)
        if existing:
            done = sorted(existing)
            self.log("已下载 %d 集: %s" % (len(done), format_ep_list(done)))
            self.save_records_bulk(series_id, done)
        else:
            self.log("已下载: 0 集")
        if cover and meta.get("cover"):
            self._check_cancel()
            self.download_cover(meta["cover"], folder)

        if missing:
            self.log("待下载 %d 集: %s" % (len(missing), format_ep_list(missing)))
        else:
            self.log("指定集数已全部下载,无需重复下载")
            self.progress(len(ep_list), len(ep_list), "已完成")
            return {"ok": True, "folder": str(folder), "downloaded": 0, "skipped": len(ep_list)}

        if not self.ffmpeg:
            raise HGCoreError("未找到 ffmpeg,请在设置中填写 ffmpeg 路径")

        ok = fail = 0
        total_missing = len(missing)
        for idx, ep in enumerate(missing, 1):
            self._check_output(folder)
            self.progress(idx - 1, total_missing, "第%d集" % ep)
            try:
                info = self.client.playback(series_id, ep)
                self._check_output(folder)
                self.log("第%d集: 开始下载" % ep)
                out = folder / ("%s_EP%02d.mp4" % (safe_name(title), ep))
                if self.download_m3u8(info["url"], out, headers=info.get("headers")):
                    self.save_record(series_id, ep)
                    ok += 1
                    self.log("第%d集: 完成" % ep)
                else:
                    fail += 1
            except (Cancelled, _OutputChanged):
                raise
            except Exception as e:
                fail += 1
                self.log("第%d集失败: %s" % (ep, e))
            self.progress(idx, total_missing, "第%d集" % ep)
        self.log("下载结束: 成功 %d, 失败 %d" % (ok, fail))
        return {"ok": fail == 0, "folder": str(folder), "downloaded": ok, "skipped": len(existing), "failed": fail}

    def download_post(self, post_id, cover=False):
        self._check_cancel()
        meta = self.client.post(post_id)
        title = meta.get("title") or "post_%s" % post_id
        self._check_cancel()
        images = meta.get("images") or []
        video_url = meta.get("video_url")
        indexes = meta.get("video_indexes") or ([0] if video_url else [])
        total = len(images) + len(indexes)
        if not total:
            raise HGCoreError("该条目没有可下载的图片或视频")
        root = self.settings.output_root()
        folder = resolve_output_folder(root, title, post_id, kind="post")
        folder.mkdir(parents=True, exist_ok=True)
        _checked_folder(root, folder)
        write_folder_marker(folder, post_id, "post")
        if cover and meta.get("cover"):
            self.download_cover(meta["cover"], folder)
        ok = fail = skipped = 0
        for i, url in enumerate(images, 1):
            self._check_cancel()
            text = "图片 %d/%d" % (i, len(images))
            self.progress(i - 1, total, text)
            try:
                out, exists = self.save_image(url, folder, "%02d" % i)
                if not out:
                    raise HGCoreError("图片未保存")
                if exists:
                    skipped += 1
                else:
                    ok += 1
                self.log("%s: %s" % (text, "已存在" if exists else "完成"))
            except (Cancelled, _OutputChanged):
                raise
            except Exception as e:
                fail += 1
                self.log("图片 %d 失败: %s" % (i, e))
            self.progress(i, total, text)
        for number, index in enumerate(indexes):
            self._check_output(folder)
            label = "视频 %d/%d" % (number + 1, len(indexes))
            self.progress(len(images) + number, total, label)
            try:
                suffix = "" if len(indexes) == 1 else "_%02d" % (index + 1)
                out = folder / (safe_name(title) + suffix + ".mp4")
                if not out.is_symlink() and _looks_like_video(out):
                    skipped += 1
                    self.log(label + " 已存在")
                else:
                    if video_url and len(indexes) == 1:
                        source = {"url": urllib.parse.urljoin(self.client.base + "/", video_url)}
                    else:
                        source = self.client.post_playback(post_id, index)
                    self._check_output(folder)
                    if self.download_m3u8(source["url"], out, headers=source.get("headers")):
                        ok += 1
                        self.log(label + " 已完成")
                    else:
                        fail += 1
            except (Cancelled, _OutputChanged):
                raise
            except Exception as e:
                fail += 1
                self.log("%s 下载失败: %s" % (label, e))
            self.progress(len(images) + number + 1, total, label)
        self._check_cancel()
        self.log("吃瓜下载结束: 成功 %d, 跳过 %d, 失败 %d" % (ok, skipped, fail))
        return {"ok": fail == 0, "folder": str(folder), "downloaded": ok, "skipped": skipped, "failed": fail}
