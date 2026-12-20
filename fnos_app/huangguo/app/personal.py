"""Persistent per-fnOS-user bookmarks, browsing history and resume positions."""
from contextlib import closing
import json
import sqlite3
import time

from hg_common import HGCoreError

PAGE_SIZE = 20
SECTIONS = ('collects', 'likes', 'history')


def number(n, low=0):
    if type(n) is not int or not low <= n <= 10**12:
        raise HGCoreError('无效的编号或播放进度')
    return n


def identity(item):
    if not isinstance(item, dict) or item.get('type') not in ('video', 'post'):
        raise HGCoreError('无效的作品类型')
    return item['type'], number(item.get('id'), 1)


def record_slot(section, item):
    if section != 'likes':
        return 0
    return number(item.get('ep'), 1) if item['type'] == 'video' else 1


def metadata(item):
    data = {k: str(item.get(k) or '')[:limit] for k, limit in
            [('title', 300), ('cover', 2048), ('cover_folder', 255)]}
    data['disk'] = item.get('disk') is True
    return json.dumps(data)


class Personal:
    def _connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def __init__(self, root):
        self.path = root / 'personal.sqlite3'
        with closing(self._connect()) as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS records (
                    owner TEXT, section TEXT, kind TEXT, target INTEGER, slot INTEGER,
                    meta TEXT, stamp INTEGER, episode INTEGER DEFAULT 0,
                    position INTEGER DEFAULT 0, duration INTEGER DEFAULT 0,
                    finished INTEGER DEFAULT 0, visit TEXT DEFAULT '',
                    PRIMARY KEY(owner, section, kind, target, slot));
                CREATE INDEX IF NOT EXISTS timeline ON records(owner, section, stamp DESC);
                CREATE INDEX IF NOT EXISTS item_lookup ON records(owner, kind, target);
            ''')

    def listing(self, owner, section, page, q=''):
        if not owner or section not in SECTIONS:
            raise HGCoreError('无效的列表')
        keyword = q.strip().casefold()
        with closing(self._connect()) as db:
            where = 'owner=? AND section=?'
            if keyword:
                # Existing titles are JSON-escaped. Decode only the user's selected section.
                db.create_function('title_matches', 1, lambda meta: keyword in json.loads(meta)['title'].casefold())
                where += ' AND title_matches(meta)'
            db.execute('BEGIN')
            total = db.execute(f'SELECT count(*) FROM records WHERE {where}', (owner, section)).fetchone()[0]
            pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
            page = min(max(1, page), pages)
            rows = db.execute(f'''SELECT kind,target,slot,meta,stamp,episode,position,duration,finished
                FROM records WHERE {where} ORDER BY stamp DESC, rowid DESC LIMIT ? OFFSET ?''',
                (owner, section, PAGE_SIZE, (page - 1) * PAGE_SIZE))
            items = [dict(json.loads(meta), type=kind, id=target, ep=slot or ep,
                          stamp=stamp//1000000, time=pos, duration=duration, finished=bool(done))
                     for kind,target,slot,meta,stamp,ep,pos,duration,done in rows]
            return dict(items=items, page=page, pages=pages, total=total)

    def resumes(self, owner):
        with closing(self._connect()) as db:
            rows = db.execute("""SELECT target,episode,position FROM records
                WHERE owner=? AND section='history' AND kind='video' AND position>0 AND finished=0""", (owner,))
            return [dict(id=key, ep=ep, time=pos) for key,ep,pos in rows]

    def state(self, owner, kind, target):
        result = dict(episodes=[], collect=False, resume={})
        with closing(self._connect()) as db:
            for section, slot, ep, pos, done in db.execute('''SELECT section,slot,episode,position,finished
                    FROM records WHERE owner=? AND kind=? AND target=?''', (owner,kind,target)):
                if section == 'likes':
                    result['episodes'].append(slot)
                elif section == 'collects':
                    result['collect'] = True
                elif ep:
                    result['resume'] = dict(ep=ep, time=pos, finished=bool(done))
        return result

    def change(self, owner, action, item):
        if not owner:
            raise HGCoreError('需要飞牛网关登录')
        with closing(self._connect()) as db, db:
            if action == 'batch-remove':
                section, items = item.get('section'), item.get('items')
                if section not in SECTIONS or not isinstance(items, list) or not 1 <= len(items) <= PAGE_SIZE:
                    raise HGCoreError('请在同一列表中选择 1 至 20 条记录')
                for selected in items:
                    kind, target = identity(selected)
                    db.execute('DELETE FROM records WHERE owner=? AND section=? AND kind=? AND target=? AND slot=?',
                               (owner, section, kind, target, record_slot(section, selected)))
                return db.total_changes
            if action == 'clear' and item.get('confirm') is True:
                db.execute("DELETE FROM records WHERE owner=? AND section='history'", (owner,))
                return True
            if action == 'import':
                items = item.get('items')
                if not isinstance(items, list) or len(items) > 20:
                    raise HGCoreError('无效的浏览记录')
                for old in reversed(items):
                    kind, target = identity(old)
                    db.execute('''INSERT OR IGNORE INTO records
                        (owner,section,kind,target,slot,meta,stamp,episode,position)
                        VALUES (?,'history',?,?,0,?,?,?,?)''', (owner,kind,target,metadata(old),
                        time.time_ns(),number(old.get('ep',0)),number(old.get('time',0))))
                return db.total_changes
            kind, target = identity(item)
            key = (owner, kind, target)
            stamp = time.time_ns()
            if action == 'remove':
                db.execute("DELETE FROM records WHERE section='history' AND owner=? AND kind=? AND target=?", key)
                return True
            if action in ('like', 'collect'):
                enabled = item.get('enabled')
                if type(enabled) is not bool:
                    raise HGCoreError('无效的操作')
                section = action + 's'
                params = (*key, section, record_slot(section, item))
                if enabled:
                    db.execute('''INSERT OR REPLACE INTO records (owner,kind,target,section,slot,meta,stamp)
                               VALUES (?,?,?,?,?,?,?)''', (*params,metadata(item),stamp))
                else:
                    db.execute('DELETE FROM records WHERE owner=? AND kind=? AND target=? AND section=? AND slot=?', params)
                return dict(enabled=enabled)
            if action == 'view':
                # Opening a detail page should not reset playback. A new visit supersedes old writers.
                db.execute('''INSERT INTO records (owner,kind,target,section,slot,meta,stamp,visit)
                    VALUES (?,?,?,'history',0,?,?,?) ON CONFLICT DO UPDATE SET
                    meta=excluded.meta,stamp=excluded.stamp,visit=excluded.visit''',
                    (*key,metadata(item),stamp,str(stamp)))
                return str(stamp)
            if action == 'progress':
                db.execute('''UPDATE records SET episode=?,position=?,duration=?,finished=?,stamp=?
                    WHERE section='history' AND owner=? AND kind=? AND target=? AND visit=? AND visit<>'' ''',
                    (number(item.get('ep'),1), number(item.get('time')), number(item.get('duration')),
                     item.get('finished') is True, stamp, *key, str(item.get('visit'))))
                return bool(db.total_changes)
            raise HGCoreError('无效的个人记录操作')
