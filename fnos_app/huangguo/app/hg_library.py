from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
import json
import os
import threading
import time
from hg_common import (Cancelled, HGCoreError, MAX_PAGES_PER_MODULE, MAX_TOPIC_PAGES, MODULES, _log_noop, _noop)

# ==================== 本地库 ====================
class Library:
    def __init__(self, state_dir, log=None):
        self.path = Path(state_dir) / "library.json"
        self.log = log or _log_noop
        self.lock = threading.RLock()
        self.load_error = ""
        self._stats_cache = None
        self.data = self.load()

    def load(self):
        empty = {"series": {}, "archives": {}, "meta": {}}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not any(k in data for k in empty):
                raise ValueError("无法识别库文件")
            for key in empty:
                if not isinstance(data.setdefault(key, {}), dict):
                    raise ValueError("无效字段 " + key)
            for key in ("series", "archives"):
                for sid, rec in data[key].items():
                    if not sid.isdecimal() or len(sid) > 32 or not isinstance(rec, dict):
                        raise ValueError("无效记录 " + key)
                    if key == "series":
                        modules = rec.get("modules") or []
                        if (not isinstance(rec.get("module") or "", str)
                                or not isinstance(modules, list)
                                or not all(isinstance(m, str) for m in modules)):
                            raise ValueError("无效模块记录 " + sid)
            return data
        except FileNotFoundError:
            return empty
        except (OSError, ValueError, RecursionError) as exc:
            self.load_error = "本地库读取失败，已暂停同步以保护原文件。请检查或恢复 library.json 后重启应用。"
            self.log("%s %s" % (self.load_error, exc))
            return empty

    def _check_loaded(self):
        if self.load_error:
            raise HGCoreError(self.load_error)

    def save(self):
        with self.lock:
            self._check_loaded()
            self._stats_cache = None
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(str(tmp), str(self.path))

    def stats(self):
        with self.lock:
            if self._stats_cache is None:
                self._stats_cache = self._compute_stats()
            cached = self._stats_cache
            meta = self.data["meta"]
            return dict(cached, per_module=cached["per_module"].copy(),
                        module_members=cached["module_members"].copy(),
                        last_sync_at=meta.get("last_sync_at"),
                        last_sync_mode=meta.get("last_sync_mode"))

    def _compute_stats(self):
        s = self.data.get("series", {})
        a = self.data.get("archives", {})
        per_mod = {}
        members = {}
        for rec in s.values():
            mod = rec.get("module") or "?"
            per_mod[mod] = per_mod.get(mod, 0) + 1
            for m in rec.get("modules") or []:
                members[m] = members.get(m, 0) + 1
        return {
            "series_count": len(s),
            "archives_count": len(a),
            "max_series_id": max((int(x) for x in s.keys()), default=0),
            "max_archive_id": max((int(x) for x in a.keys()), default=0),
            "per_module": per_mod,
            "module_members": members,
        }

    def search(self, keyword=None, module=None, min_score=0, limit=100):
        with self.lock:
            self._check_loaded()
            results = []
            kw = (keyword or "").strip().lower()
            for sid, rec in self.data.get("series", {}).items():
                if module and rec.get("module") != module and module not in (rec.get("modules") or []):
                    continue
                if min_score and (rec.get("score") or 0) < min_score:
                    continue
                if kw:
                    title = (rec.get("title") or "").lower()
                    desc = (rec.get("desc") or "").lower()
                    tags = " ".join(str(t) for t in (rec.get("tags") or [])).lower()
                    if kw not in title and kw not in desc and kw not in tags:
                        continue
                results.append(rec)
            results.sort(key=lambda r: r.get("id", 0), reverse=True)
            return results[:limit] if limit else results

    def archives(self, keyword=None, limit=100):
        with self.lock:
            self._check_loaded()
            results = []
            kw = (keyword or "").strip().lower()
            for rec in self.data.get("archives", {}).values():
                if kw and kw not in (rec.get("title") or "").lower() \
                        and kw not in (rec.get("desc") or "").lower():
                    continue
                results.append(rec)
            results.sort(key=lambda r: r.get("id", 0), reverse=True)
            return results[:limit] if limit else results

    def _upsert_series(self, item, module_key, secondary=False):
        with self.lock:
            return self._upsert_series_unlocked(item, module_key, secondary)

    def _upsert_series_unlocked(self, item, module_key, secondary=False):
        self._stats_cache = None
        series = self.data["series"]
        sid = str(item["id"])
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        rec = series.get(sid)
        if rec is None:
            series[sid] = {
                "id": item["id"],
                "title": item.get("title", ""),
                "score": item.get("score") or 0,
                "ep_count": item.get("ep_count") or 0,
                "module": module_key,
                "modules": [module_key],
                "type": item.get("type") or "video",
                "cover": item.get("cover") or "",
                "desc": item.get("desc") or "",
                "total": item.get("total") or item.get("ep_count") or 0,
                "created_at": item.get("created_at") or "",
                "hot": item.get("hot") or 0,
                "tags": item.get("tags") or [],
                "detail_done": False,
                "first_seen": now,
                "last_seen": now,
            }
        else:
            rec["last_seen"] = now
            for k in ("title", "cover", "desc", "created_at", "tags"):
                if item.get(k):
                    rec[k] = item[k]
            if item.get("score"):
                rec["score"] = item["score"]
            if item.get("ep_count") and item["ep_count"] > (rec.get("ep_count") or 0):
                rec["ep_count"] = item["ep_count"]
            if item.get("total"):
                rec["total"] = item["total"]
            if module_key not in (rec.get("modules") or []):
                rec.setdefault("modules", []).append(module_key)
            if not secondary:
                rec["module"] = module_key

    def _upsert_archive(self, item):
        with self.lock:
            return self._upsert_archive_unlocked(item)

    def _upsert_archive_unlocked(self, item):
        self._stats_cache = None
        archives = self.data["archives"]
        aid = str(item["id"])
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        rec = archives.get(aid)
        if rec is None:
            archives[aid] = {
                "id": item["id"], "title": item.get("title", ""),
                "cover": item.get("cover") or "", "desc": item.get("desc") or "",
                "hot": item.get("hot") or 0, "created_at": item.get("created_at") or "",
                "tags": item.get("tags") or [],
                "first_seen": now, "last_seen": now,
            }
        else:
            rec["last_seen"] = now
            for k in ("title", "cover", "desc", "created_at", "tags"):
                if item.get(k):
                    rec[k] = item[k]
            if item.get("hot"):
                rec["hot"] = item["hot"]

    @staticmethod
    def _check_cancel(cancel):
        if cancel is not None and cancel.is_set():
            raise Cancelled("任务已取消")

    def _module_pages(self, client, module_key, boundary, incremental, cancel, progress):
        name = MODULES[module_key]["name"]
        seen = set()
        first_page = []
        recent = deque(maxlen=len(boundary))
        total_pages = pages = new = 0
        error = ""
        for page in range(1, MAX_PAGES_PER_MODULE + 1):
            self._check_cancel(cancel)
            try:
                items, pagination = client.module_page(
                    module_key, page=page, sort=("new" if incremental else None))
                self._check_cancel(cancel)
                if pagination.get("pages") is not None:
                    count = int(pagination["pages"])
                    if count < total_pages or (items and count < page):
                        raise ValueError("分页总数不一致")
                    total_pages = count
                if not items:
                    if total_pages >= page and (page > 1 or total_pages > 1):
                        raise ValueError("分页提前返回空列表")
                    break
                fresh = {}
                for item in items:
                    sid = item["id"]
                    if not isinstance(sid, int) or sid <= 0:
                        raise ValueError("无效的条目 ID")
                    if sid not in seen:
                        fresh[sid] = item
                if not fresh:
                    raise ValueError("分页重复，未取得新条目")
            except Cancelled:
                raise
            except Exception as e:
                self._check_cancel(cancel)
                error = "%s 第%d页失败: %s" % (name, page, e)
                break

            # 只认本模块上次成功扫描的完整首页，新增条目可能把它推到两页之间。
            if page == 1:
                first_page = list(fresh)
            reached = False
            seen.update(fresh)
            with self.lock:
                for sid, item in fresh.items():
                    if boundary and not reached:
                        recent.append(sid)
                        if sid == boundary[-1] and list(recent) == boundary:
                            reached = True
                    if module_key == "chigua":
                        new += str(sid) not in self.data["archives"]
                        self._upsert_archive_unlocked(item)
                    else:
                        new += str(sid) not in self.data["series"]
                        self._upsert_series_unlocked(item, module_key)
            pages = page
            progress(page, total_pages, "%s 第%d页 %d条" % (name, page, len(fresh)))
            self._check_cancel(cancel)
            if reached or page == total_pages:
                break
        else:
            error = "%s 达到 %d 页上限，未扫完" % (name, MAX_PAGES_PER_MODULE)
        stats = {"pages_fetched": pages, "raw_items": len(seen), "new_items": new}
        return stats, first_page, error

    def _sync_topics(self, client, fail, cancel, progress):
        self._check_cancel(cancel)
        try:
            topics = client.topics()
            if not topics:
                raise ValueError("专题列表为空")
        except Cancelled:
            raise
        except Exception as e:
            self._check_cancel(cancel)
            fail("专题列表抓取失败: %s" % e)
            return {"pages_fetched": 0, "raw_items": 0, "new_items": 0}
        pages = raw = new = 0
        valid = set()
        failed = False
        for t in topics:
            seen = set()
            slug = t.get("slug")
            for page in range(1, MAX_TOPIC_PAGES + 1):
                self._check_cancel(cancel)
                try:
                    if not slug:
                        raise ValueError("缺少专题标识")
                    items, last_page = client.topic_page(slug, page)
                    self._check_cancel(cancel)
                    if not items:
                        break
                    fresh = {it["id"]: it for it in items if it["id"] not in seen}
                    if not fresh:
                        raise ValueError("分页重复")
                except Cancelled:
                    raise
                except Exception as e:
                    self._check_cancel(cancel)
                    fail("专题 %s 第%d页失败: %s" % (slug, page, e))
                    failed = True
                    break
                pages += 1
                raw += len(fresh)
                seen.update(fresh)
                valid.update(fresh)
                with self.lock:
                    for sid, item in fresh.items():
                        new += str(sid) not in self.data["series"]
                        self._upsert_series_unlocked(item, "topics", secondary=True)
                progress(pages, 0, "专题 %s 第%d页 %d条" % (slug, page, len(fresh)))
                self._check_cancel(cancel)
                if last_page == page:
                    break
            else:
                fail("专题 %s 达到 %d 页上限，未扫完" % (slug, MAX_TOPIC_PAGES))
                failed = True
        self._check_cancel(cancel)
        if not failed:
            with self.lock:
                for sid, rec in self.data["series"].items():
                    mods = rec.get("modules") or []
                    if "topics" in mods and int(sid) not in valid:
                        self._stats_cache = None
                        rec["modules"] = [m for m in mods if m != "topics"]
                        if rec.get("module") == "topics":
                            rec["module"] = rec["modules"][0] if rec["modules"] else "duanju"
        return {"pages_fetched": pages, "raw_items": raw, "new_items": new}

    def _apply_detail(self, sid, meta):
        with self.lock:
            self._stats_cache = None
            rec = self.data["series"][sid]
            for key in ("title", "cover", "desc", "tags", "total", "score", "created_at"):
                if meta.get(key):
                    rec[key] = meta[key]
            if meta.get("total"):
                rec["ep_count"] = meta["total"]
            if meta.get("module") and meta["module"] not in (rec.get("modules") or []):
                rec.setdefault("modules", []).append(meta["module"])
            rec["detail_done"] = True

    def _sync_details(self, client, detail_limit, workers, fail, log, cancel, progress):
        self._check_cancel(cancel)
        with self.lock:
            ids = []
            for sid, rec in self.data["series"].items():
                if not rec.get("detail_done"):
                    ids.append(sid)
                    if detail_limit and len(ids) == detail_limit:
                        break
        total = len(ids)
        if not total:
            return
        workers = min(total, 16, max(1, int(workers)))
        log("补充 %d 条详情，并发 %d" % (total, workers))
        progress(0, total, "正在补充详情")
        pending = {}
        submitted = done = ok = 0
        pool = ThreadPoolExecutor(max_workers=workers)
        try:
            while done < total:
                self._check_cancel(cancel)
                while submitted < total and len(pending) < workers:
                    self._check_cancel(cancel)
                    sid = ids[submitted]
                    pending[pool.submit(client.series, int(sid))] = sid
                    submitted += 1
                ready, _ = wait(pending, timeout=0.1, return_when=FIRST_COMPLETED)
                for future in ready:
                    self._check_cancel(cancel)
                    sid = pending.pop(future)
                    try:
                        meta = future.result()
                        if not isinstance(meta, dict) or not meta:
                            raise ValueError("详情为空或格式错误")
                    except Cancelled:
                        raise
                    except Exception as e:
                        fail("ID=%s 详情失败: %s" % (sid, e))
                    else:
                        self._check_cancel(cancel)
                        self._apply_detail(sid, meta)
                        ok += 1
                    done += 1
                    progress(done, total, "补充详情 %d/%d" % (done, total))
                    if done % 10 == 0:
                        log("详情 %d/%d" % (done, total))
        finally:
            # 运行中的请求只能自行结束，工作线程不持有库的写入任务。
            for future in pending:
                future.cancel()
            pool.shutdown(wait=False)
        log("详情完成: %d/%d" % (ok, total))

    def sync(self, client, incremental=False, with_detail=False, detail_limit=0,
             log=None, cancel=None, progress=None, workers=4):
        log = log or _noop
        progress = progress or _noop
        self._check_cancel(cancel)
        self._check_loaded()
        before_s = len(self.data["series"])
        before_a = len(self.data["archives"])
        meta = self.data["meta"]
        boundaries = meta.setdefault("module_boundaries", {})
        per = {}
        errors = []

        def fail(message):
            errors.append(message)
            log(message)

        def report(done, total, text):
            log("  " + text)
            progress(done, total, text)

        try:
            for mk in ("duanju", "manju", "original", "chigua"):
                self._check_cancel(cancel)
                use_new = incremental and mk != "original"
                name = MODULES[mk]["name"]
                log("[模块] %s (%s)" % (name, "增量" if use_new else "全量"))
                # 先撤销旧边界；失败、取消或中途保存都不能把半次扫描当成完成。
                previous = boundaries.pop(mk, [])
                progress(0, 0, "正在同步 %s" % name)
                stats, first_page, error = self._module_pages(
                    client, mk, previous if use_new else [], use_new, cancel, report)
                per[mk] = stats
                if error:
                    stats["error"] = error
                    fail(error)
                elif first_page and mk != "original":
                    boundaries[mk] = first_page
                self.save()

            if not incremental:
                self._check_cancel(cancel)
                log("[模块] 专题 (全量)")
                progress(0, 0, "正在同步专题")
                per["topics"] = self._sync_topics(client, fail, cancel, report)
                self.save()

            if with_detail:
                self._sync_details(client, detail_limit, workers, fail, log, cancel, progress)
            self._check_cancel(cancel)
        except Cancelled:
            self.save()
            raise

        if not errors:
            meta.update({
                "last_sync_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "last_sync_mode": "incremental" if incremental else "full",
                "last_max_series_id": max(map(int, self.data["series"]), default=0),
                "last_max_archive_id": max(map(int, self.data["archives"]), default=0),
                "per_module": per,
                "series_total": len(self.data["series"]),
                "archives_total": len(self.data["archives"]),
            })
        self.save()
        summary = "%s: 短剧 %d (+%d), 吃瓜 %d (+%d)，失败 %d 项" % (
            "同步部分失败" if errors else "同步完成",
            len(self.data["series"]), len(self.data["series"]) - before_s,
            len(self.data["archives"]), len(self.data["archives"]) - before_a, len(errors))
        log(summary)
        progress(1, 1, summary)
        return {
            "ok": not errors,
            "failed": len(errors),
            "partial": bool(errors) and any(v.get("raw_items") for v in per.values()),
            "error": "；".join(errors[:3]) + (" 等 %d 项失败" % len(errors) if len(errors) > 3 else ""),
            "series": len(self.data["series"]),
            "archives": len(self.data["archives"]),
            "new_series": len(self.data["series"]) - before_s,
            "new_archives": len(self.data["archives"]) - before_a,
            "per_module": per,
        }
